mod preferences;
mod reply_stream;
mod runtime;
mod suggestions;
mod user_ids;

use std::{sync::Arc, time::Duration};

use aws_lc_rs::hmac;
use aws_sdk_bedrockagentcore::{
    Client,
    error::ProvideErrorMetadata,
    operation::invoke_agent_runtime::InvokeAgentRuntimeOutput,
    primitives::{Blob, ByteStream},
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use tokio::time::{Instant, sleep, timeout_at};
use tracing::{info, warn};
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    config::{CONVERSATION_SETTINGS, failure_codes},
    conversation::Turn,
};

pub(crate) use self::preferences::PreferencesError;
pub(crate) use self::reply_stream::TugReplyStream;
pub use self::runtime::TugRuntime;
pub(crate) use self::suggestions::QuestionSuggestions;
use self::user_ids::{actor_id, session_id};

const EVENT_STREAM: &str = "text/event-stream";
const JSON: &str = "application/json";
const SESSION_START_RETRY_DELAYS_MS: [u64; 6] = [100, 200, 400, 800, 1600, 3200];
const STOP_PATIENCE: Duration = Duration::from_secs(10);
const MAX_STOP_REPLY_BYTES: usize = 1024;

#[derive(Clone)]
pub struct EquityResearchAgent {
    client: Client,
    runtime: TugRuntime,
    session_key: Arc<hmac::Key>,
    /// Where AgentCore keeps the users' preferences, for Brook to forget them.
    preferences_memory_id: Option<String>,
}

impl EquityResearchAgent {
    pub fn new(
        client: Client,
        runtime: TugRuntime,
        session_key: hmac::Key,
        preferences_memory_id: Option<String>,
    ) -> Self {
        Self {
            client,
            runtime,
            session_key: Arc::new(session_key),
            preferences_memory_id,
        }
    }

    pub(crate) async fn start(
        &self,
        user: &AuthenticatedUser,
        prompt: &str,
        turns: &[Turn],
        model: Option<&str>,
        question_id: Option<Uuid>,
    ) -> Result<TugReplyStream, TugError> {
        let started = Instant::now();
        let deadline = started + CONVERSATION_SETTINGS.tug_patience();
        let actor_id = actor_id(&self.session_key, user);
        let prompt = TugPrompt {
            prompt,
            model,
            turns,
            actor_id: &actor_id,
            question_id,
        };
        let output = timeout_at(deadline, self.invoke_runtime(user, &prompt, EVENT_STREAM))
            .await
            .unwrap_or(Err(TugError::Timeout))
            .inspect_err(|error| log_failure(&user.subject, started, None, error))?;
        Ok(TugReplyStream::new(
            output,
            user.subject.clone(),
            started,
            deadline,
        ))
    }

    /// Wordings of the draft that Tug can answer from its data.
    pub(crate) async fn suggest(
        &self,
        user: &AuthenticatedUser,
        draft: &str,
    ) -> Result<QuestionSuggestions, TugError> {
        let started = Instant::now();
        let deadline = started + CONVERSATION_SETTINGS.question_helper_patience();
        let suggestions = timeout_at(deadline, async {
            let output = self.invoke_runtime(user, &TugDraft { draft }, JSON).await?;
            QuestionSuggestions::read(output.response).await
        })
        .await
        .unwrap_or(Err(TugError::Timeout))
        .inspect_err(|error| log_failure(&user.subject, started, None, error))?;
        info!(
            user = user.subject.as_str(),
            elapsed_ms = started.elapsed().as_millis(),
            "Tug suggested questions"
        );
        Ok(suggestions)
    }

    pub(crate) async fn stop(
        &self,
        user: &AuthenticatedUser,
        question_id: Uuid,
    ) -> Result<(), TugError> {
        let started = Instant::now();
        let result: TugStopResult = timeout_at(started + STOP_PATIENCE, async {
            let output = self
                .invoke_runtime(user, &TugStop { stop: question_id }, JSON)
                .await?;
            read_json_reply(output.response, MAX_STOP_REPLY_BYTES).await
        })
        .await
        .unwrap_or(Err(TugError::Timeout))
        .inspect_err(|error| log_failure(&user.subject, started, None, error))?;
        info!(
            user = user.subject.as_str(),
            elapsed_ms = started.elapsed().as_millis(),
            was_in_progress = result.stopped,
            "Tug was told to stop an answer"
        );
        Ok(())
    }

