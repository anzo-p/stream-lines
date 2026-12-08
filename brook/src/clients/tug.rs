use std::{sync::Arc, time::Duration};

use aws_lc_rs::hmac;
use aws_sdk_bedrockagentcore::{Client, error::ProvideErrorMetadata, primitives::Blob};
use serde::{Deserialize, Serialize};
use tokio::{
    sync::Semaphore,
    time::{Instant, sleep, timeout},
};
use tracing::{info, warn};

use crate::auth::AuthenticatedUser;

const MAX_REPLY_BYTES: usize = 64 * 1024;
const MAX_IN_FLIGHT: usize = 32;
const TUG_TIMEOUT: Duration = Duration::from_secs(250); // > REQUEST_TIMEOUT in Tug
const SESSION_START_RETRY_DELAYS_MS: [u64; 6] = [100, 200, 400, 800, 1600, 3200];

#[derive(Clone)]
pub struct InsightsChat {
    client: Client,
    runtime_arn: Arc<str>,
    session_key: Arc<hmac::Key>,
    slots: Arc<Semaphore>,
}

impl InsightsChat {
    pub fn new(client: Client, runtime_arn: String, session_key: hmac::Key) -> Self {
        Self {
            client,
            runtime_arn: runtime_arn.into(),
            session_key: Arc::new(session_key),
            slots: Arc::new(Semaphore::new(MAX_IN_FLIGHT)),
        }
    }

    pub(crate) async fn invoke(
        &self,
        user: &AuthenticatedUser,
        prompt: &str,
        model: Option<&str>,
    ) -> Result<MarketDataReply, TugError> {
        let _permit = self.slots.try_acquire().map_err(|_| TugError::Busy)?;
        let started = Instant::now();
        let mut response_headers_ms = None;
        let result = timeout(
            TUG_TIMEOUT,
            self.invoke_runtime(
                user,
                TugPrompt { prompt, model },
                started,
                &mut response_headers_ms,
            ),
        )
        .await
        .unwrap_or(Err(TugError::Timeout));
        let elapsed_ms = started.elapsed().as_millis();
        match &result {
            Ok(reply) => info!(
                elapsed_ms,
                response_headers_ms,
                query_ids = ?reply.query_ids,
                "Tug invocation completed"
            ),
            Err(error) => warn!(
                elapsed_ms,
                response_headers_ms,
                error_code = error.code(),
                "Tug invocation failed"
            ),
        }
        result
    }

    async fn invoke_runtime(
        &self,
        user: &AuthenticatedUser,
        prompt: TugPrompt<'_>,
        started: Instant,
        response_headers_ms: &mut Option<u128>,
    ) -> Result<MarketDataReply, TugError> {
        let payload = serde_json::to_vec(&prompt).map_err(|_| TugError::Encode)?;
        let request = self
            .client
            .invoke_agent_runtime()
            .agent_runtime_arn(self.runtime_arn.as_ref())
            .runtime_session_id(session_id(&self.session_key, user))
            .content_type("application/json")
            .accept("application/json")
            .payload(Blob::new(payload));
        let mut retry_delays = SESSION_START_RETRY_DELAYS_MS.into_iter();
        let mut output = loop {
            match request.clone().send().await {
                Ok(output) => break output,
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
                        _ => TugError::InvocationFailed(code.to_owned()),
                    });
                }
            }
        };

        *response_headers_ms = Some(started.elapsed().as_millis());
        let mut body = Vec::new();
        while let Some(chunk) = output.response.next().await {
            let chunk = chunk.map_err(|_| TugError::Interrupted)?;
            if chunk.len() > MAX_REPLY_BYTES - body.len() {
                return Err(TugError::ReplyTooLarge);
            }
            body.extend_from_slice(&chunk);
        }

        match serde_json::from_slice(&body).map_err(|_| TugError::InvalidReply)? {
            TugRuntimeReply::Answer(reply) => Ok(reply),
            TugRuntimeReply::Failure {
                code: TugFailureCode::UnsupportedModel,
            } => Err(TugError::UnsupportedModel),
            TugRuntimeReply::Failure {
                code: TugFailureCode::ModelUnavailable,
            } => Err(TugError::ModelUnavailable),
        }
    }
}

fn session_id(key: &hmac::Key, user: &AuthenticatedUser) -> String {
    let mut tag = hmac::Context::with_key(key);
    tag.update(b"brook-tug-session-v1");
    // Length-prefix the issuer so each issuer and subject pair has a unique encoding.
    tag.update(&(user.issuer.len() as u64).to_be_bytes());
    tag.update(user.issuer.as_bytes());
    tag.update(user.subject.as_bytes());
    hex::encode(tag.sign())
}

pub(crate) enum TugError {
    Busy,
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
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum TugFailureCode {
    UnsupportedModel,
    ModelUnavailable,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum TugRuntimeReply {
    Answer(MarketDataReply),
    Failure { code: TugFailureCode },
}

#[derive(Deserialize, Serialize)]
pub(crate) struct MarketDataReply {
    pub(crate) answer: String,
    pub(crate) query_ids: Vec<String>,
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn session_ids_scope_subjects_to_their_issuer_and_session_key() {
        let key = hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]);
        let same_key = hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]);
        let different_key = hmac::Key::new(hmac::HMAC_SHA256, &[2; 32]);
        let mut user = AuthenticatedUser {
            issuer: "https://first.test".into(),
            subject: "user-1".into(),
        };
        let session = session_id(&key, &user);
        assert_eq!(session, session_id(&same_key, &user));
        assert_ne!(session, session_id(&different_key, &user));
        user.issuer = "https://second.test".into();
        assert_ne!(session, session_id(&key, &user));
    }

    #[test]
    fn forwards_the_public_reply_fields() {
        let reply: MarketDataReply = serde_json::from_value(json!({
            "answer": "test answer",
            "query_ids": ["test-query"],
            "upstream_only": true,
        }))
        .unwrap();
        assert_eq!(
            serde_json::to_value(reply).unwrap(),
            json!({"answer": "test answer", "query_ids": ["test-query"]}),
        );
    }
}
