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
    clients::{
        bedrock::{BedrockChat, ChatMessage, ChatRole},
        dynamodb::ConversationStore,
    },
    config::CONVERSATION_SETTINGS,
    conversation::AnswerIds,
};

use super::{error_response::HttpError, replies::Replies};

pub(super) fn router(chat: BedrockChat, store: Option<ConversationStore>) -> Router {
    Router::new()
        .route("/v1/chat", post(reply))
        .with_state((chat, store))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ChatRequest {
    messages: Vec<ChatMessage>,
    stream: Option<bool>,
    #[serde(rename = "answerIds")]
    answer_ids: Option<AnswerIds>,
}

async fn reply(
    State((chat, store)): State<(BedrockChat, Option<ConversationStore>)>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<ChatRequest>, JsonRejection>,
) -> Result<Response, HttpError> {
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing messages")
    })?;
    let stream_response = request.stream.unwrap_or(true);
    validate_messages(&request.messages)?;
    let stream = chat
        .start_stream(&user, request.messages)
        .await
        .map_err(AppError::from)?;
    let recorder = store
        .zip(request.answer_ids)
        .map(|(store, answer_ids)| AnswerRecorder::new(store, user, answer_ids));
    Replies::Chat(stream)
        .respond(stream_response, recorder)
        .await
}

fn validate_messages(messages: &[ChatMessage]) -> Result<(), AppError> {
    let turns_alternate_from_user = messages.iter().enumerate().all(|(index, message)| {
        matches!(
            (index % 2, &message.role),
            (0, ChatRole::User) | (1, ChatRole::Assistant)
        )
    });
    let ends_with_user = messages.len() % 2 == 1;
    if !turns_alternate_from_user
        || !ends_with_user
        || messages
            .iter()
            .any(|message| message.content.trim().is_empty())
    {
        return Err(AppError::InvalidMessages(
            "Provide nonempty messages that alternate between user and assistant, starting and ending with a user message",
        ));
    }
    let max_question_chars = CONVERSATION_SETTINGS.max_prompt_chars;
    if messages.iter().any(|message| {
        matches!(message.role, ChatRole::User)
            && message.content.chars().count() > max_question_chars
    }) {
        return Err(AppError::InvalidPrompt(max_question_chars));
    }
    let chars: usize = messages
        .iter()
        .map(|message| message.content.chars().count())
        .sum();
    let limits = &CONVERSATION_SETTINGS.chat;
    if messages.len() > limits.max_messages || chars > limits.max_chars {
        return Err(AppError::ChatTooLong {
            max_messages: limits.max_messages,
            max_chars: limits.max_chars,
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reads_the_question_of_the_protocol() {
        let question: ChatRequest =
            serde_json::from_value(crate::brook_api::example("ChatQuestion")).unwrap();
        assert!(validate_messages(&question.messages).is_ok());
        assert!(question.answer_ids.is_some());
    }

    #[test]
    fn accepts_the_supported_roles_and_rejects_other_message_shapes() {
        let request: ChatRequest = serde_json::from_value(json!({
            "messages": [
                {"role": "user", "content": "question"},
                {"role": "assistant", "content": "answer"},
                {"role": "user", "content": "follow-up"},
            ],
        }))
        .unwrap();
        assert!(validate_messages(&request.messages).is_ok());

        for invalid in [
            json!({"role": "system", "content": "text"}),
            json!({"role": "user", "content": "text", "extra": true}),
            json!({"role": "user"}),
            json!({"role": "user", "content": 42}),
        ] {
            assert!(serde_json::from_value::<ChatRequest>(json!({"messages": [invalid]})).is_err());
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
            let request: ChatRequest =
                serde_json::from_value(json!({"messages": messages})).unwrap();
            assert!(validate_messages(&request.messages).is_err());
        }
    }

    #[test]
    fn limits_each_question_and_the_whole_chat() {
        let turn = |index: usize, content: String| {
            let role = if index.is_multiple_of(2) {
                "user"
            } else {
                "assistant"
            };
            json!({"role": role, "content": content})
        };
        let chat = |contents: Vec<String>| -> ChatRequest {
            let messages: Vec<_> = contents
                .into_iter()
                .enumerate()
                .map(|(index, content)| turn(index, content))
                .collect();
            serde_json::from_value(json!({ "messages": messages })).unwrap()
        };
        let (max_question_chars, limits) = (
            CONVERSATION_SETTINGS.max_prompt_chars,
            &CONVERSATION_SETTINGS.chat,
        );
        let question = "q".repeat(max_question_chars);
        let answer = "a".repeat(limits.max_chars - 2 * max_question_chars);

        let fits = chat(vec![question.clone(), answer.clone(), question.clone()]);
        assert!(validate_messages(&fits.messages).is_ok());

        for (contents, code) in [
            (vec![question.clone() + "q"], "invalid_prompt"),
            (
                vec![question.clone(), answer + "a", question],
                "chat_too_long",
            ),
            (
                vec!["x".to_owned(); limits.max_messages + 1],
                "chat_too_long",
            ),
        ] {
            let request = chat(contents);
            let error = validate_messages(&request.messages).unwrap_err();
            assert_eq!(error.details().0, code);
        }
    }
}
