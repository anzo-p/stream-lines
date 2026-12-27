use axum::{
    Extension, Json, Router,
    extract::{
        DefaultBodyLimit, Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::StatusCode,
    routing::get,
};
use serde::Serialize;
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    clients::dynamodb::{ConversationStore, SavedConversation},
    config::CONVERSATION_SETTINGS,
    domain::{
        conversation::{Conversation, ConversationSummary},
        fingerprints::Fingerprints,
    },
};

use super::errors::{AppError, HttpError};

pub(super) fn router(store: Option<ConversationStore>) -> Router {
    Router::new()
        .route("/v1/conversations", get(list))
        .route("/v1/conversations/{id}", get(read).put(save).delete(remove))
        .layer(DefaultBodyLimit::max(
            CONVERSATION_SETTINGS.saved_conversation.max_bytes,
        ))
        .with_state(store)
}

#[derive(Serialize)]
struct Conversations {
    conversations: Vec<ConversationSummary>,
}

#[derive(Serialize)]
struct Saved {
    version: u64,
}

type Store = State<Option<ConversationStore>>;
type User = Extension<AuthenticatedUser>;
type ConversationId = Result<Path<Uuid>, PathRejection>;

async fn list(
    State(store): Store,
    Extension(user): User,
) -> Result<Json<Conversations>, HttpError> {
    let conversations = configured(store)?
        .list_newest_first(&user)
        .await
        .map_err(AppError::from)?;
    Ok(Json(Conversations { conversations }))
}

async fn read(
    State(store): Store,
    Extension(user): User,
    id: ConversationId,
) -> Result<Json<Conversation>, HttpError> {
    let conversation = configured(store)?
        .get(&user, valid(id)?)
        .await
        .map_err(AppError::from)?;
    Ok(Json(conversation))
}

async fn save(
    State(store): Store,
    Extension(user): User,
    id: ConversationId,
    payload: Result<Json<Conversation>, JsonRejection>,
) -> Result<Json<Saved>, HttpError> {
    let store = configured(store)?;
    let id = valid(id)?;
    let Json(mut conversation) = payload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            AppError::ConversationTooLong(CONVERSATION_SETTINGS.saved_conversation.max_bytes).into()
        } else {
            HttpError::invalid_request(rejection, "Expected a JSON body with a conversation")
        }
    })?;
    if conversation.id != id {
        return Err(AppError::InvalidConversation("The ID differs from the address").into());
    }
    conversation
        .validate()
        .map_err(AppError::InvalidConversation)?;
    let fingerprints = if conversation.version == 0 {
        Fingerprints::default()
    } else {
        let SavedConversation {
            conversation: saved,
            fingerprints,
        } = store
            .get_with_fingerprints(&user, id)
            .await
            .map_err(AppError::from)?;
        if saved.version != conversation.version {
            return Err(AppError::ConversationOutdated.into());
        }
        let still_recorded = fingerprints.put_back_recorded(&saved, &mut conversation);
        conversation
            .validate()
            .map_err(AppError::InvalidConversation)?;
        still_recorded
    };
    let version = store
        .save(&user, conversation, &fingerprints)
        .await
        .map_err(AppError::from)?;
    Ok(Json(Saved { version }))
}

async fn remove(
    State(store): Store,
    Extension(user): User,
    id: ConversationId,
) -> Result<StatusCode, HttpError> {
    configured(store)?
        .delete(&user, valid(id)?)
        .await
        .map_err(AppError::from)?;
    Ok(StatusCode::NO_CONTENT)
}

fn configured(store: Option<ConversationStore>) -> Result<ConversationStore, AppError> {
    store.ok_or(AppError::ConversationsNotConfigured)
}

fn valid(id: ConversationId) -> Result<Uuid, AppError> {
    id.map(|Path(id)| id)
        .map_err(|_| AppError::InvalidRequest("The conversation ID must be a UUID"))
}

#[cfg(test)]
mod tests {
    use axum::http::Method;
    use serde_json::json;

    use crate::{
        auth::tests::{OTHER_USER_TOKEN, REFRESHED_TOKEN, TOKEN},
        clients::dynamodb::tests::DynamoDbFixture,
        domain::conversation::tests::{example, with_version},
        http::tests::{Brook, address},
    };

    use super::*;

    const LIST: &str = "/v1/conversations";

    #[tokio::test]
    async fn saves_lists_reads_and_deletes_a_conversation() {
        let brook = Brook::with(Some(DynamoDbFixture::default().store()));
        let path = address(&example());

        assert_eq!(
            brook.get(TOKEN, LIST).await,
            (200, json!({"conversations": []}))
        );
        assert_eq!(
            brook.put(TOKEN, &with_version(0)).await,
            (200, json!({"version": 1}))
        );
        assert_eq!(
            brook.get(REFRESHED_TOKEN, &path).await,
            (200, with_version(1))
        );
        let (_, list) = brook.get(TOKEN, LIST).await;
        assert_eq!(list["conversations"][0]["title"], example()["title"]);
        assert_eq!(list["conversations"][0]["version"], 1);

        for _ in 0..2 {
            let deleted = brook.call(TOKEN, Method::DELETE, &path, "").await;
            assert_eq!(deleted.0, 204);
        }
        assert_eq!(brook.get(TOKEN, &path).await.0, 404);
    }

