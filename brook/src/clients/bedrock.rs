use std::{sync::Arc, time::Duration};

use aws_sdk_bedrockruntime::{
    Client,
    error::{ProvideErrorMetadata, SdkError},
    operation::converse_stream::ConverseStreamOutput as BedrockStream,
    types::{
        ContentBlock, ContentBlockDelta, ConversationRole, ConverseStreamOutput,
        InferenceConfiguration, Message, StopReason,
    },
};
use serde::{Deserialize, Serialize};
use tokio::time::{Instant, timeout, timeout_at};
use tracing::{info, warn};

use crate::auth::AuthenticatedUser;

const MAX_OUTPUT_TOKENS: i32 = 1024;
const START_TIMEOUT: Duration = Duration::from_secs(30);
const STREAM_IDLE_TIMEOUT: Duration = Duration::from_secs(60);
const MAX_STREAM_TIME: Duration = Duration::from_secs(300);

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
            deadline: Instant::now() + MAX_STREAM_TIME,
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
                    .max_tokens(MAX_OUTPUT_TOKENS)
                    .build(),
            );
        timeout(START_TIMEOUT, request.send())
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

#[derive(Serialize)]
pub(crate) struct Usage {
    pub(crate) input_tokens: i32,
    pub(crate) output_tokens: i32,
}

pub(crate) struct ChatStream {
    upstream: BedrockStream,
    user: String,
    started: Instant,
    deadline: Instant,
    stop_reason: Option<StopReason>,
    usage: Option<Usage>,
}

pub(crate) enum BedrockChatEvent {
    Delta(String),
    Done(String, Option<Usage>),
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
    pub(crate) async fn next_event(&mut self) -> Result<BedrockChatEvent, ChatStreamError> {
        let result = self.read_event().await;
        match &result {
            Ok(BedrockChatEvent::Delta(_)) => {}
            Ok(BedrockChatEvent::Done(stop_reason, usage)) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                stop_reason = stop_reason.as_str(),
                input_tokens = usage.as_ref().map(|usage| usage.input_tokens),
                output_tokens = usage.as_ref().map(|usage| usage.output_tokens),
                "Bedrock chat completed"
            ),
            Err(error) => log_failure(&self.user, self.started, error),
        }
        result
    }

    async fn read_event(&mut self) -> Result<BedrockChatEvent, ChatStreamError> {
        loop {
            let poll_deadline = self.deadline.min(Instant::now() + STREAM_IDLE_TIMEOUT);
            match timeout_at(poll_deadline, self.upstream.stream.recv()).await {
                Ok(Ok(Some(ConverseStreamOutput::ContentBlockDelta(event)))) => {
                    if let Some(ContentBlockDelta::Text(text)) = event.delta {
                        return Ok(BedrockChatEvent::Delta(text));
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
                        .map(|reason| {
                            BedrockChatEvent::Done(reason.as_str().to_owned(), self.usage.take())
                        })
                        .ok_or(ChatStreamError::Incomplete);
                }
                Ok(Err(error)) => return Err(ChatStreamError::Interrupted(aws_error_code(&error))),
                Err(_) => return Err(ChatStreamError::Timeout),
            }
        }
    }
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
