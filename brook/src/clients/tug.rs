use std::{
    sync::{Arc, Mutex, PoisonError},
    time::Duration,
};

use aws_lc_rs::hmac;
use aws_sdk_bedrockagentcore::{
    Client,
    error::ProvideErrorMetadata,
    operation::invoke_agent_runtime::InvokeAgentRuntimeOutput,
    primitives::{Blob, ByteStream},
};
use serde::{Deserialize, Serialize};
use tokio::{
    sync::{OwnedSemaphorePermit, Semaphore},
    time::{Instant, sleep, timeout_at},
};
use tracing::{info, warn};

use crate::auth::AuthenticatedUser;

const EVENT_STREAM: &str = "text/event-stream";
const MAX_REPLY_BYTES: usize = 64 * 1024;
const MAX_IN_FLIGHT: usize = 32;
const TUG_TIMEOUT: Duration = Duration::from_secs(610); // > REQUEST_TIMEOUT in Tug
const SESSION_START_RETRY_DELAYS_MS: [u64; 6] = [100, 200, 400, 800, 1600, 3200];
const RUNTIME_ARN_MAX_AGE: Duration = Duration::from_secs(60);

/// Where Brook finds Tug.
#[derive(Clone)]
pub enum TugRuntime {
    Fixed(Arc<str>),
    /// A Parameter Store parameter holding the ARN, for a Tug that gets a new one on every deploy.
    Parameter(Arc<RuntimeParameter>),
}

pub struct RuntimeParameter {
    client: aws_sdk_ssm::Client,
    name: String,
    last_read: Mutex<Option<(Arc<str>, Instant)>>,
}

impl TugRuntime {
    pub fn from_parameter(client: aws_sdk_ssm::Client, name: String) -> Self {
        Self::Parameter(Arc::new(RuntimeParameter {
            client,
            name,
            last_read: Mutex::new(None),
        }))
    }

    async fn arn(&self) -> Result<Arc<str>, TugError> {
        let parameter = match self {
            Self::Fixed(arn) => return Ok(arn.clone()),
            Self::Parameter(parameter) => parameter,
        };
        let last_read = parameter
            .last_read
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        if let Some((arn, read_at)) = last_read
            && read_at.elapsed() < RUNTIME_ARN_MAX_AGE
        {
            return Ok(arn);
        }
        let output = parameter
            .client
            .get_parameter()
            .name(&parameter.name)
            .send()
            .await
            .map_err(|error| {
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_parameter_not_found())
                {
                    TugError::Offline
                } else {
                    TugError::InvocationFailed("runtime_parameter".to_owned())
                }
            })?;
        let arn: Arc<str> = output
            .parameter()
            .and_then(|parameter| parameter.value())
            .filter(|arn| !arn.trim().is_empty())
            .ok_or(TugError::Offline)?
            .into();
        *parameter
            .last_read
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some((arn.clone(), Instant::now()));
        Ok(arn)
    }

    /// A Tug deployed again has a new ARN.
    fn forget(&self) {
        if let Self::Parameter(parameter) = self {
            *parameter
                .last_read
                .lock()
                .unwrap_or_else(PoisonError::into_inner) = None;
        }
    }
}

#[derive(Clone)]
pub struct InsightsChat {
    client: Client,
    runtime: TugRuntime,
    session_key: Arc<hmac::Key>,
    slots: Arc<Semaphore>,
}

