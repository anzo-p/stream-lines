mod replies;
mod runtime;
mod session;

use std::{sync::Arc, time::Duration};

use aws_lc_rs::hmac;
use aws_sdk_bedrockagentcore::{
    Client, error::ProvideErrorMetadata, operation::invoke_agent_runtime::InvokeAgentRuntimeOutput,
    primitives::Blob,
};
use serde::Serialize;
use tokio::{
    sync::Semaphore,
    time::{Instant, sleep, timeout_at},
};
use tracing::warn;

use crate::{auth::AuthenticatedUser, conversation::CONVERSATION};

pub(crate) use self::replies::{TugEvent, TugReplies};
pub use self::runtime::TugRuntime;
use self::session::session_id;

const EVENT_STREAM: &str = "text/event-stream";
const MAX_IN_FLIGHT: usize = 32;
const SESSION_START_RETRY_DELAYS_MS: [u64; 6] = [100, 200, 400, 800, 1600, 3200];

#[derive(Clone)]
pub struct MarketDataChat {
    client: Client,
    runtime: TugRuntime,
    session_key: Arc<hmac::Key>,
    slots: Arc<Semaphore>,
}

impl MarketDataChat {
    pub fn new(client: Client, runtime: TugRuntime, session_key: hmac::Key) -> Self {
        Self {
            client,
            runtime,
            session_key: Arc::new(session_key),
            slots: Arc::new(Semaphore::new(MAX_IN_FLIGHT)),
        }
    }

    pub(crate) async fn start(
        &self,
        user: &AuthenticatedUser,
        prompt: &str,
        model: Option<&str>,
        stream: bool,
    ) -> Result<TugReplies, TugError> {
        let permit = self
            .slots
            .clone()
            .try_acquire_owned()
            .map_err(|_| TugError::Busy)?;
        let started = Instant::now();
        let deadline = started + CONVERSATION.tug_patience();
        let prompt = TugPrompt {
            prompt,
            model,
            stream,
        };
        let output = timeout_at(deadline, self.invoke_runtime(user, prompt))
            .await
            .unwrap_or(Err(TugError::Timeout))
            .inspect_err(|error| log_failure(started, None, error))?;
        Ok(TugReplies::new(output, started, deadline, permit))
    }

    async fn invoke_runtime(
        &self,
        user: &AuthenticatedUser,
        prompt: TugPrompt<'_>,
    ) -> Result<InvokeAgentRuntimeOutput, TugError> {
        let payload = serde_json::to_vec(&prompt).map_err(|_| TugError::Encode)?;
        let runtime_arn = self.runtime.arn().await?;
        let request = self
            .client
            .invoke_agent_runtime()
            .agent_runtime_arn(runtime_arn.as_ref())
            .runtime_session_id(session_id(&self.session_key, user))
            .content_type("application/json")
            .accept(if prompt.stream {
                EVENT_STREAM
            } else {
                "application/json"
            })
            .payload(Blob::new(payload));
        let mut retry_delays = SESSION_START_RETRY_DELAYS_MS.into_iter();
        loop {
            match request.clone().send().await {
                Ok(output) => return Ok(output),
                Err(error) => {
                    let code = error
                        .as_service_error()
                        .and_then(ProvideErrorMetadata::code)
                        .unwrap_or("transport");
                    if code == "RetryableConflictException"
                        && let Some(delay) = retry_delays.next()
                    {
                        sleep(Duration::from_millis(delay)).await;
                        continue;
                    }
                    return Err(match code {
                        "ThrottlingException" => TugError::Throttled,
                        "ResourceNotFoundException" => {
                            self.runtime.forget();
                            TugError::Offline
                        }
                        _ => TugError::InvocationFailed(code.to_owned()),
                    });
                }
            }
        }
    }
}

fn log_failure(started: Instant, response_headers_ms: Option<u128>, error: &TugError) {
    warn!(
        elapsed_ms = started.elapsed().as_millis(),
        response_headers_ms,
        error_code = error.code(),
        "Tug invocation failed"
    );
}

pub(crate) enum TugError {
    Busy,
    Offline,
    Timeout,
    Encode,
    UnsupportedModel,
    ModelUnavailable,
    Throttled,
    InvocationFailed(String),
    Interrupted,
    ReplyTooLarge,
    InvalidReply,
}

impl TugError {
    fn code(&self) -> &str {
        match self {
            Self::Busy => "busy",
            Self::Offline => "offline",
            Self::Timeout => "timeout",
            Self::Encode => "encode_error",
            Self::UnsupportedModel => "unsupported_model",
            Self::ModelUnavailable => "model_unavailable",
            Self::Throttled => "ThrottlingException",
            Self::InvocationFailed(code) => code,
            Self::Interrupted => "interrupted",
            Self::ReplyTooLarge => "reply_too_large",
            Self::InvalidReply => "invalid_reply",
        }
    }
}

#[derive(Serialize)]
struct TugPrompt<'a> {
    prompt: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    model: Option<&'a str>,
    stream: bool,
}
