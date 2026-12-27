use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    http::StatusCode,
    response::Response,
    routing::{delete, post},
};
use serde::Deserialize;
use uuid::Uuid;

use crate::{
    answer_recorder::{AnswerRecorder, SentToTug},
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::{
        dynamodb::ConversationStore,
        tug::{EquityResearchAgent, QuestionSuggestions},
    },
    config::CONVERSATION_SETTINGS,
    conversation::{AnswerIds, Role, Turn},
};

use super::{error_response::HttpError, reply_stream::ReplyStream, turns::check_turns};

pub(super) fn router(
    agent: Option<EquityResearchAgent>,
    store: Option<ConversationStore>,
) -> Router {
    Router::new()
        .route("/v1/equity-research", post(reply))
        .route("/v1/equity-research/suggestions", post(suggest))
        .route("/v1/equity-research/stop", post(stop))
        .route("/v1/equity-research/preferences", delete(forget))
        .with_state((agent, store))
}

type AgentState = State<(Option<EquityResearchAgent>, Option<ConversationStore>)>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct EquityResearchQuestion {
    prompt: String,
    model: Option<String>,
    #[serde(default)]
    turns: Vec<Turn>,
    #[serde(rename = "answerIds")]
    answer_ids: Option<AnswerIds>,
}

async fn reply(
    State((agent, store)): AgentState,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<EquityResearchQuestion>, JsonRejection>,
) -> Result<Response, HttpError> {
    let agent = agent.ok_or(AppError::EquityResearchNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a prompt")
    })?;
    check_prompt(&request.prompt)?;
    if let Some(model) = &request.model
        && (model.is_empty()
            || model.len() > 32
            || !model
                .bytes()
                .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-'))
    {
        return Err(AppError::UnsupportedEquityResearchModel.into());
    }
    let EquityResearchQuestion {
        prompt,
        model,
        turns: mut messages,
        answer_ids,
    } = request;
    messages.push(Turn {
        role: Role::User,
        content: prompt,
    });
    check_turns(&messages, &CONVERSATION_SETTINGS.equity_research_limits)?;
    let (prompt, turns) = messages
        .split_last()
        .expect("the prompt is the last message");
    let question_id = answer_ids.as_ref().map(|ids| ids.question_id);
    let stream = agent
        .start(&user, &prompt.content, turns, model.as_deref(), question_id)
        .await
        .map_err(AppError::from)?;
    let sent_to_tug = SentToTug {
        prompt: prompt.content.clone(),
        turns: turns.to_vec(),
    };
    let recorder = store.zip(answer_ids).map(|(store, answer_ids)| {
        AnswerRecorder::new(store, user, answer_ids).fingerprinting(sent_to_tug)
    });
    Ok(ReplyStream::EquityResearch(stream).respond(recorder))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct QuestionDraft {
    draft: String,
}

async fn suggest(
    State((agent, _)): AgentState,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<QuestionDraft>, JsonRejection>,
) -> Result<Json<QuestionSuggestions>, HttpError> {
    let agent = agent.ok_or(AppError::EquityResearchNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a draft")
    })?;
    check_prompt(&request.draft)?;
    let suggestions = agent
        .suggest(&user, &request.draft)
        .await
        .map_err(AppError::from)?;
    Ok(Json(suggestions))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AnswerStop {
    #[serde(rename = "questionId")]
    question_id: Uuid,
}

async fn stop(
    State((agent, _)): AgentState,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<AnswerStop>, JsonRejection>,
) -> Result<StatusCode, HttpError> {
    let agent = agent.ok_or(AppError::EquityResearchNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a questionId")
    })?;
    agent
        .stop(&user, request.question_id)
        .await
        .map_err(AppError::from)?;
    Ok(StatusCode::NO_CONTENT)
}

async fn forget(
    State((agent, _)): AgentState,
    Extension(user): Extension<AuthenticatedUser>,
) -> Result<StatusCode, HttpError> {
    let agent = agent.ok_or(AppError::EquityResearchNotConfigured)?;
    agent
        .forget_preferences(&user)
        .await
        .map_err(AppError::from)?;
    Ok(StatusCode::NO_CONTENT)
}

