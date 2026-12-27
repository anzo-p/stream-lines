use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    response::Response,
    routing::post,
};
use serde::Deserialize;

use crate::{
    answer_recorder::AnswerRecorder,
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::{bedrock::LanguageModel, dynamodb::ConversationStore},
    config::CONVERSATION_SETTINGS,
    conversation::{AnswerIds, Turn},
};

use super::{
    error_response::HttpError, reply_stream::ReplyStream, turns::check_turns_and_question,
};

pub(super) fn router(language_model: LanguageModel, store: Option<ConversationStore>) -> Router {
    Router::new()
        .route("/v1/language-model", post(reply))
        .with_state((language_model, store))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LanguageModelQuestion {
    messages: Vec<Turn>,
    #[serde(rename = "answerIds")]
    answer_ids: Option<AnswerIds>,
}

async fn reply(
    State((language_model, store)): State<(LanguageModel, Option<ConversationStore>)>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<LanguageModelQuestion>, JsonRejection>,
) -> Result<Response, HttpError> {
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing messages")
    })?;
    check_turns_and_question(
        &request.messages,
        &CONVERSATION_SETTINGS.language_model_limits,
    )?;
    let stream = language_model
        .start_stream(&user, request.messages)
        .await
        .map_err(AppError::from)?;
    let recorder = store
        .zip(request.answer_ids)
        .map(|(store, answer_ids)| AnswerRecorder::new(store, user, answer_ids));
    Ok(ReplyStream::LanguageModel(stream).respond(recorder))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reads_the_question_of_the_protocol() {
        let question: LanguageModelQuestion =
            serde_json::from_value(crate::api_contract::example("LanguageModelQuestion")).unwrap();
        assert!(
            check_turns_and_question(
                &question.messages,
                &CONVERSATION_SETTINGS.language_model_limits
            )
            .is_ok()
        );
        assert!(question.answer_ids.is_some());
    }

    #[test]
    fn accepts_the_supported_roles_and_rejects_other_message_shapes() {
        let request: LanguageModelQuestion = serde_json::from_value(json!({
            "messages": [
                {"role": "user", "content": "question"},
                {"role": "assistant", "content": "answer"},
                {"role": "user", "content": "follow-up"},
            ],
        }))
        .unwrap();
        assert!(
            check_turns_and_question(
                &request.messages,
                &CONVERSATION_SETTINGS.language_model_limits
            )
            .is_ok()
        );

        for invalid in [
            json!({"role": "system", "content": "text"}),
            json!({"role": "user", "content": "text", "extra": true}),
            json!({"role": "user"}),
            json!({"role": "user", "content": 42}),
        ] {
            assert!(
                serde_json::from_value::<LanguageModelQuestion>(json!({"messages": [invalid]}))
                    .is_err()
            );
        }
    }

    #[test]
    fn requires_nonempty_alternating_messages_from_and_to_the_user() {
        let (user, assistant) = (
            json!({"role": "user", "content": "text"}),
            json!({"role": "assistant", "content": "text"}),
        );
        for messages in [
            json!([]),
            json!([assistant]),
            json!([{"role": "user", "content": "  "}]),
            json!([user, assistant]),
            json!([user, user]),
            json!([user, assistant, assistant]),
        ] {
            let request: LanguageModelQuestion =
                serde_json::from_value(json!({"messages": messages})).unwrap();
            assert!(
                check_turns_and_question(
                    &request.messages,
                    &CONVERSATION_SETTINGS.language_model_limits
                )
                .is_err()
            );
        }
    }

    #[test]
    fn limits_each_question_and_the_whole_conversation() {
        let turn = |index: usize, content: String| {
            let role = if index.is_multiple_of(2) {
                "user"
            } else {
                "assistant"
            };
            json!({"role": role, "content": content})
        };
        let ask = |contents: Vec<String>| -> LanguageModelQuestion {
            let messages: Vec<_> = contents
                .into_iter()
                .enumerate()
                .map(|(index, content)| turn(index, content))
                .collect();
            serde_json::from_value(json!({ "messages": messages })).unwrap()
        };
        let (max_question_chars, limits) = (
            CONVERSATION_SETTINGS.max_prompt_chars,
            &CONVERSATION_SETTINGS.language_model_limits,
        );
        let question = "q".repeat(max_question_chars);
        let answer = "a".repeat(limits.max_chars - 2 * max_question_chars);

        let fits = ask(vec![question.clone(), answer.clone(), question.clone()]);
        assert!(
            check_turns_and_question(&fits.messages, &CONVERSATION_SETTINGS.language_model_limits)
                .is_ok()
        );

        for (contents, code) in [
            (vec![question.clone() + "q"], "invalid_prompt"),
            (
                vec![question.clone(), answer + "a", question],
                "question_too_long",
            ),
            (
                vec!["x".to_owned(); limits.max_messages + 1],
                "question_too_long",
            ),
        ] {
            let request = ask(contents);
            let error = check_turns_and_question(
                &request.messages,
                &CONVERSATION_SETTINGS.language_model_limits,
            )
            .unwrap_err();
            assert_eq!(error.details().0, code);
        }
    }
}
