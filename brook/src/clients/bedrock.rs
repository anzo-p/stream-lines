use std::{sync::Arc, time::Duration};

use aws_sdk_bedrockruntime::{
    Client,
    error::ProvideErrorMetadata,
    operation::converse_stream::ConverseStreamOutput as BedrockStream,
    types::{
        ContentBlock, ContentBlockDelta, ConversationRole, ConverseStreamOutput,
        InferenceConfiguration, Message, StopReason,
    },
};
use serde::{Deserialize, Serialize};
use tokio::{
    sync::{OwnedSemaphorePermit, Semaphore},
    time::{Instant, timeout, timeout_at},
};
use tracing::warn;

const MAX_IN_FLIGHT: usize = 32;
const MAX_OUTPUT_TOKENS: i32 = 1024;
const START_TIMEOUT: Duration = Duration::from_secs(30);
const STREAM_IDLE_TIMEOUT: Duration = Duration::from_secs(60);
const MAX_STREAM_TIME: Duration = Duration::from_secs(300);

// The protocol of BedRock ConverseStream API is entirely defined by AWS
#[derive(Clone)]
pub struct BedrockChat {
    client: Client,
    model_id: Arc<str>,
    slots: Arc<Semaphore>,
}

impl BedrockChat {
    pub fn new(client: Client, model_id: String) -> Self {
        Self {
            client,
            model_id: model_id.into(),
            slots: Arc::new(Semaphore::new(MAX_IN_FLIGHT)),
        }
    }

    pub(crate) async fn start_stream(
        &self,
        messages: Vec<ChatMessage>,
    ) -> Result<ChatStream, ChatStreamError> {
        let messages = into_bedrock_messages(messages)?;
        let permit = self
            .slots
            .clone()
            .try_acquire_owned()
            .map_err(|_| ChatStreamError::Busy)?;
        let upstream = self
            .client
            .converse_stream()
            .model_id(self.model_id.as_ref())
            .set_messages(Some(messages))
            .inference_config(
                InferenceConfiguration::builder()
                    .max_tokens(MAX_OUTPUT_TOKENS)
                    .build(),
            );
        let upstream = timeout(START_TIMEOUT, upstream.send())
            .await
            .map_err(|_| ChatStreamError::OpenTimeout)?
            .map_err(|error| {
                warn!(
                    code = error
                        .as_service_error()
                        .and_then(ProvideErrorMetadata::code)
                        .unwrap_or("transport"),
                    "Bedrock rejected chat stream"
                );
                ChatStreamError::OpenFailed
            })?;
        Ok(ChatStream {
            upstream,
            deadline: Instant::now() + MAX_STREAM_TIME,
            stop_reason: None,
            usage: None,
            _permit: permit,
        })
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
    deadline: Instant,
    stop_reason: Option<StopReason>,
    usage: Option<Usage>,
    _permit: OwnedSemaphorePermit,
}

pub(crate) enum BedrockChatEvent {
    Delta(String),
    Done(String, Option<Usage>),
}

pub(crate) enum ChatStreamError {
    EncodeMessages,
    Busy,
    OpenTimeout,
    OpenFailed,
    Timeout,
    Interrupted,
    Incomplete,
}

impl ChatStream {
    pub(crate) async fn next_event(&mut self) -> Result<BedrockChatEvent, ChatStreamError> {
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
                Ok(Err(_)) => {
                    warn!("Bedrock chat stream interrupted");
                    return Err(ChatStreamError::Interrupted);
                }
                Err(_) => return Err(ChatStreamError::Timeout),
            }
        }
    }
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