impl InsightsChat {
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
        let deadline = started + TUG_TIMEOUT;
        let prompt = TugPrompt {
            prompt,
            model,
            stream,
        };
        let output = timeout_at(deadline, self.invoke_runtime(user, prompt))
            .await
            .unwrap_or(Err(TugError::Timeout))
            .inspect_err(|error| log_failure(started, None, error))?;
        Ok(TugReplies {
            streamed: output.content_type().starts_with(EVENT_STREAM),
            body: output.response,
            unread: Vec::new(),
            started,
            response_headers_ms: started.elapsed().as_millis(),
            deadline,
            _permit: permit,
        })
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

pub(crate) struct TugReplies {
    body: ByteStream,
    streamed: bool,
    unread: Vec<u8>,
    started: Instant,
    response_headers_ms: u128,
    deadline: Instant,
    _permit: OwnedSemaphorePermit,
}

pub(crate) enum TugEvent {
    Progress(String),
    Answer(MarketDataReply),
}

impl TugReplies {
    /// Stop at the first answer or error: it is always the last event.
    pub(crate) async fn next_event(&mut self) -> Result<TugEvent, TugError> {
        let result = timeout_at(self.deadline, self.read_event())
            .await
            .unwrap_or(Err(TugError::Timeout));
        match &result {
            Ok(TugEvent::Progress(_)) => {}
            Ok(TugEvent::Answer(reply)) => info!(
                elapsed_ms = self.started.elapsed().as_millis(),
                response_headers_ms = self.response_headers_ms,
                query_ids = ?reply.query_ids,
                "Tug invocation completed"
            ),
            Err(error) => log_failure(self.started, Some(self.response_headers_ms), error),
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

fn log_failure(started: Instant, response_headers_ms: Option<u128>, error: &TugError) {
    warn!(
        elapsed_ms = started.elapsed().as_millis(),
        response_headers_ms,
        error_code = error.code(),
        "Tug invocation failed"
    );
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
    use aws_sdk_bedrockagentcore::primitives::SdkBody;
    use aws_sdk_ssm::config::{BehaviorVersion, Credentials, Region};
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::json;

    const RUNTIME_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-1";

    #[derive(Clone, Debug, Default)]
    struct ParameterStoreFixture {
        reads: Arc<Mutex<usize>>,
        parameter_exists: bool,
    }

    impl HttpConnector for ParameterStoreFixture {
        fn call(&self, _request: HttpRequest) -> HttpConnectorFuture {
            *self.reads.lock().unwrap() += 1;
            let (status, body) = if self.parameter_exists {
                (
                    200,
                    json!({"Parameter": {"Name": "/tug", "Type": "String", "Value": RUNTIME_ARN}}),
                )
            } else {
                (
                    400,
                    json!({"__type": "ParameterNotFound", "message": "missing"}),
                )
            };
            let mut response =
                HttpResponse::new(status.try_into().unwrap(), SdkBody::from(body.to_string()));
            response
                .headers_mut()
                .insert("content-type", "application/x-amz-json-1.1");
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    fn runtime_in(fixture: &ParameterStoreFixture) -> TugRuntime {
        let connector = fixture.clone();
        let client = aws_sdk_ssm::Client::from_conf(
            aws_sdk_ssm::Config::builder()
                .behavior_version(BehaviorVersion::latest())
                .region(Region::new("eu-north-1"))
                .credentials_provider(Credentials::new("key", "secret", None, None, "test"))
                .http_client(http_client_fn(move |_, _| {
                    SharedHttpConnector::new(connector.clone())
                }))
                .build(),
        );
        TugRuntime::from_parameter(client, "/tug".to_owned())
    }

    #[tokio::test]
    async fn reads_the_runtime_arn_again_only_when_it_is_old_or_forgotten() {
        let fixture = ParameterStoreFixture {
            parameter_exists: true,
            ..Default::default()
        };
        let runtime = runtime_in(&fixture);
        for _ in 0..2 {
            assert_eq!(runtime.arn().await.ok().as_deref(), Some(RUNTIME_ARN));
        }
        assert_eq!(*fixture.reads.lock().unwrap(), 1);
        runtime.forget();
        assert_eq!(runtime.arn().await.ok().as_deref(), Some(RUNTIME_ARN));
        assert_eq!(*fixture.reads.lock().unwrap(), 2);
    }

    #[tokio::test]
    async fn tug_is_offline_while_its_parameter_is_missing() {
        let runtime = runtime_in(&ParameterStoreFixture::default());
        assert!(matches!(runtime.arn().await, Err(TugError::Offline)));
    }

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
