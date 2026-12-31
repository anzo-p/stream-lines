use std::sync::Arc;

use aws_sdk_bedrockruntime::{
    Client,
    error::{ProvideErrorMetadata, SdkError},
    operation::converse_stream::ConverseStreamOutput as BedrockStream,
    types::{
        ContentBlock, ContentBlockDelta, ConversationRole, ConverseOutput, ConverseStreamOutput,
        InferenceConfiguration, Message, StopReason, SystemContentBlock,
    },
};
use tokio::time::{Instant, timeout, timeout_at};
use tracing::{info, warn};

use crate::{
    auth::AuthenticatedUser,
    config::CONVERSATION_SETTINGS,
    domain::{
        conversation::{Role, Turn},
        reply_stream::{Delta, Done, ReplyStreamEvent},
    },
};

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
            .system(SystemContentBlock::Text(
                CONVERSATION_SETTINGS.language_model.instruction.clone(),
            ))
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

    pub(crate) async fn title(
        &self,
        user: &AuthenticatedUser,
        question: String,
    ) -> Result<String, TitleError> {
        let started = Instant::now();
        let result = self.ask_for_title(question).await;
        match &result {
            Ok((_, usage)) => info!(
                user = user.subject.as_str(),
                elapsed_ms = started.elapsed().as_millis(),
                input_tokens = usage.as_ref().map(|usage| usage.input_tokens),
                output_tokens = usage.as_ref().map(|usage| usage.output_tokens),
                "Language model title completed"
            ),
            Err(error) => warn!(
                user = user.subject.as_str(),
                elapsed_ms = started.elapsed().as_millis(),
                error_code = error.code(),
                "Language model title failed"
            ),
        }
        result.map(|(title, _)| title)
    }

    async fn ask_for_title(&self, question: String) -> Result<(String, Option<Usage>), TitleError> {
        let settings = &CONVERSATION_SETTINGS.titles;
        let question = Message::builder()
            .role(ConversationRole::User)
            .content(ContentBlock::Text(question))
            .build()
            .map_err(|_| TitleError::EncodeQuestion)?;
        let request = self
            .client
            .converse()
            .model_id(self.model_id.as_ref())
            .system(SystemContentBlock::Text(settings.instruction.clone()))
            .messages(question)
            .inference_config(
                InferenceConfiguration::builder()
                    .max_tokens(settings.max_tokens)
                    .build(),
            );
        let reply = timeout(CONVERSATION_SETTINGS.title_patience(), request.send())
            .await
            .map_err(|_| TitleError::Timeout)?
            .map_err(|error| TitleError::Failed(aws_error_code(&error)))?;
        let usage = reply.usage().map(|tokens| Usage {
            input_tokens: tokens.input_tokens(),
            output_tokens: tokens.output_tokens(),
        });
        let text: String = match reply.output() {
            Some(ConverseOutput::Message(message)) => message
                .content()
                .iter()
                .filter_map(|block| block.as_text().ok())
                .map(String::as_str)
                .collect(),
            _ => String::new(),
        };
        let title = tidied(&text, settings.max_words).ok_or(TitleError::Empty)?;
        Ok((title, usage))
    }
}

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

pub(crate) enum TitleError {
    EncodeQuestion,
    Timeout,
    Failed(String),
    Empty,
}

impl TitleError {
    fn code(&self) -> &str {
        match self {
            Self::EncodeQuestion => "encode_question",
            Self::Timeout => "timeout",
            Self::Failed(code) => code,
            Self::Empty => "empty",
        }
    }
}

fn tidied(title: &str, max_words: usize) -> Option<String> {
    let is_quote = |c: char| matches!(c, '"' | '\'' | '“' | '”' | '‘' | '’' | '*' | '`');
    let line = title.lines().map(str::trim).find(|line| !line.is_empty())?;
    let unlabelled = match line.get(..6) {
        Some(label) if label.eq_ignore_ascii_case("title:") => &line[6..],
        _ => line,
    };
    let bare = unlabelled
        .trim_start_matches(|c: char| is_quote(c) || c.is_whitespace())
        .trim_end_matches(|c: char| is_quote(c) || c == '.' || c.is_whitespace());
    let words: Vec<&str> = bare.split_whitespace().take(max_words).collect();
    (!words.is_empty()).then(|| words.join(" "))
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

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;
    use crate::clients::tests::aws_answered_by;

    #[tokio::test]
    async fn asks_the_language_model_with_the_instruction_and_token_cap_of_the_settings() {
        let aws = aws_answered_by(|operation, request| {
            assert_eq!(operation, "converse-stream");
            let settings = &CONVERSATION_SETTINGS.language_model;
            assert_eq!(request["system"], json!([{"text": settings.instruction}]));
            assert_eq!(request["inferenceConfig"]["maxTokens"], settings.max_tokens);
            (
                400,
                json!({"message": "The fixture only reads the request."}),
            )
        });
        let model = LanguageModel::new(Client::new(&aws), "fixture-model".into());
        let user = AuthenticatedUser {
            issuer: "fixture-issuer".into(),
            subject: "fixture-user".into(),
        };
        let question = Turn {
            role: Role::User,
            content: "What is a P/E ratio?".into(),
        };

        assert!(model.start_stream(&user, vec![question]).await.is_err());
    }

    #[test]
    fn keeps_only_the_words_of_a_title() {
        for (title, expected) in [
            (
                "AAPL Close Thanksgiving Day 2026",
                "AAPL Close Thanksgiving Day 2026",
            ),
            (
                "\"Index Return Regular Hours.\"",
                "Index Return Regular Hours",
            ),
            (
                "Title: “NVDA:n päätöskurssi ja VWAP”",
                "NVDA:n päätöskurssi ja VWAP",
            ),
            (
                "**Top Gainers**\nThe three tickers that gained most",
                "Top Gainers",
            ),
            (
                "one two three four five six seven eight",
                "one two three four five six seven",
            ),
        ] {
            assert_eq!(tidied(title, 7).as_deref(), Some(expected), "{title}");
        }
        for nothing in ["", " \n ", "\"\"", "Title:"] {
            assert_eq!(tidied(nothing, 7), None, "{nothing:?}");
        }
    }
}
