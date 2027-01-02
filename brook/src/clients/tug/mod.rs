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
    domain::conversation::{Guidance, Turn},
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
        guidance: Option<Guidance>,
        question_id: Option<Uuid>,
    ) -> Result<TugReplyStream, TugError> {
        let invocation = Invocation::starting_now(user, CONVERSATION_SETTINGS.tug_patience());
        let actor_id = actor_id(&self.session_key, user);
        let prompt = TugPrompt {
            prompt,
            model,
            guidance,
            turns,
            actor_id: &actor_id,
            question_id,
        };
        let output = invocation
            .by_deadline(self.invoke_runtime(user, &prompt, EVENT_STREAM))
            .await?;
        Ok(TugReplyStream::new(output, invocation))
    }

    pub(crate) async fn suggest(
        &self,
        user: &AuthenticatedUser,
        draft: &str,
    ) -> Result<QuestionSuggestions, TugError> {
        let invocation =
            Invocation::starting_now(user, CONVERSATION_SETTINGS.question_helper_patience());
        let suggestions = invocation
            .by_deadline(async {
                let output = self.invoke_runtime(user, &TugDraft { draft }, JSON).await?;
                QuestionSuggestions::read(output.response).await
            })
            .await?;
        info!(
            user = user.subject.as_str(),
            elapsed_ms = invocation.elapsed_ms(),
            "Tug suggested questions"
        );
        Ok(suggestions)
    }

    pub(crate) async fn stop(
        &self,
        user: &AuthenticatedUser,
        question_id: Uuid,
    ) -> Result<(), TugError> {
        let invocation = Invocation::starting_now(user, STOP_PATIENCE);
        let result: TugStopResult = invocation
            .by_deadline(async {
                let output = self
                    .invoke_runtime(user, &TugStop { stop: question_id }, JSON)
                    .await?;
                read_json_reply(output.response, MAX_STOP_REPLY_BYTES).await
            })
            .await?;
        info!(
            user = user.subject.as_str(),
            elapsed_ms = invocation.elapsed_ms(),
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
                    self.runtime.forget_arn();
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

struct Invocation {
    user: String,
    started: Instant,
    deadline: Instant,
}

impl Invocation {
    fn starting_now(user: &AuthenticatedUser, patience: Duration) -> Self {
        let started = Instant::now();
        Self {
            user: user.subject.clone(),
            started,
            deadline: started + patience,
        }
    }

    async fn by_deadline<T>(
        &self,
        reply: impl Future<Output = Result<T, TugError>>,
    ) -> Result<T, TugError> {
        timeout_at(self.deadline, reply)
            .await
            .unwrap_or(Err(TugError::Timeout))
            .inspect_err(|error| self.log_failure(None, error))
    }

    fn elapsed_ms(&self) -> u128 {
        self.started.elapsed().as_millis()
    }

    fn log_failure(&self, response_headers_ms: Option<u128>, error: &TugError) {
        warn!(
            user = self.user.as_str(),
            elapsed_ms = self.elapsed_ms(),
            response_headers_ms,
            error_code = error.code(),
            "Tug invocation failed"
        );
    }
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
    #[serde(skip_serializing_if = "Option::is_none")]
    guidance: Option<Guidance>,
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
pub(crate) mod tests {
    use std::{collections::VecDeque, sync::Mutex};

    use aws_sdk_bedrockagentcore::{
        config::{BehaviorVersion, Config, Credentials, Region},
        primitives::SdkBody,
    };
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::{Value, json};

    use super::*;
    use crate::{
        api_contract::assert_tug_request_fits_api,
        auth::tests::user,
        domain::reply_stream::{ReplyStreamEvent, tests::event_example},
    };

    const OLD_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-old";
    const NEW_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-new";
    const MEMORY_ID: &str = "equity_research_preferences-a1B2c3D4e5";

    pub(crate) fn example_events() -> Vec<Value> {
        vec![
            event_example("progress", &["message"]),
            event_example("delta", &["text"]),
            event_example("done", &[]),
        ]
    }

    pub(crate) fn server_sent(events: &[Value]) -> String {
        events
            .iter()
            .map(|event| {
                let name = event["event"].as_str().expect("each event has a name");
                format!("event: {name}\ndata: {}\n\n", event["data"])
            })
            .collect()
    }

    #[derive(Clone, Debug)]
    pub(crate) struct TugCall {
        uri: String,
        session: Option<String>,
        body: Value,
    }

    #[derive(Clone, Debug, Default)]
    pub(crate) struct TugFixture {
        calls: Arc<Mutex<Vec<TugCall>>>,
        starting: bool,
        json_reply: Option<(u16, Value)>,
        deletes_fail: bool,
        endless: bool,
    }

    impl HttpConnector for TugFixture {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let uri = request.uri().to_owned();
            let body: Value =
                serde_json::from_slice(request.body().bytes().expect("Brook sends JSON")).unwrap();
            let session = request
                .headers()
                .get("x-amzn-bedrock-agentcore-runtime-session-id")
                .map(str::to_owned);
            let first = {
                let mut calls = self.calls.lock().unwrap();
                calls.push(TugCall {
                    uri: uri.clone(),
                    session: session.clone(),
                    body: body.clone(),
                });
                calls.len() == 1
            };
            let response = if uri.contains("/runtimes/") {
                assert!(session.is_some(), "Brook supplies a session ID");
                assert_tug_request_fits_api(&body);
                if self.starting && first {
                    let mut conflict = reply(
                        409,
                        "application/json",
                        r#"{"message":"Session is starting"}"#.into(),
                    );
                    conflict
                        .headers_mut()
                        .insert("x-amzn-errortype", "RetryableConflictException");
                    conflict
                } else if request.headers().get("accept") == Some("application/json") {
                    let (status, json_reply) =
                        self.json_reply.clone().expect("Tug has a JSON reply");
                    let mut response = reply(status, "application/json", json_reply.to_string());
                    if status != 200 {
                        response
                            .headers_mut()
                            .insert("x-amzn-errortype", "RuntimeClientError");
                    }
                    response
                } else {
                    assert_eq!(
                        request.headers().get("accept"),
                        Some("text/event-stream"),
                        "Brook asks Tug to stream an answer"
                    );
                    reply(200, "text/event-stream; charset=utf-8", answer_to(&body))
                }
            } else {
                assert!(uri.contains(&format!("/memories/{MEMORY_ID}/")), "{uri}");
                reply(
                    200,
                    "application/json",
                    self.memory_reply(&uri, &body).to_string(),
                )
            };
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    impl TugFixture {
        pub(crate) fn starting_up() -> Self {
            Self {
                starting: true,
                ..Default::default()
            }
        }

        pub(crate) fn failing_deletes() -> Self {
            Self {
                deletes_fail: true,
                ..Default::default()
            }
        }

        pub(crate) fn listing_endlessly() -> Self {
            Self {
                endless: true,
                ..Default::default()
            }
        }

        pub(crate) fn agent(&self) -> EquityResearchAgent {
            self.agent_keeping_preferences_in(Some(MEMORY_ID.into()))
        }

        pub(crate) fn agent_without_preferences(&self) -> EquityResearchAgent {
            self.agent_keeping_preferences_in(None)
        }

        fn agent_keeping_preferences_in(
            &self,
            preferences_memory_id: Option<String>,
        ) -> EquityResearchAgent {
            let connector = self.clone();
            let client = aws_sdk_bedrockagentcore::Client::from_conf(
                Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .credentials_provider(Credentials::new(
                        "fixture-key",
                        "fixture-secret",
                        None,
                        None,
                        "test",
                    ))
                    .http_client(http_client_fn(move |_, _| {
                        SharedHttpConnector::new(connector.clone())
                    }))
                    .build(),
            );
            EquityResearchAgent::new(
                client,
                TugRuntime::Fixed(
                    "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug_test-a1b2c3d4e5"
                        .into(),
                ),
                hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]),
                preferences_memory_id,
            )
        }

        pub(crate) fn replying(status: u16, json_reply: Value) -> Self {
            Self {
                json_reply: Some((status, json_reply)),
                ..Default::default()
            }
        }

        pub(crate) fn calls(&self) -> Vec<TugCall> {
            self.calls.lock().unwrap().clone()
        }

        pub(crate) fn sent_to(&self, path_end: &str) -> Vec<Value> {
            let calls = self.calls();
            let to_path = calls
                .into_iter()
                .filter(|call| call.uri.ends_with(path_end));
            to_path.map(|call| call.body).collect()
        }

        pub(crate) fn session_of_each_call(&self) -> Vec<String> {
            self.calls()
                .into_iter()
                .filter_map(|call| call.session)
                .collect()
        }

        fn memory_reply(&self, uri: &str, sent: &Value) -> Value {
            if uri.ends_with("/memoryRecords/batchDelete") {
                let mut reply = json!({"successfulRecords": [], "failedRecords": []});
                for record in sent["records"].as_array().unwrap() {
                    let id = &record["memoryRecordId"];
                    let namespace = record["namespace"].as_str().unwrap_or_default();
                    let normalized = namespace.starts_with('/') && namespace.ends_with('/');
                    if self.deletes_fail || !normalized {
                        reply["failedRecords"].as_array_mut().unwrap().push(json!({
                            "memoryRecordId": id,
                            "status": "FAILED",
                            "errorCode": 400,
                            "errorMessage": format!("namespace '{namespace}' is not normalized"),
                        }));
                    } else {
                        reply["successfulRecords"]
                            .as_array_mut()
                            .unwrap()
                            .push(json!({"memoryRecordId": id, "status": "SUCCEEDED"}));
                    }
                }
                return reply;
            }
            let page = if sent.get("nextToken").is_some() {
                "2"
            } else {
                "1"
            };
            let mut reply = json!({"memoryRecordSummaries": [{
                "memoryRecordId": record_id(page),
                "content": {"text": "Prefers answers as tables"},
                "memoryStrategyId": "preferences-a1B2c3D4e5",
                "namespaces": [sent["namespace"]],
                "createdAt": 1_766_404_800,
            }]});
            if page == "1" || self.endless {
                reply["nextToken"] = json!("page-2");
            }
            reply
        }
    }

    fn reply(status: u16, content_type: &'static str, body: String) -> HttpResponse {
        let mut response = HttpResponse::new(status.try_into().unwrap(), SdkBody::from(body));
        response.headers_mut().insert("content-type", content_type);
        response
    }

    pub(crate) fn record_id(page: &str) -> String {
        format!("mem-{page}-{}", "a".repeat(34))
    }

    fn answer_to(question: &Value) -> String {
        let progress = "event: progress\ndata: {\"message\": \"Asking the model\"}\n\n";
        let failure = |code: &str| {
            format!("event: error\ndata: {{\"code\": \"{code}\", \"message\": \"detail\"}}\n\n")
        };
        match question["model"].as_str() {
            Some("with-an-unknown-event") => {
                let mut events = example_events();
                events.insert(1, json!({"event": "chart", "data": {"rows": []}}));
                server_sent(&events)
            }
            Some("opus") => progress.to_owned() + &failure("model_unavailable"),
            Some("stopped") => progress.to_owned() + &failure("stopped"),
            Some("unknown") => failure("unsupported_model"),
            Some("broken") => failure("equity_research_failed"),
            Some("cut-off") => progress.to_owned(),
            _ => server_sent(&answered_in_the_asked_mode(question)),
        }
    }

    /// The example events, after the mode when the question names one, as Tug answers.
    pub(crate) fn answered_in_the_asked_mode(question: &Value) -> Vec<Value> {
        let mut events = example_events();
        if let Some(guidance) = question.get("guidance") {
            events.insert(
                0,
                json!({"event": "guidance", "data": {"guidance": guidance}}),
            );
        }
        events
    }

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

        let Ok(mut stream) = agent
            .start(&user, "Test question", &[], None, None, None)
            .await
        else {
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