    #[tokio::test]
    async fn keeps_each_users_conversations_from_the_others() {
        let brook = Brook::with(Some(DynamoDbFixture::default().store()));
        let path = address(&example());
        brook.put(TOKEN, &with_version(0)).await;

        assert_eq!(brook.get(OTHER_USER_TOKEN, &path).await.0, 404);
        assert_eq!(
            brook.get(OTHER_USER_TOKEN, LIST).await.1,
            json!({"conversations": []})
        );
        assert_eq!(brook.put(OTHER_USER_TOKEN, &with_version(1)).await.0, 404);
        brook
            .call(OTHER_USER_TOKEN, Method::DELETE, &path, "")
            .await;
        let mut same_id = with_version(0);
        same_id["title"] = json!("Another user's conversation");
        assert_eq!(brook.put(OTHER_USER_TOKEN, &same_id).await.0, 200);

        assert_eq!(brook.get(TOKEN, &path).await, (200, with_version(1)));
    }

    #[tokio::test]
    async fn refuses_to_save_over_a_newer_version_or_a_deleted_conversation() {
        let brook = Brook::with(Some(DynamoDbFixture::default().store()));
        brook.put(TOKEN, &with_version(0)).await;
        assert_eq!(
            brook.put(TOKEN, &with_version(1)).await.1,
            json!({"version": 2})
        );

        for outdated in [0, 1, 3, u64::MAX] {
            let (status, reply) = brook.put(TOKEN, &with_version(outdated)).await;
            assert_eq!(
                (status, &reply["code"]),
                (409, &json!("conversation_outdated"))
            );
        }

        brook
            .call(TOKEN, Method::DELETE, &address(&example()), "")
            .await;
        let (status, reply) = brook.put(TOKEN, &with_version(2)).await;
        assert_eq!(
            (status, &reply["code"]),
            (404, &json!("conversation_not_found"))
        );
    }

    #[tokio::test]
    async fn hides_expired_conversations_that_dynamodb_still_has() {
        let table = DynamoDbFixture::default();
        let brook = Brook::with(Some(table.store()));
        brook.put(TOKEN, &with_version(0)).await;
        table.set_everywhere("expiresAt", json!({"N": "1"}));

        assert_eq!(brook.get(TOKEN, &address(&example())).await.0, 404);
        assert_eq!(brook.get(TOKEN, LIST).await.1, json!({"conversations": []}));
        assert_eq!(brook.put(TOKEN, &with_version(1)).await.0, 404);
        assert_eq!(brook.put(TOKEN, &with_version(0)).await.0, 200);
    }

    #[tokio::test]
    async fn keeps_what_brook_recorded_as_brook_recorded_it() {
        let table = DynamoDbFixture::default();
        let brook = Brook::with(Some(table.store()));
        table.record_all("test-subject", with_version(0)).await;
        let mut changed = with_version(1);
        changed["messages"][3]["text"] = json!("Apple's shares rose 40% in November 2026.");
        changed["messages"][3]["answeredAt"] = json!("2026-12-20T12:30:00.123Z");
        changed["title"] = json!("Apple in November");

        assert_eq!(
            brook.put(TOKEN, &changed).await,
            (200, json!({"version": 2}))
        );

        let (_, saved) = brook.get(TOKEN, &address(&example())).await;
        assert_eq!(saved["messages"], example()["messages"]);
        assert_eq!(saved["title"], "Apple in November");
        let saved = table
            .saved_with_fingerprints("test-subject", &example()["id"])
            .await;
        let id = saved.conversation.id;
        let messages = saved.conversation.messages();
        assert!(
            messages
                .iter()
                .all(|message| saved.fingerprints.recorded(id, message))
        );
    }

    #[tokio::test]
    async fn does_not_guess_at_a_format_it_does_not_know() {
        let table = DynamoDbFixture::default();
        let brook = Brook::with(Some(table.store()));
        brook.put(TOKEN, &with_version(0)).await;
        table.set_everywhere("format", json!({"N": "2"}));

        assert_eq!(brook.get(TOKEN, &address(&example())).await.0, 502);
    }

    #[tokio::test]
    async fn refuses_what_it_cannot_save() {
        let brook = Brook::with(Some(DynamoDbFixture::default().store()));
        let path = address(&example());
        let max_bytes = CONVERSATION_SETTINGS.saved_conversation.max_bytes;
        let padded = |bytes: usize| {
            let json = with_version(0).to_string();
            let padding = " ".repeat(bytes - json.len());
            json + &padding
        };
        let mut no_parent = with_version(0);
        no_parent["messages"][1]["parentId"] = json!(null);
        let mut with_user = with_version(0);
        with_user["userId"] = json!("someone-else");
        let other_path = format!("{LIST}/9f9f9f9f-0000-4000-8000-000000000000");

        for (path, body, status, code) in [
            (&path, padded(max_bytes + 1), 413, "conversation_too_long"),
            (&path, no_parent.to_string(), 400, "invalid_conversation"),
            (&path, with_user.to_string(), 422, "invalid_request"),
            (
                &other_path,
                with_version(0).to_string(),
                400,
                "invalid_conversation",
            ),
            (
                &format!("{LIST}/not-a-uuid"),
                "{}".into(),
                400,
                "invalid_request",
            ),
        ] {
            let (got, reply) = brook.call(TOKEN, Method::PUT, path, body).await;
            assert_eq!((got, reply["code"].as_str()), (status, Some(code)));
        }
        let longest = brook
            .call(TOKEN, Method::PUT, &path, padded(max_bytes))
            .await;
        assert_eq!(longest.0, 200);
    }

    #[tokio::test]
    async fn needs_a_token_and_a_table() {
        let without_table = Brook::with(None);
        let (status, reply) = without_table.get(TOKEN, LIST).await;
        assert_eq!(
            (status, &reply["code"]),
            (503, &json!("conversations_not_configured"))
        );
        assert_eq!(without_table.get("not-a-token", LIST).await.0, 401);
    }
}
