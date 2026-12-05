use std::time::Duration;

use axum::{
    Json, Router,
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
    clients::bedrock::{BedrockChat, ChatEvent, ChatMessage, ChatRole, ChatStream, Usage},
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
    payload: Result<Json<ChatRequest>, JsonRejection>,
) -> Result<Response, HttpError> {
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing messages")
    })?;
    let stream_response = request.stream.unwrap_or(true);
    validate_messages(&request.messages)?;
    let stream = chat
        .start_stream(request.messages)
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
    if !matches!(
        messages.first(),
        Some(ChatMessage {
            role: ChatRole::User,
            ..
        })
    ) || messages
        .iter()
        .any(|message| message.content.trim().is_empty())
    {
        return Err(AppError::InvalidMessages(
            "Provide nonempty messages starting with a user message",
        ));
    }
    Ok(())
}

fn sse_reply(mut stream: ChatStream) -> Response {
    // Poll upstream as the client consumes the response. The stream owns its
    // concurrency permit until the response ends or the client disconnects.
    let events = async_stream::stream! {
        loop {
            match stream.next_event().await.map_err(AppError::from) {
                Ok(ChatEvent::Delta(text)) => {
                    yield Event::default().event("delta").json_data(TextDelta { text: &text });
                }
                Ok(ChatEvent::Done(reason, usage)) => {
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
                .interval(Duration::from_secs(15))
                .text("keepalive"),
        )
        .into_response()
}

async fn json_reply(mut stream: ChatStream) -> Result<Response, HttpError> {
    let mut text = String::new();
    loop {
        match stream.next_event().await.map_err(AppError::from)? {
            ChatEvent::Delta(delta) => text.push_str(&delta),
            ChatEvent::Done(reason, usage) => {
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
    fn requires_nonempty_messages_beginning_with_a_user_message() {
        for messages in [
            json!([]),
            json!([{"role": "assistant", "content": "text"}]),
            json!([{"role": "user", "content": "  "}]),
        ] {
            let request: ChatRequest =
                serde_json::from_value(json!({"messages": messages})).unwrap();
            assert!(validate_messages(&request.messages).is_err());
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