    async fn invoke_runtime(
        &self,
        user: &AuthenticatedUser,
        request: &impl Serialize,
        accept: &str,
    ) -> Result<InvokeAgentRuntimeOutput, TugError> {
        let payload = serde_json::to_vec(request).map_err(|_| TugError::Encode)?;
        let session_id = session_id(&self.session_key, user);
        let mut runtime_arn = self.runtime.arn().await?;
        let mut retry_delays = SESSION_START_RETRY_DELAYS_MS.into_iter();
        let mut fresh_arn_tried = false;
        loop {
            let error = match self
                .client
                .invoke_agent_runtime()
                .agent_runtime_arn(runtime_arn.as_ref())
                .runtime_session_id(&session_id)
                .content_type(JSON)
                .accept(accept)
                .payload(Blob::new(payload.clone()))
                .send()
                .await
            {
                Ok(output) => return Ok(output),
                Err(error) => error,
            };
            let code = error
                .as_service_error()
                .and_then(ProvideErrorMetadata::code)
                .unwrap_or("transport");
            match code {
                "RetryableConflictException" => {
                    if let Some(delay) = retry_delays.next() {
                        sleep(Duration::from_millis(delay)).await;
                        continue;
                    }
                }
                "ResourceNotFoundException" => {
                    self.runtime.forget();
                    if !fresh_arn_tried {
                        fresh_arn_tried = true;
                        let fresh_arn = self.runtime.arn().await?;
                        if fresh_arn != runtime_arn {
                            runtime_arn = fresh_arn;
                            continue;
                        }
                    }
                    return Err(TugError::Offline);
                }
                "ThrottlingException" => return Err(TugError::Throttled),
                _ => {}
            }
            return Err(TugError::InvocationFailed(code.to_owned()));
        }
    }
}

async fn read_json_reply<T: DeserializeOwned>(
    mut body: ByteStream,
    max_bytes: usize,
) -> Result<T, TugError> {
    let mut reply = Vec::new();
    while let Some(chunk) = body.next().await {
        let chunk = chunk.map_err(|_| TugError::Interrupted)?;
        if chunk.len() > max_bytes.saturating_sub(reply.len()) {
            return Err(TugError::ReplyTooLarge);
        }
        reply.extend_from_slice(&chunk);
    }
    serde_json::from_slice(&reply).map_err(|_| TugError::InvalidReply)
}

fn log_failure(user: &str, started: Instant, response_headers_ms: Option<u128>, error: &TugError) {
    warn!(
        user,
        elapsed_ms = started.elapsed().as_millis(),
        response_headers_ms,
        error_code = error.code(),
        "Tug invocation failed"
    );
}

pub(crate) enum TugError {
    Offline,
    Timeout,
    Encode,
    UnsupportedModel,
    ModelUnavailable,
    Throttled,
    Stopped,
    InvocationFailed(String),
    Interrupted,
    ReplyTooLarge,
    InvalidReply,
}

impl TugError {
    fn code(&self) -> &str {
        match self {
            Self::Offline => "offline",
            Self::Timeout => "timeout",
            Self::Encode => "encode_error",
            Self::UnsupportedModel => &failure_codes().unsupported_model,
            Self::ModelUnavailable => &failure_codes().model_unavailable,
            Self::Throttled => "throttled",
            Self::Stopped => &failure_codes().stopped,
            Self::InvocationFailed(code) => code,
            Self::Interrupted => "interrupted",
            Self::ReplyTooLarge => "reply_too_large",
            Self::InvalidReply => "invalid_reply",
        }
    }
}

#[derive(Serialize)]
struct TugDraft<'a> {
    draft: &'a str,
}

#[derive(Serialize)]
struct TugPrompt<'a> {
    prompt: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    model: Option<&'a str>,
    #[serde(skip_serializing_if = "<[Turn]>::is_empty")]
    turns: &'a [Turn],
    #[serde(rename = "actorId")]
    actor_id: &'a str,
    #[serde(rename = "questionId", skip_serializing_if = "Option::is_none")]
    question_id: Option<Uuid>,
}

