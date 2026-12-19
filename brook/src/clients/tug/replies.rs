use aws_sdk_bedrockagentcore::{
    operation::invoke_agent_runtime::InvokeAgentRuntimeOutput, primitives::ByteStream,
};
use serde::{Deserialize, Serialize};
use tokio::time::{Instant, timeout_at};
use tracing::{info, warn};

use super::{EVENT_STREAM, TugError, log_failure};

const MAX_REPLY_BYTES: usize = 64 * 1024;

pub(crate) struct TugReplies {
    body: ByteStream,
    streamed: bool,
    unread: Vec<u8>,
    user: String,
    started: Instant,
    response_headers_ms: u128,
    deadline: Instant,
}

pub(crate) enum TugEvent {
    Progress(String),
    Answer(MarketDataReply),
}

impl TugReplies {
    pub(super) fn new(
        output: InvokeAgentRuntimeOutput,
        user: String,
        started: Instant,
        deadline: Instant,
    ) -> Self {
        Self {
            streamed: output.content_type().starts_with(EVENT_STREAM),
            body: output.response,
            unread: Vec::new(),
            user,
            started,
            response_headers_ms: started.elapsed().as_millis(),
            deadline,
        }
    }

    /// Stop at the first answer or error: it is always the last event.
    pub(crate) async fn next_event(&mut self) -> Result<TugEvent, TugError> {
        let result = timeout_at(self.deadline, self.read_event())
            .await
            .unwrap_or(Err(TugError::Timeout));
        match &result {
            Ok(TugEvent::Progress(_)) => {}
            Ok(TugEvent::Answer(reply)) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                response_headers_ms = self.response_headers_ms,
                query_ids = ?reply.query_ids,
                "Tug invocation completed"
            ),
            Err(error) => log_failure(
                &self.user,
                self.started,
                Some(self.response_headers_ms),
                error,
            ),
        }
        result
    }

    async fn read_event(&mut self) -> Result<TugEvent, TugError> {
        loop {
            if self.streamed
                && let Some(message) = take_message(&mut self.unread)
            {
                return parse_message(&message);
            }
            let Some(chunk) = self.body.next().await else {
                return if self.streamed {
                    Err(TugError::Interrupted)
                } else {
                    parse_message(&self.unread)
                };
            };
            let chunk = chunk.map_err(|_| TugError::Interrupted)?;
            if chunk.len() > MAX_REPLY_BYTES.saturating_sub(self.unread.len()) {
                return Err(TugError::ReplyTooLarge);
            }
            self.unread.extend_from_slice(&chunk);
        }
    }
}

/// Tug sends each message as one `data:` line followed by an empty line.
fn take_message(unread: &mut Vec<u8>) -> Option<Vec<u8>> {
    let end = unread.windows(2).position(|bytes| bytes == b"\n\n")?;
    let event: Vec<u8> = unread.drain(..end + 2).collect();
    let message = event[..end]
        .strip_prefix(b"data: ")
        .unwrap_or(&event[..end]);
    Some(message.to_vec())
}

fn parse_message(message: &[u8]) -> Result<TugEvent, TugError> {
    match serde_json::from_slice(message).map_err(|_| TugError::InvalidReply)? {
        TugMessage::Progress { progress } => Ok(TugEvent::Progress(progress)),
        TugMessage::Answer(reply) => Ok(TugEvent::Answer(reply)),
        TugMessage::Failure {
            code: TugFailureCode::UnsupportedModel,
        } => Err(TugError::UnsupportedModel),
        TugMessage::Failure {
            code: TugFailureCode::ModelUnavailable,
        } => Err(TugError::ModelUnavailable),
        TugMessage::Error { error } => {
            warn!(error, "Tug reported an error");
            Err(TugError::InvocationFailed("tug_error".to_owned()))
        }
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum TugFailureCode {
    UnsupportedModel,
    ModelUnavailable,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum TugMessage {
    Progress { progress: String },
    Answer(MarketDataReply),
    Failure { code: TugFailureCode },
    Error { error: String },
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
    fn takes_only_complete_messages() {
        let mut unread = b"data: {\"progress\":\"one\"}\n\ndata: {\"prog".to_vec();
        assert_eq!(
            take_message(&mut unread).as_deref(),
            Some(&br#"{"progress":"one"}"#[..])
        );
        assert_eq!(take_message(&mut unread), None);
        unread.extend_from_slice(b"ress\":\"two\"}\n\n");
        assert_eq!(
            take_message(&mut unread).as_deref(),
            Some(&br#"{"progress":"two"}"#[..])
        );
        assert!(unread.is_empty());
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
