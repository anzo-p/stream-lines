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
    reply_stream::{Delta, Done, ReplyStreamEvent},
};

// The protocol of Bedrock ConverseStream API is entirely defined by AWS
#[derive(Clone)]
pub struct LanguageModel {
    client: Client,
    model_id: Arc<str>,
}

impl LanguageModel {
    pub fn new(client: Client, model_id: String) -> Self {
        Self {
            client,
            model_id: model_id.into(),
        }
    }

    pub(crate) async fn start_stream(
        &self,
        user: &AuthenticatedUser,
        messages: Vec<Turn>,
    ) -> Result<ConverseStream, ConverseStreamError> {
        let started = Instant::now();
        let upstream = self
            .open(messages)
            .await
            .inspect_err(|error| log_failure(&user.subject, started, error))?;
        Ok(ConverseStream {
            upstream,
            user: user.subject.clone(),
            started,
            deadline: Instant::now() + CONVERSATION_SETTINGS.language_model_stream_patience(),
            stop_reason: None,
            usage: None,
        })
    }

    async fn open(&self, messages: Vec<Turn>) -> Result<BedrockStream, ConverseStreamError> {
        let request = self
            .client
            .converse_stream()
            .model_id(self.model_id.as_ref())
            .set_messages(Some(into_bedrock_messages(messages)?))
            .inference_config(
                InferenceConfiguration::builder()
                    .max_tokens(CONVERSATION_SETTINGS.language_model.max_tokens)
                    .build(),
            );
        timeout(
            CONVERSATION_SETTINGS.language_model_start_patience(),
            request.send(),
        )
        .await
        .map_err(|_| ConverseStreamError::OpenTimeout)?
        .map_err(|error| ConverseStreamError::OpenFailed(aws_error_code(&error)))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Turn {
    pub(crate) role: Role,
    pub(crate) content: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Role {
    User,
    Assistant,
}

/// The tokens the model read and wrote, for Brook's log.
struct Usage {
    input_tokens: i32,
    output_tokens: i32,
}

pub(crate) struct ConverseStream {
    upstream: BedrockStream,
    user: String,
    started: Instant,
    deadline: Instant,
    stop_reason: Option<StopReason>,
    usage: Option<Usage>,
}

pub(crate) enum ConverseStreamError {
    EncodeMessages,
    OpenTimeout,
    OpenFailed(String),
    Timeout,
    Interrupted(String),
    Incomplete,
}

impl ConverseStreamError {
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

impl ConverseStream {
    pub(crate) async fn next_event(&mut self) -> Result<ReplyStreamEvent, ConverseStreamError> {
        let result = self.read_event().await;
        match &result {
            Ok(ReplyStreamEvent::Done(_)) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                stop_reason = self.stop_reason.as_ref().map(StopReason::as_str),
                input_tokens = self.usage.as_ref().map(|usage| usage.input_tokens),
                output_tokens = self.usage.as_ref().map(|usage| usage.output_tokens),
                "Language model reply completed"
            ),
            Ok(_) => {}
            Err(error) => log_failure(&self.user, self.started, error),
        }
        result
    }

    async fn read_event(&mut self) -> Result<ReplyStreamEvent, ConverseStreamError> {
        loop {
            let poll_deadline = self
                .deadline
                .min(Instant::now() + CONVERSATION_SETTINGS.language_model_pause_patience());
            match timeout_at(poll_deadline, self.upstream.stream.recv()).await {
                Ok(Ok(Some(ConverseStreamOutput::ContentBlockDelta(event)))) => {
                    if let Some(ContentBlockDelta::Text(text)) = event.delta {
                        return Ok(ReplyStreamEvent::Delta(Delta { text }));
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
                    return match self.stop_reason {
                        Some(_) => Ok(ReplyStreamEvent::Done(Done {
                            conversation_version: None,
                        })),
                        None => Err(ConverseStreamError::Incomplete),
                    };
                }
                Ok(Err(error)) => {
                    return Err(ConverseStreamError::Interrupted(aws_error_code(&error)));
                }
                Err(_) => return Err(ConverseStreamError::Timeout),
            }
        }
    }
}

fn log_failure(user: &str, started: Instant, error: &ConverseStreamError) {
    warn!(
        user,
        elapsed_ms = started.elapsed().as_millis(),
        error_code = error.code(),
        "Language model reply failed"
    );
}

fn aws_error_code<E: ProvideErrorMetadata, R>(error: &SdkError<E, R>) -> String {
    error
        .as_service_error()
        .and_then(ProvideErrorMetadata::code)
        .unwrap_or("transport")
        .to_owned()
}

fn into_bedrock_messages(messages: Vec<Turn>) -> Result<Vec<Message>, ConverseStreamError> {
    let messages: Result<Vec<_>, _> = messages
        .into_iter()
        .map(|message| {
            let role = match message.role {
                Role::User => ConversationRole::User,
                Role::Assistant => ConversationRole::Assistant,
            };
            Message::builder()
                .role(role)
                .content(ContentBlock::Text(message.content))
                .build()
        })
        .collect();
    messages.map_err(|_| ConverseStreamError::EncodeMessages)
}