#[derive(Serialize)]
struct TugStop {
    stop: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TugStopResult {
    stopped: bool,
}

#[cfg(test)]
mod tests {
    use std::{collections::VecDeque, sync::Mutex};

    use aws_sdk_bedrockagentcore::{
        config::{BehaviorVersion, Credentials, Region},
        primitives::SdkBody,
    };
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::json;

    use super::*;
    use crate::{auth::tests::user, reply_stream::ReplyStreamEvent};

    const OLD_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-old";
    const NEW_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-new";

    #[derive(Clone, Debug)]
    struct ParameterStoreFixture(Arc<Mutex<VecDeque<&'static str>>>);

    impl HttpConnector for ParameterStoreFixture {
        fn call(&self, _request: HttpRequest) -> HttpConnectorFuture {
            let arn = self
                .0
                .lock()
                .unwrap()
                .pop_front()
                .expect("one ARN per read");
            let body = json!({"Parameter": {"Name": "/tug", "Type": "String", "Value": arn}});
            let mut response =
                HttpResponse::new(200.try_into().unwrap(), SdkBody::from(body.to_string()));
            response
                .headers_mut()
                .insert("content-type", "application/x-amz-json-1.1");
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    #[derive(Clone, Debug, Default)]
    struct OnlyNewTugFixture(Arc<Mutex<Vec<String>>>);

    impl HttpConnector for OnlyNewTugFixture {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let uri = request.uri().to_owned();
            self.0.lock().unwrap().push(uri.clone());
            let mut response = if uri.contains("tug-new") {
                HttpResponse::new(
                    200.try_into().unwrap(),
                    SdkBody::from(concat!(
                        "event: delta\ndata: {\"text\": \"From the new Tug\"}\n\n",
                        "event: done\ndata: {}\n\n",
                    )),
                )
            } else {
                let mut missing = HttpResponse::new(
                    404.try_into().unwrap(),
                    SdkBody::from(r#"{"message":"No such runtime"}"#),
                );
                missing
                    .headers_mut()
                    .insert("x-amzn-errortype", "ResourceNotFoundException");
                missing
            };
            response.headers_mut().insert("content-type", EVENT_STREAM);
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    #[tokio::test]
    async fn asks_the_new_tug_when_a_redeploy_replaced_the_old_one() {
        let parameter_reads =
            ParameterStoreFixture(Arc::new(Mutex::new(VecDeque::from([OLD_ARN, NEW_ARN]))));
        let ssm_connector = parameter_reads.clone();
        let runtime = TugRuntime::from_parameter(
            aws_sdk_ssm::Client::from_conf(
                aws_sdk_ssm::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .credentials_provider(Credentials::new("key", "secret", None, None, "test"))
                    .http_client(http_client_fn(move |_, _| {
                        SharedHttpConnector::new(ssm_connector.clone())
                    }))
                    .build(),
            ),
            "/tug".to_owned(),
        );
        let invocations = OnlyNewTugFixture::default();
        let agentcore_connector = invocations.clone();
        let agent = EquityResearchAgent::new(
            Client::from_conf(
                aws_sdk_bedrockagentcore::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .credentials_provider(Credentials::new("key", "secret", None, None, "test"))
                    .http_client(http_client_fn(move |_, _| {
                        SharedHttpConnector::new(agentcore_connector.clone())
                    }))
                    .build(),
            ),
            runtime,
            hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]),
            None,
        );
        let user = user("user-1");

        let Ok(mut stream) = agent.start(&user, "Test question", &[], None, None).await else {
            panic!("the new Tug should answer");
        };
        let Ok(ReplyStreamEvent::Delta(delta)) = stream.next_event().await else {
            panic!("the new Tug should answer");
        };

        assert_eq!(delta.text, "From the new Tug");
        let invocations = invocations.0.lock().unwrap();
        assert_eq!(invocations.len(), 2);
        assert!(invocations[0].contains("tug-old") && invocations[1].contains("tug-new"));
        assert!(parameter_reads.0.lock().unwrap().is_empty());
    }
}
