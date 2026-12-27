use axum::{
    Extension, Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::StatusCode,
    routing::{get, post},
};
use serde::Deserialize;
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    clients::{
        cognito::UserDirectory,
        dynamodb::{
            ConversationStore, SavedConversation, SharedAnswerStore, StoreError, StoredSharedAnswer,
        },
    },
    domain::{
        conversation::Conversation,
        fingerprints::Fingerprints,
        shared_answer::{SharedAnswer, SharedAnswerView, shared_answer_id},
    },
};

use super::errors::{AppError, HttpError};

#[derive(Clone)]
pub(crate) struct Sharing {
    pub(crate) conversations: ConversationStore,
    pub(crate) shared_answers: SharedAnswerStore,
    pub(crate) users: UserDirectory,
}

pub(super) fn router(sharing: Option<Sharing>) -> Router {
    Router::new()
        .route("/v1/shared-answers", post(share))
        .route("/v1/shared-answers/{id}", get(read).delete(stop))
        .route("/v1/shared-answers/{id}/copy", post(copy))
        .with_state(sharing)
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct AnswerToShare {
    conversation_id: Uuid,
    answer_id: Uuid,
}

type SharingState = State<Option<Sharing>>;
type User = Extension<AuthenticatedUser>;
type SharedAnswerId = Result<Path<Uuid>, PathRejection>;

async fn share(
    State(sharing): SharingState,
    Extension(user): User,
    payload: Result<Json<AnswerToShare>, JsonRejection>,
) -> Result<Json<SharedAnswerView>, HttpError> {
    let sharing = configured(sharing)?;
    let Json(wanted) = payload.map_err(|rejection| {
        HttpError::invalid_request(
            rejection,
            "Expected a JSON body with conversationId and answerId",
        )
    })?;
    let SavedConversation {
        conversation,
        fingerprints,
    } = sharing
        .conversations
        .get_with_fingerprints(&user, wanted.conversation_id)
        .await
        .map_err(AppError::from)?;
    let shared_by = sharing
        .users
        .verified_email(&user)
        .await
        .map_err(AppError::from)?;
    let shared =
        SharedAnswer::from_recorded(&conversation, &fingerprints, wanted.answer_id, shared_by)
            .map_err(AppError::from)?;
    let id = shared_answer_id(&user, wanted.conversation_id, wanted.answer_id);
    sharing
        .shared_answers
        .put(&user, id, &shared)
        .await
        .map_err(AppError::from)?;
    Ok(Json(SharedAnswerView {
        id,
        shared_by_you: true,
        shared,
    }))
}

async fn read(
    State(sharing): SharingState,
    Extension(user): User,
    id: SharedAnswerId,
) -> Result<Json<SharedAnswerView>, HttpError> {
    let sharing = configured(sharing)?;
    let id = valid(id)?;
    let StoredSharedAnswer {
        sharer_subject,
        shared,
    } = sharing
        .shared_answers
        .get(id)
        .await
        .map_err(AppError::from)?
        .ok_or(AppError::SharedAnswerNotFound)?;
    Ok(Json(SharedAnswerView {
        id,
        shared_by_you: sharer_subject == user.subject,
        shared,
    }))
}

async fn copy(
    State(sharing): SharingState,
    Extension(user): User,
    id: SharedAnswerId,
) -> Result<Json<Conversation>, HttpError> {
    let sharing = configured(sharing)?;
    let id = valid(id)?;
    let conversation = match sharing.conversations.get(&user, id).await {
        Err(StoreError::NotFound) => keep_a_copy(&sharing, &user, id).await?,
        kept_before => kept_before.map_err(AppError::from)?,
    };
    Ok(Json(conversation))
}

async fn keep_a_copy(
    sharing: &Sharing,
    user: &AuthenticatedUser,
    id: Uuid,
) -> Result<Conversation, AppError> {
    let StoredSharedAnswer { shared, .. } = sharing
        .shared_answers
        .get(id)
        .await?
        .ok_or(AppError::SharedAnswerNotFound)?;
    let mut copy = shared.into_conversation(id);
    let fingerprints = Fingerprints::of_every_message(&copy);
    match sharing
        .conversations
        .save(user, copy.clone(), &fingerprints)
        .await
    {
        Ok(version) => {
            copy.version = version;
            Ok(copy)
        }
        Err(StoreError::Outdated) => Ok(sharing.conversations.get(user, id).await?),
        Err(error) => Err(error.into()),
    }
}

async fn stop(
    State(sharing): SharingState,
    Extension(user): User,
    id: SharedAnswerId,
) -> Result<StatusCode, HttpError> {
    configured(sharing)?
        .shared_answers
        .delete(&user, valid(id)?)
        .await
        .map_err(AppError::from)?;
    Ok(StatusCode::NO_CONTENT)
}

fn configured(sharing: Option<Sharing>) -> Result<Sharing, AppError> {
    sharing.ok_or(AppError::SharingNotConfigured)
}

fn valid(id: SharedAnswerId) -> Result<Uuid, AppError> {
    id.map(|Path(id)| id)
        .map_err(|_| AppError::InvalidRequest("The shared answer ID must be a UUID"))
}

#[cfg(test)]
pub(super) mod tests {
    use axum::http::Method;
    use serde_json::{Value, json};

    use crate::{
        api_contract,
        auth::tests::{OTHER_USER_TOKEN, TOKEN},
        clients::{
            cognito::tests::CognitoFixture, dynamodb::tests::DynamoDbFixture,
            tug::tests::TugFixture,
        },
        domain::conversation::tests::{example, with_version},
        http::tests::Brook,
    };

    use super::*;

    const SHARE: &str = "/v1/shared-answers";
    const SHARER: &str = "sharer@example.com";
    const FRIEND: &str = "friend@example.com";
    const SHARER_SUBJECT: &str = "test-subject";
    const FRIEND_SUBJECT: &str = "another-test-subject";

    pub(crate) fn sharing(table: &DynamoDbFixture) -> Sharing {
        let users =
            CognitoFixture::with_users([(SHARER_SUBJECT, SHARER), (FRIEND_SUBJECT, FRIEND)]);
        Sharing {
            conversations: table.store(),
            shared_answers: table.shared_answers(),
            users: users.directory(),
        }
    }

    impl Brook {
        fn sharing_with(table: &DynamoDbFixture) -> Self {
            Self::serving(Some(table.store()), Some(sharing(table)))
        }

        async fn share(&self, token: &str, answer_id: &Value) -> (u16, Value) {
            let wanted = json!({"conversationId": example()["id"], "answerId": answer_id});
            self.call(token, Method::POST, SHARE, wanted.to_string())
                .await
        }
    }

    async fn brook_with_recorded_conversation() -> (Brook, DynamoDbFixture) {
        let table = DynamoDbFixture::default();
        table.record_all(SHARER_SUBJECT, with_version(0)).await;
        (Brook::sharing_with(&table), table)
    }

    fn path_of(shared: &Value) -> String {
        format!("{SHARE}/{}", shared["id"].as_str().unwrap())
    }

    fn answer_id() -> Value {
        api_contract::example("AnswerToShare")["answerId"].clone()
    }

    #[tokio::test]
    async fn shares_a_finished_answer_that_any_signed_in_user_can_read() {
        let (brook, table) = brook_with_recorded_conversation().await;

        let (status, shared) = brook.share(TOKEN, &answer_id()).await;
        let mut expected = api_contract::example("SharedAnswer");
        expected["id"] = shared["id"].clone();
        expected["sharedBy"] = json!(SHARER);
        expected["sharedByYou"] = json!(true);
        assert_eq!((status, &shared), (200, &expected));

        expected["sharedByYou"] = json!(false);
        assert_eq!(
            brook.get(OTHER_USER_TOKEN, &path_of(&shared)).await,
            (200, expected)
        );
        assert_eq!(brook.share(TOKEN, &answer_id()).await.1["id"], shared["id"]);

        table.record_all(FRIEND_SUBJECT, with_version(0)).await;
        let (_, same_answer_of_another) = brook.share(OTHER_USER_TOKEN, &answer_id()).await;
        assert_eq!(same_answer_of_another["sharedBy"], FRIEND);
        assert_ne!(same_answer_of_another["id"], shared["id"]);
    }

    #[tokio::test]
    async fn refuses_what_is_not_a_finished_answer_of_equity_research() {
        let (brook, _) = brook_with_recorded_conversation().await;
        let messages = example()["messages"].clone();
        let (failed, question) = (&messages[1]["id"], &messages[0]["id"]);
        let unknown = json!("9f9f9f9f-0000-4000-8000-000000000000");

        for not_an_answer in [failed, question, &unknown] {
            let (status, reply) = brook.share(TOKEN, not_an_answer).await;
            assert_eq!(
                (status, reply["code"].as_str()),
                (400, Some("not_shareable"))
            );
        }
        let (status, reply) = brook.share(OTHER_USER_TOKEN, &answer_id()).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (404, Some("conversation_not_found"))
        );

        let mut language_model = with_version(1);
        language_model["mode"] = json!("language-model");
        brook.put(TOKEN, &language_model).await;
        let (status, reply) = brook.share(TOKEN, &answer_id()).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (400, Some("not_shareable"))
        );
    }

    #[tokio::test]
    async fn refuses_an_answer_that_brook_did_not_record() {
        let brook = Brook::sharing_with(&DynamoDbFixture::default());
        brook.put(TOKEN, &with_version(0)).await;

        let (status, reply) = brook.share(TOKEN, &answer_id()).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (400, Some("not_recorded"))
        );
    }

    #[tokio::test]
    async fn keeps_a_shared_answer_as_a_conversation_of_the_readers_own() {
        let (brook, _) = brook_with_recorded_conversation().await;
        let (_, shared) = brook.share(TOKEN, &answer_id()).await;
        let copy = format!("{}/copy", path_of(&shared));

        let (status, kept) = brook.call(OTHER_USER_TOKEN, Method::POST, &copy, "").await;

        assert_eq!(status, 200);
        let messages = example()["messages"].as_array().unwrap()[2..].to_vec();
        let as_shared = json!({
            "id": shared["id"],
            "version": 1,
            "sharedBy": SHARER,
            "shownMessageId": answer_id(),
            "messages": messages,
        });
        for (field, value) in as_shared.as_object().unwrap() {
            assert_eq!(&kept[field], value, "{field}");
        }
        let at = format!("/v1/conversations/{}", shared["id"].as_str().unwrap());
        assert_eq!(brook.get(OTHER_USER_TOKEN, &at).await, (200, kept.clone()));
        assert_eq!(
            brook.call(OTHER_USER_TOKEN, Method::POST, &copy, "").await,
            (200, kept.clone())
        );

        let wanted = json!({"conversationId": shared["id"], "answerId": answer_id()});
        let (status, shared_on) = brook.post(OTHER_USER_TOKEN, SHARE, &wanted).await;
        assert_eq!((status, &shared_on["sharedBy"]), (200, &json!(FRIEND)));
        assert_eq!(shared_on["answer"], shared["answer"]);
    }

    #[tokio::test]
    async fn shares_past_a_failure_that_bridge_wrote_into_a_copy_that_goes_on() {
        let table = DynamoDbFixture::default();
        let brook = Brook::sharing_with(&table);
        let mut conversation = with_version(0);
        let messages = conversation["messages"].as_array_mut().unwrap();
        messages.drain(..2);
        let message = |id: &str, parent: &Value, role: &str, text: &str| {
            let mut message =
                json!({ "id": id, "parentId": parent["id"], "role": role, "text": text });
            if role == "assistant" {
                message["answeredAt"] = json!("2026-12-20T12:40:00Z");
            }
            message
        };
        let question = message(
            "7a000000-0000-4000-8000-000000000001",
            &messages[1],
            "user",
            "And in December?",
        );
        let mut failed = message(
            "7a000000-0000-4000-8000-000000000002",
            &question,
            "assistant",
            "",
        );
        failed["failure"] = json!({ "code": "busy", "message": "Tug is busy" });
        let follow_up = message(
            "7a000000-0000-4000-8000-000000000003",
            &failed,
            "user",
            "How about its sales?",
        );
        let answer = message(
            "7a000000-0000-4000-8000-000000000004",
            &follow_up,
            "assistant",
            "Its iPhone sales rose 6% in November.",
        );
        let recorded_pair = messages.clone();
        messages.extend([question.clone(), failed.clone(), follow_up, answer.clone()]);
        conversation["shownMessageId"] = answer["id"].clone();
        table
            .record_all_but(
                SHARER_SUBJECT,
                conversation,
                &[&question["id"], &failed["id"]],
            )
            .await;

        let (status, shared) = brook.share(TOKEN, &answer["id"]).await;

        assert_eq!(status, 200);
        assert_eq!(shared["earlierMessages"], json!(recorded_pair));
        assert_eq!(shared["question"]["parentId"], recorded_pair[1]["id"]);
        let copy = format!("{}/copy", path_of(&shared));
        let (status, mut kept) = brook.call(OTHER_USER_TOKEN, Method::POST, &copy, "").await;
        assert_eq!(status, 200);
        let copied = json!([
            recorded_pair[0],
            recorded_pair[1],
            shared["question"],
            shared["answer"]
        ]);
        assert_eq!(kept["messages"], copied);
        let next = message(
            "7a000000-0000-4000-8000-000000000005",
            &shared["answer"],
            "user",
            "And in December?",
        );
        kept["messages"].as_array_mut().unwrap().push(next.clone());
        kept["shownMessageId"] = next["id"].clone();
        assert_eq!(brook.put(OTHER_USER_TOKEN, &kept).await.0, 200);
        let saved = table
            .saved_with_fingerprints(FRIEND_SUBJECT, &shared["id"])
            .await;
        let id = saved.conversation.id;
        for message in &saved.conversation.messages()[..4] {
            assert!(saved.fingerprints.recorded(id, message));
        }
    }

    #[tokio::test]
    async fn shares_on_an_answer_that_tug_gave_in_a_kept_copy() {
        let (table, tug) = (DynamoDbFixture::default(), TugFixture::default());
        let brook = Brook::answering_and_sharing(tug.agent(), &table);
        table.record_all(SHARER_SUBJECT, with_version(0)).await;
        let (_, shared) = brook.share(TOKEN, &answer_id()).await;
        let copy = format!("{}/copy", path_of(&shared));
        let (_, mut kept) = brook.call(OTHER_USER_TOKEN, Method::POST, &copy, "").await;
        let follow_up = json!({
            "id": "7b000000-0000-4000-8000-000000000001",
            "parentId": shared["answer"]["id"],
            "role": "user",
            "text": "And in December?",
        });
        kept["messages"]
            .as_array_mut()
            .unwrap()
            .push(follow_up.clone());
        kept["shownMessageId"] = follow_up["id"].clone();
        assert_eq!(brook.put(OTHER_USER_TOKEN, &kept).await.0, 200);
        let tugs_answer_id = json!("7b000000-0000-4000-8000-000000000002");
        let question = json!({
            "prompt": follow_up["text"],
            "turns": [
                {"role": "user", "content": shared["question"]["text"]},
                {"role": "assistant", "content": shared["answer"]["text"]},
            ],
            "answerIds": {
                "conversationId": shared["id"],
                "questionId": follow_up["id"],
                "answerId": tugs_answer_id,
            },
        });
        let (status, _) = brook
            .call_for_text(
                OTHER_USER_TOKEN,
                Method::POST,
                "/v1/equity-research",
                question.to_string(),
            )
            .await;
        assert_eq!(status, 200);

        let wanted = json!({"conversationId": shared["id"], "answerId": tugs_answer_id});
        let (status, shared_on) = brook.post(OTHER_USER_TOKEN, SHARE, &wanted).await;

        assert_eq!((status, &shared_on["sharedBy"]), (200, &json!(FRIEND)));
        assert_eq!(shared_on["question"]["text"], follow_up["text"]);
        assert_eq!(
            shared_on["earlierMessages"],
            json!([shared["question"], shared["answer"]])
        );
    }

    #[tokio::test]
    async fn no_longer_serves_answers_shared_before_brook_recorded_them() {
        let (brook, table) = brook_with_recorded_conversation().await;
        let (_, shared) = brook.share(TOKEN, &answer_id()).await;
        table.set_everywhere("format", json!({"N": "1"}));
        let never_shared = format!("{SHARE}/9f9f9f9f-0000-4000-8000-000000000000");

        for path in [path_of(&shared), never_shared] {
            let read = brook.get(OTHER_USER_TOKEN, &path).await;
            let copy = format!("{path}/copy");
            let kept = brook.call(OTHER_USER_TOKEN, Method::POST, &copy, "").await;
            for (status, reply) in [read, kept] {
                assert_eq!(
                    (status, reply["code"].as_str()),
                    (404, Some("shared_answer_not_found")),
                    "{path}"
                );
            }
        }
    }

    #[tokio::test]
    async fn shares_only_for_a_user_whose_email_is_verified() {
        let table = DynamoDbFixture::default();
        let users = CognitoFixture::with_users([(SHARER_SUBJECT, SHARER)])
            .with_unverified_email(SHARER_SUBJECT);
        let unverified = Sharing {
            users: users.directory(),
            ..sharing(&table)
        };
        let brook = Brook::serving(Some(table.store()), Some(unverified));
        table.record_all(SHARER_SUBJECT, with_version(0)).await;

        let (status, reply) = brook.share(TOKEN, &answer_id()).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (403, Some("email_not_verified"))
        );
    }

    #[tokio::test]
    async fn lets_only_the_user_who_shared_it_stop_sharing_it() {
        let (brook, _) = brook_with_recorded_conversation().await;
        let (_, shared) = brook.share(TOKEN, &answer_id()).await;
        let path = path_of(&shared);

        let (status, reply) = brook
            .call(OTHER_USER_TOKEN, Method::DELETE, &path, "")
            .await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (403, Some("not_shared_by_you"))
        );
        assert_eq!(brook.get(OTHER_USER_TOKEN, &path).await.0, 200);

        for _ in 0..2 {
            let stopped = brook.call(TOKEN, Method::DELETE, &path, "").await;
            assert_eq!(stopped.0, 204);
        }
        let (status, reply) = brook.get(OTHER_USER_TOKEN, &path).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (404, Some("shared_answer_not_found"))
        );

        assert_eq!(brook.share(TOKEN, &answer_id()).await.1["id"], shared["id"]);
        assert_eq!(brook.get(OTHER_USER_TOKEN, &path).await.0, 200);
    }

    #[tokio::test]
    async fn hides_expired_shared_answers_that_dynamodb_still_has() {
        let table = DynamoDbFixture::default();
        let brook = Brook::sharing_with(&table);
        table.record_all(SHARER_SUBJECT, with_version(0)).await;
        let (_, shared) = brook.share(TOKEN, &answer_id()).await;
        table.set_everywhere("expiresAt", json!({"N": "1"}));

        assert_eq!(brook.get(OTHER_USER_TOKEN, &path_of(&shared)).await.0, 404);
    }

    #[tokio::test]
    async fn needs_its_table_and_cognito() {
        let without_sharing = Brook::serving(Some(DynamoDbFixture::default().store()), None);

        let (status, reply) = without_sharing.share(TOKEN, &answer_id()).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (503, Some("sharing_not_configured"))
        );
    }
}
