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
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::dynamodb::ConversationStore,
    config::CONVERSATION_SETTINGS,
    conversation::{Conversation, ConversationSummary},
};

use super::error_response::HttpError;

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
        .list(&user)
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
    let Json(conversation) = payload.map_err(|rejection| {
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
    let version = store
        .save(&user, conversation)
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
    use axum::{
        body::Body,
        http::{Method, Request, header},
    };
    use serde_json::{Value, json};
    use tower::ServiceExt;

    use crate::{
        api_contract::{check_reply, conversations_api},
        auth::tests::{OTHER_USER_TOKEN, REFRESHED_TOKEN, TOKEN, fixed_key},
        clients::dynamodb::tests::DynamoDbFixture,
        conversation::tests::example,
        http::{ConversationAccess, guards::tests::language_model, router},
    };

    const LIST: &str = "/v1/conversations";

    struct Brook(Router);

    use super::*;

    impl Brook {
        fn with(store: Option<ConversationStore>) -> Self {
            let access = ConversationAccess {
                authorizer: fixed_key(),
                token_header: header::AUTHORIZATION,
            };
            Self(router(language_model(), None, store, access))
        }

        async fn call(
            &self,
            token: &str,
            method: Method,
            path: &str,
            body: impl Into<Body>,
        ) -> (u16, Value) {
            let request = Request::builder()
                .method(&method)
                .uri(path)
                .header(header::AUTHORIZATION, format!("Bearer {token}"))
                .header(header::CONTENT_TYPE, "application/json")
                .body(body.into())
                .unwrap();
            self.reply(method, path, request).await
        }

        async fn call_without_token(&self, method: Method, path: &str) -> (u16, Value) {
            let request = Request::builder()
                .method(&method)
                .uri(path)
                .body(Body::empty())
                .unwrap();
            self.reply(method, path, request).await
        }

        async fn reply(&self, method: Method, path: &str, request: Request<Body>) -> (u16, Value) {
            let response = self.0.clone().oneshot(request).await.unwrap();
            let status = response.status().as_u16();
            let body = axum::body::to_bytes(response.into_body(), 1 << 20)
                .await
                .unwrap();
            let body = std::str::from_utf8(&body).unwrap();
            check_reply(method.as_str(), path, status, body);
            (status, serde_json::from_str(body).unwrap_or(Value::Null))
        }

        async fn get(&self, token: &str, path: &str) -> (u16, Value) {
            self.call(token, Method::GET, path, "").await
        }

        async fn put(&self, token: &str, conversation: &Value) -> (u16, Value) {
            let body = conversation.to_string();
            self.call(token, Method::PUT, &address(conversation), body)
                .await
        }
    }

    fn address(conversation: &Value) -> String {
        format!("{LIST}/{}", conversation["id"].as_str().unwrap())
    }

    fn with_version(version: u64) -> Value {
        let mut conversation = example();
        conversation["version"] = json!(version);
        conversation
    }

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

    #[tokio::test]
    async fn serves_every_call_that_the_protocol_describes_and_only_with_a_token() {
        let brook = Brook::with(Some(DynamoDbFixture::default().store()));
        let api = conversations_api();
        let mut calls = 0;
        for (path, operations) in api["paths"].as_object().unwrap() {
            let path = path.replace("{id}", example()["id"].as_str().unwrap());
            for name in operations.as_object().unwrap().keys() {
                if name == "parameters" {
                    continue;
                }
                let method = Method::from_bytes(name.to_uppercase().as_bytes()).unwrap();
                let (status, reply) = brook.call(TOKEN, method.clone(), &path, "{}").await;
                // Without a route, axum refuses with an empty reply.
                let answered_by_brook = status < 300 || reply["code"].is_string();
                assert!(answered_by_brook, "{name} {path}: {status}");
                let (status, _) = brook.call_without_token(method, &path).await;
                assert_eq!(status, 401, "{name} {path}");
                calls += 1;
            }
        }
        assert_eq!(calls, 7);
    }
}
