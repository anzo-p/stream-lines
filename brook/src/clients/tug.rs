use std::{sync::Arc, time::Duration};

use aws_sdk_bedrockagentcore::{Client, error::ProvideErrorMetadata, primitives::Blob};
use serde::{Deserialize, Serialize};
use tokio::{
    sync::Semaphore,
    time::{Instant, timeout},
};
use tracing::{info, warn};

const MAX_REPLY_BYTES: usize = 64 * 1024;
const MAX_IN_FLIGHT: usize = 32;
const TUG_TIMEOUT: Duration = Duration::from_secs(180);

#[derive(Clone)]
pub struct InsightsChat {
    client: Client,
    runtime_arn: Arc<str>,
    slots: Arc<Semaphore>,
}

impl InsightsChat {
    pub fn new(client: Client, runtime_arn: String) -> Self {
        Self {
            client,
            runtime_arn: runtime_arn.into(),
            slots: Arc::new(Semaphore::new(MAX_IN_FLIGHT)),
        }
    }

    pub(crate) async fn invoke(&self, prompt: &str) -> Result<MarketDataReply, TugError> {
        let _permit = self.slots.try_acquire().map_err(|_| TugError::Busy)?;
        let started = Instant::now();
        let mut response_headers_ms = None;
        let result = timeout(
            TUG_TIMEOUT,
            self.invoke_runtime(prompt, started, &mut response_headers_ms),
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
        prompt: &str,
        started: Instant,
        response_headers_ms: &mut Option<u128>,
    ) -> Result<MarketDataReply, TugError> {
        let payload = serde_json::to_vec(&TugPrompt { prompt }).map_err(|_| TugError::Encode)?;
        let mut output = self
            .client
            .invoke_agent_runtime()
            .agent_runtime_arn(self.runtime_arn.as_ref())
            .content_type("application/json")
            .accept("application/json")
            .payload(Blob::new(payload))
            .send()
            .await
            .map_err(|error| {
                let code = error
                    .as_service_error()
                    .and_then(ProvideErrorMetadata::code)
                    .unwrap_or("transport");
                if code == "ThrottlingException" {
                    TugError::Throttled
                } else {
                    TugError::InvocationFailed(code.to_owned())
                }
            })?;

        *response_headers_ms = Some(started.elapsed().as_millis());
        let mut body = Vec::new();
        while let Some(chunk) = output.response.next().await {
            let chunk = chunk.map_err(|_| TugError::Interrupted)?;
            if chunk.len() > MAX_REPLY_BYTES - body.len() {
                return Err(TugError::ReplyTooLarge);
            }
            body.extend_from_slice(&chunk);
        }

        serde_json::from_slice(&body).map_err(|_| TugError::InvalidReply)
    }
}

pub(crate) enum TugError {
    Busy,
    Timeout,
    Encode,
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
