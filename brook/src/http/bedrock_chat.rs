use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    http::{HeaderValue, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
    routing::post,
};
use serde::{Deserialize, Serialize};

use crate::{
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::bedrock::{BedrockChat, BedrockChatEvent, ChatMessage, ChatRole, ChatStream, Usage},
    conversation::CONVERSATION,
};

use super::error_response::HttpError;

pub(super) fn router(chat: BedrockChat) -> Router {
    Router::new()
        .route("/v1/chat", post(reply))
        .with_state(chat)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ChatRequest {
    messages: Vec<ChatMessage>,
    stream: Option<bool>,
}

#[derive(Serialize)]
struct TextDelta<'a> {
    text: &'a str,
}

#[derive(Serialize)]
struct Completion {
    stop_reason: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    usage: Option<Usage>,
}

#[derive(Serialize)]
struct BufferedReply {
    text: String,
    #[serde(flatten)]
    completion: Completion,
}

async fn reply(
    State(chat): State<BedrockChat>,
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
    let mut response = if stream_response {
        sse_reply(stream)
    } else {
        json_reply(stream).await?
    };
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    Ok(response)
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
    let max_question_chars = CONVERSATION.max_prompt_chars;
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
    let limits = &CONVERSATION.chat;
    if messages.len() > limits.max_messages || chars > limits.max_chars {
        return Err(AppError::ChatTooLong {
            max_messages: limits.max_messages,
            max_chars: limits.max_chars,
        });
    }
    Ok(())
}

fn sse_reply(mut stream: ChatStream) -> Response {
    // Poll upstream as the client consumes the response. The stream owns its
    // concurrency permit until the response ends or the client disconnects.
    let events = async_stream::stream! {
        loop {
            match stream.next_event().await.map_err(AppError::from) {
                Ok(BedrockChatEvent::Delta(text)) => {
                    yield Event::default().event("delta").json_data(TextDelta { text: &text });
                }
                Ok(BedrockChatEvent::Done(reason, usage)) => {
                    let completion = Completion { stop_reason: reason, usage };
                    yield Event::default().event("done").json_data(completion);
                    break;
                }
                Err(error) => {
                    yield Event::default().event("error").json_data(HttpError::from(error).into_payload());
                    break;
                }
            }
        }
    };
    Sse::new(events)
        .keep_alive(
            KeepAlive::new()
                .interval(CONVERSATION.stream_keepalive())
                .text("keepalive"),
        )
        .into_response()
}

async fn json_reply(mut stream: ChatStream) -> Result<Response, HttpError> {
    let mut text = String::new();
    loop {
        match stream.next_event().await.map_err(AppError::from)? {
            BedrockChatEvent::Delta(delta) => text.push_str(&delta),
            BedrockChatEvent::Done(reason, usage) => {
                return Ok(Json(BufferedReply {
                    text,
                    completion: Completion {
                        stop_reason: reason,
                        usage,
                    },
                })
                .into_response());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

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
        let (max_question_chars, limits) = (CONVERSATION.max_prompt_chars, &CONVERSATION.chat);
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

    #[test]
    fn preserves_completion_and_buffered_reply_shapes() {
        let completion = Completion {
            stop_reason: "end_turn".to_owned(),
            usage: Some(Usage {
                input_tokens: 20,
                output_tokens: 10,
            }),
        };
        assert_eq!(
            serde_json::to_value(&completion).unwrap(),
            json!({"stop_reason": "end_turn", "usage": {"input_tokens": 20, "output_tokens": 10}}),
        );
        assert_eq!(
            serde_json::to_value(BufferedReply {
                text: "answer".to_owned(),
                completion,
            })
            .unwrap(),
            json!({"text": "answer", "stop_reason": "end_turn", "usage": {"input_tokens": 20, "output_tokens": 10}}),
        );
        assert_eq!(
            serde_json::to_value(Completion {
                stop_reason: "end_turn".to_owned(),
                usage: None,
            })
            .unwrap(),
            json!({"stop_reason": "end_turn"}),
        );
    }
}
