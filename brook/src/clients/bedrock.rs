use std::sync::Arc;

use aws_sdk_bedrockruntime::{
    Client,
    error::{ProvideErrorMetadata, SdkError},
    operation::converse_stream::ConverseStreamOutput as BedrockStream,
    types::{
        ContentBlock, ContentBlockDelta, ConversationRole, ConverseStreamOutput,
        InferenceConfiguration, Message, StopReason,
    },
};
use serde::Deserialize;
use tokio::time::{Instant, timeout, timeout_at};
use tracing::{info, warn};

use crate::{
    auth::AuthenticatedUser,
    config::CONVERSATION_SETTINGS,
    reply_events::{Delta, Done, ReplyEvent, Usage},
};

// The protocol of Bedrock ConverseStream API is entirely defined by AWS
#[derive(Clone)]
pub struct BedrockChat {
    client: Client,
    model_id: Arc<str>,
}

impl BedrockChat {
    pub fn new(client: Client, model_id: String) -> Self {
        Self {
            client,
            model_id: model_id.into(),
        }
    }

    pub(crate) async fn start_stream(
        &self,
        user: &AuthenticatedUser,
        messages: Vec<ChatMessage>,
    ) -> Result<ChatStream, ChatStreamError> {
        let started = Instant::now();
        let upstream = self
            .open(messages)
            .await
            .inspect_err(|error| log_failure(&user.subject, started, error))?;
        Ok(ChatStream {
            upstream,
            user: user.subject.clone(),
            started,
            deadline: Instant::now() + CONVERSATION_SETTINGS.chat_stream_patience(),
            stop_reason: None,
            usage: None,
        })
    }

    async fn open(&self, messages: Vec<ChatMessage>) -> Result<BedrockStream, ChatStreamError> {
        let request = self
            .client
            .converse_stream()
            .model_id(self.model_id.as_ref())
            .set_messages(Some(into_bedrock_messages(messages)?))
            .inference_config(
                InferenceConfiguration::builder()
                    .max_tokens(CONVERSATION_SETTINGS.chat_model.max_tokens)
                    .build(),
            );
        timeout(CONVERSATION_SETTINGS.chat_start_patience(), request.send())
            .await
            .map_err(|_| ChatStreamError::OpenTimeout)?
            .map_err(|error| ChatStreamError::OpenFailed(aws_error_code(&error)))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ChatMessage {
    pub(crate) role: ChatRole,
    pub(crate) content: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum ChatRole {
    User,
    Assistant,
}

pub(crate) struct ChatStream {
    upstream: BedrockStream,
    user: String,
    started: Instant,
    deadline: Instant,
    stop_reason: Option<StopReason>,
    usage: Option<Usage>,
}

pub(crate) enum ChatStreamError {
    EncodeMessages,
    OpenTimeout,
    OpenFailed(String),
    Timeout,
    Interrupted(String),
    Incomplete,
}

impl ChatStreamError {
    fn code(&self) -> &str {
        match self {
            Self::EncodeMessages => "encode_messages",
            Self::OpenTimeout => "open_timeout",
            Self::OpenFailed(code) | Self::Interrupted(code) => code,
            Self::Timeout => "timeout",
            Self::Incomplete => "incomplete",
        }
    }
}

impl ChatStream {
    pub(crate) async fn next_event(&mut self) -> Result<ReplyEvent, ChatStreamError> {
        let result = self.read_event().await;
        match &result {
            Ok(ReplyEvent::Done(done)) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                stop_reason = done.stop_reason.as_deref(),
                input_tokens = done.usage.as_ref().map(|usage| usage.input_tokens),
                output_tokens = done.usage.as_ref().map(|usage| usage.output_tokens),
                "Bedrock chat completed"
            ),
            Ok(_) => {}
            Err(error) => log_failure(&self.user, self.started, error),
        }
        result
    }

    async fn read_event(&mut self) -> Result<ReplyEvent, ChatStreamError> {
        loop {
            let poll_deadline = self
                .deadline
                .min(Instant::now() + CONVERSATION_SETTINGS.chat_pause_patience());
            match timeout_at(poll_deadline, self.upstream.stream.recv()).await {
                Ok(Ok(Some(ConverseStreamOutput::ContentBlockDelta(event)))) => {
                    if let Some(ContentBlockDelta::Text(text)) = event.delta {
                        return Ok(ReplyEvent::Delta(Delta { text }));
                    }
                }
                Ok(Ok(Some(ConverseStreamOutput::MessageStop(event)))) => {
                    self.stop_reason = Some(event.stop_reason);
                }
                Ok(Ok(Some(ConverseStreamOutput::Metadata(event)))) => {
                    if let Some(tokens) = event.usage() {
                        self.usage = Some(Usage {
                            input_tokens: tokens.input_tokens(),
                            output_tokens: tokens.output_tokens(),
                        });
                    }
                }
                Ok(Ok(Some(_))) => {}
                Ok(Ok(None)) => {
                    return self
                        .stop_reason
                        .take()
                        .map(|reason| completed(&reason, self.usage.take()))
                        .ok_or(ChatStreamError::Incomplete);
                }
                Ok(Err(error)) => return Err(ChatStreamError::Interrupted(aws_error_code(&error))),
                Err(_) => return Err(ChatStreamError::Timeout),
            }
        }
    }
}

fn completed(stop_reason: &StopReason, usage: Option<Usage>) -> ReplyEvent {
    ReplyEvent::Done(Done {
        query_ids: Vec::new(),
        stop_reason: Some(stop_reason.as_str().to_owned()),
        usage,
        conversation_version: None,
    })
}

fn log_failure(user: &str, started: Instant, error: &ChatStreamError) {
    warn!(
        user,
        elapsed_ms = started.elapsed().as_millis(),
        error_code = error.code(),
        "Bedrock chat failed"
    );
}

fn aws_error_code<E: ProvideErrorMetadata, R>(error: &SdkError<E, R>) -> String {
    error
        .as_service_error()
        .and_then(ProvideErrorMetadata::code)
        .unwrap_or("transport")
        .to_owned()
}

fn into_bedrock_messages(messages: Vec<ChatMessage>) -> Result<Vec<Message>, ChatStreamError> {
    let messages: Result<Vec<_>, _> = messages
        .into_iter()
        .map(|message| {
            let role = match message.role {
                ChatRole::User => ConversationRole::User,
                ChatRole::Assistant => ConversationRole::Assistant,
            };
            Message::builder()
                .role(role)
                .content(ContentBlock::Text(message.content))
                .build()
        })
        .collect();
    messages.map_err(|_| ChatStreamError::EncodeMessages)
}

#[cfg(test)]
mod tests {
    use crate::reply_events::tests::example;

    use super::*;

    #[test]
    fn ends_a_chat_like_the_protocol_example() {
        let usage = Usage {
            input_tokens: 412,
            output_tokens: 96,
        };
        assert_eq!(
            serde_json::to_value(completed(&StopReason::EndTurn, Some(usage))).unwrap(),
            example("done", &["query_ids", "stop_reason", "usage"]),
        );
    }
}
