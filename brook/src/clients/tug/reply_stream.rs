use aws_sdk_bedrockagentcore::{
    operation::invoke_agent_runtime::InvokeAgentRuntimeOutput, primitives::ByteStream,
};
use tokio::time::{Instant, timeout_at};
use tracing::{info, warn};

use crate::{
    config::failure_codes,
    reply_stream::{Failure, ReplyStreamEvent},
};

use super::{TugError, log_failure};

const MAX_REPLY_BYTES: usize = 64 * 1024;

pub(crate) struct TugReplyStream {
    body: ByteStream,
    unread: Vec<u8>,
    user: String,
    started: Instant,
    response_headers_ms: u128,
    deadline: Instant,
}

impl TugReplyStream {
    pub(super) fn new(
        output: InvokeAgentRuntimeOutput,
        user: String,
        started: Instant,
        deadline: Instant,
    ) -> Self {
        Self {
            body: output.response,
            unread: Vec::new(),
            user,
            started,
            response_headers_ms: started.elapsed().as_millis(),
            deadline,
        }
    }

    pub(crate) async fn next_event(&mut self) -> Result<ReplyStreamEvent, TugError> {
        let result = timeout_at(self.deadline, self.read_event())
            .await
            .unwrap_or(Err(TugError::Timeout));
        match &result {
            Ok(ReplyStreamEvent::Done(_)) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                response_headers_ms = self.response_headers_ms,
                "Tug invocation completed"
            ),
            Ok(_) => {}
            Err(TugError::Stopped) => info!(
                user = self.user.as_str(),
                elapsed_ms = self.started.elapsed().as_millis(),
                "Tug stopped the answer"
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

    async fn read_event(&mut self) -> Result<ReplyStreamEvent, TugError> {
        loop {
            if let Some(event) = take_event(&mut self.unread) {
                return parse_event(&event);
            }
            let Some(chunk) = self.body.next().await else {
                return Err(TugError::Interrupted);
            };
            let chunk = chunk.map_err(|_| TugError::Interrupted)?;
            if chunk.len() > MAX_REPLY_BYTES.saturating_sub(self.unread.len()) {
                return Err(TugError::ReplyTooLarge);
            }
            self.unread.extend_from_slice(&chunk);
        }
    }
}

/// Tug ends each event with an empty line.
fn take_event(unread: &mut Vec<u8>) -> Option<Vec<u8>> {
    let end = unread.windows(2).position(|bytes| bytes == b"\n\n")?;
    let event = unread[..end].to_vec();
    unread.drain(..end + 2);
    Some(event)
}

/// Tug sends each event as an `event:` line with its name and a `data:` line with its data.
fn parse_event(event: &[u8]) -> Result<ReplyStreamEvent, TugError> {
    let event = std::str::from_utf8(event).map_err(|_| TugError::InvalidReply)?;
    let (mut name, mut data) = (None, None);
    for line in event.lines() {
        if let Some(value) = line.strip_prefix("event: ") {
            name = Some(value);
        } else if let Some(value) = line.strip_prefix("data: ") {
            data = Some(value);
        }
    }
    let (Some(name), Some(data)) = (name, data) else {
        return Err(TugError::InvalidReply);
    };
    let data = serde_json::from_str(data).map_err(|_| TugError::InvalidReply)?;
    match ReplyStreamEvent::read(name, data).map_err(|_| TugError::InvalidReply)? {
        ReplyStreamEvent::Error(failure) => Err(reported(failure)),
        event => Ok(event),
    }
}

fn reported(failure: Failure) -> TugError {
    let codes = failure_codes();
    let code = failure.code.as_ref();
    if code == codes.unsupported_model {
        TugError::UnsupportedModel
    } else if code == codes.model_unavailable {
        TugError::ModelUnavailable
    } else if code == codes.stopped {
        TugError::Stopped
    } else {
        warn!(
            code,
            message = failure.message.as_ref(),
            "Tug reported an error"
        );
        TugError::InvocationFailed(code.to_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn takes_only_complete_events() {
        let mut unread =
            b"event: delta\ndata: {\"text\": \"one\"}\n\nevent: delta\ndata: {\"te".to_vec();
        assert_eq!(
            take_event(&mut unread).as_deref(),
            Some(&b"event: delta\ndata: {\"text\": \"one\"}"[..])
        );
        assert_eq!(take_event(&mut unread), None);
        unread.extend_from_slice(b"xt\": \"two\"}\n\n");
        assert_eq!(
            take_event(&mut unread).as_deref(),
            Some(&b"event: delta\ndata: {\"text\": \"two\"}"[..])
        );
        assert!(unread.is_empty());
    }

    #[test]
    fn turns_the_errors_that_tug_reports_into_tug_errors() {
        let reported = |code: &str| {
            let event =
                format!("event: error\ndata: {{\"code\": \"{code}\", \"message\": \"detail\"}}");
            parse_event(event.as_bytes())
        };
        assert!(matches!(
            reported("unsupported_model"),
            Err(TugError::UnsupportedModel)
        ));
        assert!(matches!(
            reported("model_unavailable"),
            Err(TugError::ModelUnavailable)
        ));
        assert!(matches!(
            reported("catalog_mismatch"),
            Err(TugError::InvocationFailed(code)) if code == "catalog_mismatch"
        ));
    }

    #[test]
    fn refuses_an_event_without_a_name() {
        assert!(matches!(
            parse_event(b"data: {\"progress\": \"Running query 1\"}"),
            Err(TugError::InvalidReply)
        ));
    }
}