fn check_prompt(prompt: &str) -> Result<(), AppError> {
    let max_chars = CONVERSATION_SETTINGS.max_prompt_chars;
    if prompt.trim().is_empty() || prompt.chars().count() > max_chars {
        return Err(AppError::InvalidPrompt(max_chars));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};

    use aws_lc_rs::hmac;
    use aws_sdk_bedrockagentcore::{
        config::{BehaviorVersion, Config, Credentials, Region},
        primitives::SdkBody,
    };
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use axum::http::Method;
    use serde_json::{Value, json};

    use crate::{
        api_contract::{self, check_tug_request, equity_research_agent_example},
        auth::tests::{OTHER_USER_TOKEN, REFRESHED_TOKEN, TOKEN},
        clients::{dynamodb::tests::DynamoDbFixture, tug::TugRuntime},
        conversation::tests as conversation,
        http::tests::Brook,
        reply_stream::tests::example,
    };

    use super::*;

    const ASK: &str = "/v1/equity-research";
    const PREFERENCES: &str = "/v1/equity-research/preferences";
    const SUGGEST: &str = "/v1/equity-research/suggestions";
    const STOP: &str = "/v1/equity-research/stop";
    const MEMORY_ID: &str = "equity_research_preferences-a1B2c3D4e5";

    fn example_events() -> Vec<Value> {
        vec![
            example("progress", &["message"]),
            example("delta", &["text"]),
            example("done", &[]),
        ]
    }

    fn server_sent(events: &[Value]) -> String {
        events
            .iter()
            .map(|event| {
                let name = event["event"].as_str().expect("each event has a name");
                format!("event: {name}\ndata: {}\n\n", event["data"])
            })
            .collect()
    }

    #[derive(Clone, Debug)]
    struct TugCall {
        uri: String,
        session: Option<String>,
        body: Value,
    }

    #[derive(Clone, Debug, Default)]
    struct TugFixture {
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
                check_tug_request(&body);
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
        fn replying(status: u16, json_reply: Value) -> Self {
            Self {
                json_reply: Some((status, json_reply)),
                ..Default::default()
            }
        }

        fn calls(&self) -> Vec<TugCall> {
            self.calls.lock().unwrap().clone()
        }

        fn sent_to(&self, path_end: &str) -> Vec<Value> {
            let calls = self.calls();
            let to_path = calls
                .into_iter()
                .filter(|call| call.uri.ends_with(path_end));
            to_path.map(|call| call.body).collect()
        }

        /// The session of each call to Tug.
        fn sessions(&self) -> Vec<String> {
            self.calls()
                .into_iter()
                .filter_map(|call| call.session)
                .collect()
        }

        fn memory_reply(&self, uri: &str, sent: &Value) -> Value {
            if uri.ends_with("/memoryRecords/batchDelete") {
                let status = if self.deletes_fail {
                    "FAILED"
                } else {
                    "SUCCEEDED"
                };
                let records: Vec<Value> = sent["records"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|record| json!({"memoryRecordId": record["memoryRecordId"], "status": status}))
                    .collect();
                let (succeeded, failed) = if self.deletes_fail {
                    (json!([]), json!(records))
                } else {
                    (json!(records), json!([]))
                };
                return json!({"successfulRecords": succeeded, "failedRecords": failed});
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

    fn record_id(page: &str) -> String {
        format!("mem-{page}-{}", "a".repeat(34))
    }

    /// A failure for the models `opus`, `stopped`, `unknown` and `broken`, a progress update alone
    /// for `cut-off`, and otherwise the protocol's example events.
    fn answer_to(question: &Value) -> String {
        let progress = "event: progress\ndata: {\"message\": \"Asking the model\"}\n\n";
        let failure = |code: &str| {
            format!("event: error\ndata: {{\"code\": \"{code}\", \"message\": \"detail\"}}\n\n")
        };
        match question["model"].as_str() {
            Some("chart") => {
                let mut events = example_events();
                events.insert(1, json!({"event": "chart", "data": {"rows": []}}));
                server_sent(&events)
            }
            Some("opus") => progress.to_owned() + &failure("model_unavailable"),
            Some("stopped") => progress.to_owned() + &failure("stopped"),
            Some("unknown") => failure("unsupported_model"),
            Some("broken") => failure("equity_research_failed"),
            Some("cut-off") => progress.to_owned(),
            _ => server_sent(&example_events()),
        }
    }

    fn agent(tug: &TugFixture, preferences_memory_id: Option<String>) -> EquityResearchAgent {
        let connector = tug.clone();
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

    fn brook(tug: &TugFixture, conversations: Option<ConversationStore>) -> Brook {
        Brook::answering(agent(tug, Some(MEMORY_ID.into())), conversations)
    }

    async fn ask(brook: &Brook, token: &str, question: Value) -> (u16, String) {
        brook
            .call_for_text(token, Method::POST, ASK, question.to_string())
            .await
    }

    async fn forget(brook: &Brook, token: &str) -> (u16, Value) {
        brook.call(token, Method::DELETE, PREFERENCES, "").await
    }

    fn with_model(model: &str) -> Value {
        json!({"prompt": "Test question", "model": model})
    }

    #[tokio::test]
    async fn reuses_tug_sessions_for_refreshed_tokens_and_isolates_users() {
        let tug = TugFixture {
            starting: true,
            ..Default::default()
        };
        let brook = brook(&tug, None);
        let question = json!({"prompt": "Test question"});
        assert_eq!(brook.call_without_token(Method::POST, ASK).await.0, 401);
        let chosen_session =
            json!({"prompt": "Test question", "runtimeSessionId": "client-chosen"});
        assert_eq!(ask(&brook, TOKEN, chosen_session).await.0, 422);
        assert_eq!(ask(&brook, TOKEN, question.clone()).await.0, 200);
        assert_eq!(
            ask(&brook, REFRESHED_TOKEN, with_model("sonnet")).await,
            (200, server_sent(&example_events()))
        );
        assert_eq!(ask(&brook, OTHER_USER_TOKEN, question).await.0, 200);

        for (model, status, code) in [
            ("unknown", 200, "unsupported_model"),
            ("opus", 200, "model_unavailable"),
            ("global.openai.gpt-6.2-sol", 400, "unsupported_model"),
        ] {
            let (replied, reply) = ask(&brook, TOKEN, with_model(model)).await;
            assert_eq!(replied, status);
            assert!(reply.contains(&format!("\"code\":\"{code}\"")), "{reply}");
        }

        let streamed_examples = server_sent(&example_events());
        let asking_the_model = "event: progress\ndata: {\"message\":\"Asking the model\"}\n\n";
        for (model, events) in [
            ("sonnet", streamed_examples.clone()),
            (
                "opus",
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"model_unavailable\",\"message\":\"The selected model is unavailable. Choose another model\"}\n\n",
            ),
            (
                "broken",
                "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Could not invoke Tug\"}\n\n".to_owned(),
            ),
            (
                "cut-off",
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Tug response was interrupted\"}\n\n",
            ),
            // Skips an event it does not know.
            ("chart", streamed_examples.clone()),
        ] {
            assert_eq!(ask(&brook, TOKEN, with_model(model)).await, (200, events));
        }

        let sessions = tug.sessions();
        assert_eq!(sessions.len(), 11);
        assert_eq!(sessions[0].len(), 64);
        assert!(sessions[0].bytes().all(|byte| byte.is_ascii_hexdigit()));
        assert_eq!(
            sessions[0], sessions[1],
            "the conflict retries the same session"
        );
        assert_eq!(sessions[0], sessions[2], "token refresh keeps the session");
        assert_ne!(sessions[0], sessions[3], "users have separate sessions");
    }

    #[test]
    fn reads_the_question_of_the_protocol() {
        let question: EquityResearchQuestion =
            serde_json::from_value(api_contract::example("EquityResearchQuestion")).unwrap();
        assert!(question.answer_ids.is_some());
    }

    #[tokio::test]
    async fn sends_tug_the_turns_before_the_prompt() {
        let tug = TugFixture::default();
        let brook = brook(&tug, None);
        let follow_up = api_contract::schema("EquityResearchQuestion")["examples"][1].take();
        let first = json!({"prompt": "How did Apple do in November?", "turns": []});
        for question in [follow_up, first] {
            assert_eq!(
                ask(&brook, TOKEN, question).await,
                (200, server_sent(&example_events()))
            );
        }

        let mut sent = tug.sent_to("/invocations");
        let actor_ids: Vec<Value> = sent
            .iter_mut()
            .map(|question| question.as_object_mut().unwrap().remove("actorId").unwrap())
            .collect();
        assert_eq!(actor_ids[0], actor_ids[1], "one user is one actor");
        let mut follow_up = equity_research_agent_example("Question", 1);
        follow_up.as_object_mut().unwrap().remove("actorId");
        assert_eq!(
            sent,
            vec![
                follow_up,
                json!({"prompt": "How did Apple do in November?"}),
            ]
        );
    }

    #[tokio::test]
    async fn forgets_the_preferences_that_tug_keeps_of_the_user_and_no_others() {
        let tug = TugFixture::default();
        let brook = brook(&tug, None);
        ask(&brook, TOKEN, json!({"prompt": "Test question"})).await;

        assert_eq!(forget(&brook, TOKEN).await, (204, Value::Null));
        assert_eq!(forget(&brook, OTHER_USER_TOKEN).await.0, 204);

        let (asked, listed, deleted) = (
            tug.sent_to("/invocations"),
            tug.sent_to("/memoryRecords"),
            tug.sent_to("/batchDelete"),
        );
        let actor_id = asked[0]["actorId"].as_str().unwrap();
        let namespace = CONVERSATION_SETTINGS
            .preferences
            .namespace
            .replace("{actorId}", actor_id);
        assert_eq!(
            listed[..2],
            [
                json!({"namespace": namespace, "maxResults": 100}),
                json!({"namespace": namespace, "maxResults": 100, "nextToken": "page-2"}),
            ]
        );
        let records =
            |page: &str| json!({"memoryRecordId": record_id(page), "namespace": namespace});
        assert_eq!(deleted[0], json!({"records": [records("1"), records("2")]}));
        assert_ne!(
            listed[2]["namespace"],
            json!(namespace),
            "users have their own"
        );
        assert_eq!(deleted.len(), 2);
    }

    #[tokio::test]
    async fn says_when_it_could_not_forget() {
        let failing = TugFixture {
            deletes_fail: true,
            ..Default::default()
        };
        let endless = TugFixture {
            endless: true,
            ..Default::default()
        };
        let without_memory = TugFixture::default();
        for (brook, status, code) in [
            (brook(&failing, None), 502, "upstream_error"),
            (brook(&endless, None), 502, "upstream_error"),
            (
                Brook::answering(agent(&without_memory, None), None),
                503,
                "preferences_not_configured",
            ),
        ] {
            let (replied, failure) = forget(&brook, TOKEN).await;
            assert_eq!((replied, failure["code"].as_str()), (status, Some(code)));
        }
        assert!(without_memory.calls().is_empty());
        let deleted = endless.sent_to("/batchDelete");
        assert!(!deleted.is_empty(), "it deletes what it could list");
    }

    #[tokio::test]
    async fn refuses_turns_that_it_can_not_send_tug() {
        let tug = TugFixture::default();
        let brook = brook(&tug, None);
        let limits = &CONVERSATION_SETTINGS.equity_research_limits;
        let prompt = "Test question";
        let question = json!({"role": "user", "content": "q"});
        let answer = |content: String| json!({"role": "assistant", "content": content});
        let filling = "a".repeat(limits.max_chars - 1 - prompt.len());
        let too_long_question = "q".repeat(CONVERSATION_SETTINGS.max_prompt_chars + 1);
        let pair = [question.clone(), answer("a".into())];
        let pairs = |count: usize| json!(pair.iter().cycle().take(2 * count).collect::<Vec<_>>());
        for (turns, status, code) in [
            (json!([question, answer(filling.clone())]), 200, None),
            (pairs((limits.max_messages - 1) / 2), 200, None),
            (json!([question]), 400, Some("invalid_messages")),
            (
                json!([answer("a".into()), question]),
                400,
                Some("invalid_messages"),
            ),
            (
                json!([question, answer(" ".into())]),
                400,
                Some("invalid_messages"),
            ),
            (
                json!([{"role": "user", "content": too_long_question}, answer("a".into())]),
                400,
                Some("invalid_prompt"),
            ),
            (
                json!([question, answer(filling + "a")]),
                400,
                Some("question_too_long"),
            ),
            (
                pairs(limits.max_messages / 2 + 1),
                400,
                Some("question_too_long"),
            ),
            (
                json!([question, {"role": "system", "content": "a"}]),
                422,
                Some("invalid_request"),
            ),
            (
                json!([question, {"role": "assistant", "content": "a", "extra": 1}]),
                422,
                Some("invalid_request"),
            ),
        ] {
            let (replied, reply) = ask(
                &brook,
                TOKEN,
                json!({"prompt": prompt, "turns": turns.clone()}),
            )
            .await;
            assert_eq!(replied, status, "{turns}");
            if let Some(code) = code {
                let failure: Value = serde_json::from_str(&reply).unwrap();
                assert_eq!(failure["code"], code, "{turns}");
            }
        }
        assert_eq!(tug.calls().len(), 2, "only what fits reaches Tug");
    }

    #[tokio::test]
    async fn passes_on_the_suggestions_of_tug_for_a_draft() {
        let draft = equity_research_agent_example("QuestionDraft", 0);
        for index in [0, 1] {
            let suggestions = equity_research_agent_example("QuestionSuggestions", index);
            let tug = TugFixture::replying(200, suggestions.clone());
            assert_eq!(
                brook(&tug, None).post(TOKEN, SUGGEST, &draft).await,
                (200, suggestions)
            );
            assert_eq!(tug.sent_to("/invocations"), vec![draft.clone()]);
        }
    }

    #[tokio::test]
    async fn refuses_a_draft_that_it_can_not_send_tug() {
        let suggestions = equity_research_agent_example("QuestionSuggestions", 0);
        let tug = TugFixture::replying(200, suggestions);
        let brook = brook(&tug, None);
        let too_long = "x".repeat(CONVERSATION_SETTINGS.max_prompt_chars + 1);
        for (draft, status, code) in [
            (json!({"draft": " "}), 400, "invalid_prompt"),
            (json!({"draft": too_long}), 400, "invalid_prompt"),
            (
                json!({"draft": "Apple?", "model": "nova"}),
                422,
                "invalid_request",
            ),
        ] {
            let (replied, failure) = brook.post(TOKEN, SUGGEST, &draft).await;
            assert_eq!((replied, failure["code"].as_str()), (status, Some(code)));
        }
        assert!(tug.calls().is_empty());
    }

    #[tokio::test]
    async fn a_failure_of_tug_is_an_upstream_error() {
        let unavailable = json!({"code": "model_unavailable", "message": "detail"});
        for (tug, code) in [
            (TugFixture::replying(424, unavailable), "upstream_error"),
            (
                TugFixture::replying(200, json!({"questions": "Apple?"})),
                "upstream_invalid",
            ),
        ] {
            let draft = json!({"draft": "Apple?"});
            let (replied, failure) = brook(&tug, None).post(TOKEN, SUGGEST, &draft).await;
            assert_eq!((replied, failure["code"].as_str()), (502, Some(code)));
        }
    }

    #[tokio::test]
    async fn sends_the_stop_to_the_session_where_the_users_answers_run() {
        let tug = TugFixture::replying(200, equity_research_agent_example("AnswerStopResult", 0));
        let brook = brook(&tug, None);
        assert_eq!(
            ask(&brook, TOKEN, json!({"prompt": "Test question"}))
                .await
                .0,
            200
        );

        let replied = brook
            .post(TOKEN, STOP, &api_contract::example("AnswerStop"))
            .await;

        assert_eq!(replied, (204, Value::Null));
        assert_eq!(
            tug.sent_to("/invocations")[1..],
            [equity_research_agent_example("AnswerStop", 0)]
        );
        let sessions = tug.sessions();
        assert_eq!(sessions[1], sessions[0]);
    }

    #[tokio::test]
    async fn refuses_a_stop_without_a_question_id() {
        let tug = TugFixture::replying(200, json!({"stopped": true}));
        let brook = brook(&tug, None);
        let question_id = api_contract::example("AnswerStop")["questionId"].clone();
        for stop in [
            json!({}),
            json!({"questionId": "question-1"}),
            json!({"questionId": question_id, "prompt": "Apple?"}),
        ] {
            let (replied, failure) = brook.post(TOKEN, STOP, &stop).await;
            assert_eq!(
                (replied, failure["code"].as_str()),
                (422, Some("invalid_request"))
            );
        }
        assert!(tug.calls().is_empty());
    }

    #[tokio::test]
    async fn a_stop_that_tug_did_not_take_is_an_upstream_error() {
        let stop = api_contract::example("AnswerStop");
        let refused = json!({"code": "invalid_prompt", "message": "detail"});
        for (tug, code) in [
            (TugFixture::replying(400, refused), "upstream_error"),
            (
                TugFixture::replying(200, json!({"stopped": "yes"})),
                "upstream_invalid",
            ),
        ] {
            let (replied, failure) = brook(&tug, None).post(TOKEN, STOP, &stop).await;
            assert_eq!((replied, failure["code"].as_str()), (502, Some(code)));
        }
    }

    fn answer_ids() -> Value {
        api_contract::example("AnswerIds")
    }

    fn saved_at() -> String {
        let id = answer_ids()["conversationId"].as_str().unwrap().to_owned();
        format!("/v1/conversations/{id}")
    }

    async fn brook_with_saved_question() -> Brook {
        let brook = brook(
            &TugFixture::default(),
            Some(DynamoDbFixture::default().store()),
        );
        let mut conversation = conversation::example();
        conversation["version"] = json!(0);
        let messages = conversation["messages"].as_array_mut().unwrap();
        messages.pop();
        conversation["shownMessageId"] = messages.last().unwrap()["id"].clone();
        assert_eq!(brook.put(TOKEN, &conversation).await.0, 200);
        brook
    }

    fn saving(model: &str) -> String {
        json!({"prompt": "Test question", "model": model, "answerIds": answer_ids()}).to_string()
    }

    /// The answer, streamed in full.
    async fn answer(brook: &Brook, token: &str, model: &str) -> String {
        let (status, reply) = brook
            .call_for_text(token, Method::POST, ASK, saving(model))
            .await;
        assert_eq!(status, 200);
        reply
    }

    async fn saved(brook: &Brook) -> Value {
        brook.get(TOKEN, &saved_at()).await.1
    }

    #[tokio::test]
    async fn saves_the_answer_before_it_says_done() {
        let brook = brook_with_saved_question().await;

        let reply = answer(&brook, TOKEN, "sonnet").await;

        assert!(reply.contains("\"conversationVersion\":2"), "{reply}");
        let saved = saved(&brook).await;
        assert_eq!(saved["version"], 2);
        assert_eq!(saved["shownMessageId"], answer_ids()["answerId"]);
        let mut answer = saved["messages"][3].clone();
        let answered_at = answer.as_object_mut().unwrap().remove("answeredAt");
        assert_eq!(answered_at.as_ref(), Some(&saved["updatedAt"]));
        assert_eq!(
            answer,
            json!({
                "id": answer_ids()["answerId"],
                "parentId": answer_ids()["questionId"],
                "role": "assistant",
                "text": example("delta", &["text"])["data"]["text"],
                "progress": [example("progress", &["message"])["data"]["message"]],
            })
        );
    }

    #[tokio::test]
    async fn saves_the_answer_when_the_caller_leaves() {
        let brook = brook_with_saved_question().await;

        let response = brook.send(TOKEN, Method::POST, ASK, saving("sonnet")).await;
        assert_eq!(response.status().as_u16(), 200);
        drop(response);

        tokio::time::timeout(std::time::Duration::from_secs(5), async {
            while saved(&brook).await["version"] != 2 {
                tokio::time::sleep(std::time::Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("Brook saves the answer");
    }

    #[tokio::test]
    async fn saves_why_an_answer_failed() {
        let brook = brook_with_saved_question().await;

        answer(&brook, TOKEN, "opus").await;

        let saved = saved(&brook).await;
        assert_eq!(saved["messages"][3]["failure"]["code"], "model_unavailable");
    }

    #[tokio::test]
    async fn saves_an_answer_that_tug_stopped_as_stopped_by_the_user() {
        let brook = brook_with_saved_question().await;

        let reply = answer(&brook, TOKEN, "stopped").await;

        let stopped = json!({"code": "stopped", "message": "Stopped"});
        assert!(
            reply.ends_with(&format!("event: error\ndata: {stopped}\n\n")),
            "{reply}"
        );
        assert_eq!(saved(&brook).await["messages"][3]["failure"], stopped);
    }

    #[tokio::test]
    async fn records_an_answer_only_if_tug_read_what_brook_recorded() {
        let mut recorded = conversation::with_version(0);
        recorded["messages"].as_array_mut().unwrap().drain(..2);
        let [question, answer] = [0, 1].map(|index| recorded["messages"][index].clone());
        let follow_up = json!({
            "id": "5e8f3ca2-7b4d-4f16-8c39-d2f9a8b71e55",
            "parentId": answer["id"],
            "role": "user",
            "text": "And in December?"
        });
        let turn = |role: &str, content: &Value| json!({"role": role, "content": content});
        let read = json!([
            turn("user", &question["text"]),
            turn("assistant", &answer["text"])
        ]);
        let forged_answer = json!("Apple's shares rose 40% in November 2026.");
        let forged = json!([
            turn("user", &question["text"]),
            turn("assistant", &forged_answer)
        ]);
        let answer_ids = json!({
            "conversationId": recorded["id"],
            "questionId": follow_up["id"],
            "answerId": "6f9a4db3-8c5e-4a27-9d4a-e3a0b9c82f66"
        });

        for (brook_recorded_the_history, prompt, turns, is_recorded) in [
            (true, "And in December?", read.clone(), true),
            (true, "And in December?", json!([]), true),
            (true, "And in December?", forged, false),
            (true, "And in January?", read.clone(), false),
            (false, "And in December?", read, false),
        ] {
            let table = DynamoDbFixture::default();
            let brook = brook(&TugFixture::default(), Some(table.store()));
            if brook_recorded_the_history {
                table.record("test-subject", recorded.clone()).await;
            } else {
                assert_eq!(brook.put(TOKEN, &recorded).await.0, 200);
            }
            let mut saved_by_bridge = recorded.clone();
            saved_by_bridge["version"] = json!(1);
            saved_by_bridge["messages"]
                .as_array_mut()
                .unwrap()
                .push(follow_up.clone());
            saved_by_bridge["shownMessageId"] = follow_up["id"].clone();
            assert_eq!(brook.put(TOKEN, &saved_by_bridge).await.0, 200);
            let asked = json!({"prompt": prompt, "model": "sonnet", "turns": turns, "answerIds": answer_ids});

            assert_eq!(ask(&brook, TOKEN, asked).await.0, 200);

            let saved = table
                .saved_with_fingerprints("test-subject", &recorded["id"])
                .await;
            let id = saved.conversation.id;
            let added = &saved.conversation.messages()[2..];
            assert_eq!(added.len(), 2);
            for message in added {
                assert_eq!(
                    saved.fingerprints.recorded(id, message),
                    is_recorded,
                    "{prompt} {turns}"
                );
            }
        }
    }

    #[tokio::test]
    async fn never_saves_an_answer_to_another_users_conversation() {
        let brook = brook_with_saved_question().await;

        let reply = answer(&brook, OTHER_USER_TOKEN, "sonnet").await;

        assert!(reply.contains("event: done"), "{reply}");
        assert!(!reply.contains("conversationVersion"), "{reply}");
        assert_eq!(saved(&brook).await["version"], 1);
    }
}
