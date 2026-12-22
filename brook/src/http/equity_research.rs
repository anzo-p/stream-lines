use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    response::Response,
    routing::post,
};
use serde::Deserialize;

use crate::{
    answer_recorder::AnswerRecorder,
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
        .with_state((agent, store))
}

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
    State((agent, store)): State<(Option<EquityResearchAgent>, Option<ConversationStore>)>,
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
    let stream = agent
        .start(&user, &prompt.content, turns, model.as_deref())
        .await
        .map_err(AppError::from)?;
    let recorder = store
        .zip(answer_ids)
        .map(|(store, answer_ids)| AnswerRecorder::new(store, user, answer_ids));
    Ok(ReplyStream::EquityResearch(stream).respond(recorder))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct QuestionDraft {
    draft: String,
}

async fn suggest(
    State((agent, _)): State<(Option<EquityResearchAgent>, Option<ConversationStore>)>,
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
    use axum::{
        body::Body,
        http::{StatusCode, header},
    };
    use serde_json::{Value, json};
    use tower::ServiceExt;

    use crate::{
        api_contract::{self, check_reply, check_tug_request, equity_research_agent_example},
        auth::tests::{OTHER_USER_TOKEN, REFRESHED_TOKEN, TOKEN, fixed_key},
        clients::{bedrock::LanguageModel, dynamodb::tests::DynamoDbFixture, tug::TugRuntime},
        conversation::tests as conversation,
        http::{ConversationAccess, router},
        reply_stream::tests::example,
    };

    use super::*;

    /// An equity research reply as the protocol's examples show it.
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

    #[derive(Clone, Debug, Default)]
    struct AgentCoreFixture(Arc<Mutex<Vec<String>>>);

    impl HttpConnector for AgentCoreFixture {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let mut sessions = self.0.lock().unwrap();
            sessions.push(
                request
                    .headers()
                    .get("x-amzn-bedrock-agentcore-runtime-session-id")
                    .expect("Brook supplies a session ID")
                    .to_owned(),
            );
            let mut content_type = "application/json";
            let mut response = if sessions.len() == 1 {
                let mut conflict = HttpResponse::new(
                    409.try_into().unwrap(),
                    SdkBody::from(r#"{"message":"Session is starting"}"#),
                );
                conflict
                    .headers_mut()
                    .insert("x-amzn-errortype", "RetryableConflictException");
                conflict
            } else {
                assert_eq!(
                    request.headers().get("accept"),
                    Some("text/event-stream"),
                    "Brook always asks Tug to stream"
                );
                let prompt: Value = serde_json::from_slice(
                    request.body().bytes().expect("Brook sends a JSON request"),
                )
                .unwrap();
                check_tug_request(&prompt);
                content_type = "text/event-stream; charset=utf-8";
                let progress = "event: progress\ndata: {\"message\": \"Asking the model\"}\n\n";
                let failure = |code: &str| {
                    format!(
                        "event: error\ndata: {{\"code\": \"{code}\", \"message\": \"detail\"}}\n\n"
                    )
                };
                let body = match prompt["model"].as_str() {
                    Some("sonnet") => server_sent(&example_events()),
                    Some("chart") => {
                        let mut events = example_events();
                        events.insert(
                            1,
                            serde_json::json!({"event": "chart", "data": {"rows": []}}),
                        );
                        server_sent(&events)
                    }
                    Some("opus") => progress.to_owned() + &failure("model_unavailable"),
                    Some("unknown") => failure("unsupported_model"),
                    Some("broken") => failure("equity_research_failed"),
                    Some(_) => progress.to_owned(),
                    None => concat!(
                        "event: delta\ndata: {\"text\": \"Fixture answer\"}\n\n",
                        "event: done\ndata: {}\n\n",
                    )
                    .to_owned(),
                };
                HttpResponse::new(200.try_into().unwrap(), SdkBody::from(body))
            };
            response.headers_mut().insert("content-type", content_type);
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    fn brook_with(
        fixture: &(impl HttpConnector + Clone + 'static),
        store: Option<ConversationStore>,
    ) -> Router {
        let connector = fixture.clone();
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
        let agent = EquityResearchAgent::new(
            client,
            TugRuntime::Fixed(
                "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug_test-a1b2c3d4e5"
                    .into(),
            ),
            hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]),
        );
        let direct_connector = fixture.clone();
        let language_model = LanguageModel::new(
            aws_sdk_bedrockruntime::Client::from_conf(
                aws_sdk_bedrockruntime::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .http_client(http_client_fn(move |_, _| {
                        SharedHttpConnector::new(direct_connector.clone())
                    }))
                    .build(),
            ),
            "fixture-model".into(),
        );
        let access = ConversationAccess {
            authorizer: fixed_key(),
            token_header: header::AUTHORIZATION,
        };
        router(language_model, Some(agent), store, None, access)
    }

    #[tokio::test]
    async fn reuses_tug_sessions_for_refreshed_tokens_and_isolates_users() {
        let fixture = AgentCoreFixture::default();
        let app = brook_with(&fixture, None);
        let send = |token: Option<&str>, body: &'static str| {
            let mut request = axum::http::Request::post("/v1/equity-research")
                .header(header::CONTENT_TYPE, "application/json");
            if let Some(token) = token {
                request = request.header(header::AUTHORIZATION, format!("Bearer {token}"));
            }
            app.clone().oneshot(request.body(Body::from(body)).unwrap())
        };
        let prompt = r#"{"prompt":"Test question"}"#;
        assert_eq!(
            send(None, prompt).await.unwrap().status(),
            StatusCode::UNAUTHORIZED
        );
        assert_eq!(
            send(
                Some(TOKEN),
                r#"{"prompt":"Test question","runtimeSessionId":"client-chosen"}"#
            )
            .await
            .unwrap()
            .status(),
            StatusCode::UNPROCESSABLE_ENTITY
        );
        assert_eq!(
            send(Some(TOKEN), prompt).await.unwrap().status(),
            StatusCode::OK
        );
        let response = send(
            Some(REFRESHED_TOKEN),
            r#"{"prompt":"Test question","model":"sonnet"}"#,
        )
        .await
        .unwrap();
        assert_eq!(text(response).await, server_sent(&example_events()));
        assert_eq!(
            send(Some(OTHER_USER_TOKEN), prompt).await.unwrap().status(),
            StatusCode::OK
        );

        for (request, status, code) in [
            (
                r#"{"prompt":"Test question","model":"unknown"}"#,
                StatusCode::OK,
                "unsupported_model",
            ),
            (
                r#"{"prompt":"Test question","model":"opus"}"#,
                StatusCode::OK,
                "model_unavailable",
            ),
            (
                r#"{"prompt":"Test question","model":"global.openai.gpt-6.2-sol"}"#,
                StatusCode::BAD_REQUEST,
                "unsupported_model",
            ),
        ] {
            let response = send(Some(TOKEN), request).await.unwrap();
            assert_eq!(response.status(), status);
            let reply = text_with_status(response).await;
            assert!(reply.contains(&format!("\"code\":\"{code}\"")), "{reply}");
        }

        let streamed_examples = server_sent(&example_events());
        let asking_the_model = "event: progress\ndata: {\"message\":\"Asking the model\"}\n\n";
        for (request, events) in [
            (
                r#"{"prompt":"Test question","model":"sonnet"}"#,
                streamed_examples.clone(),
            ),
            (
                r#"{"prompt":"Test question","model":"opus"}"#,
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"model_unavailable\",\"message\":\"The selected model is unavailable. Choose another model\"}\n\n",
            ),
            (
                r#"{"prompt":"Test question","model":"broken"}"#,
                "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Could not invoke Tug\"}\n\n".to_owned(),
            ),
            (
                r#"{"prompt":"Test question","model":"cut-off"}"#,
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Tug response was interrupted\"}\n\n",
            ),
            (
                // Skips an event it does not know.
                r#"{"prompt":"Test question","model":"chart"}"#,
                streamed_examples.clone(),
            ),
        ] {
            let response = send(Some(TOKEN), request).await.unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            assert_eq!(text(response).await, events);
        }

        let sessions = fixture.0.lock().unwrap();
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

    /// Tug as it answers a question with the example events, keeping what Brook sent it.
    #[derive(Clone, Debug, Default)]
    struct AnsweringTug(Arc<Mutex<Vec<Value>>>);

    impl HttpConnector for AnsweringTug {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let sent: Value =
                serde_json::from_slice(request.body().bytes().expect("Brook sends JSON")).unwrap();
            check_tug_request(&sent);
            self.0.lock().unwrap().push(sent);
            let mut response = HttpResponse::new(
                200.try_into().unwrap(),
                SdkBody::from(server_sent(&example_events())),
            );
            response
                .headers_mut()
                .insert("content-type", "text/event-stream");
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    impl AnsweringTug {
        async fn ask(&self, question: Value) -> Response {
            let request = axum::http::Request::post("/v1/equity-research")
                .header(header::CONTENT_TYPE, "application/json")
                .header(header::AUTHORIZATION, format!("Bearer {TOKEN}"))
                .body(Body::from(question.to_string()))
                .unwrap();
            brook_with(self, None).oneshot(request).await.unwrap()
        }
    }

    #[tokio::test]
    async fn sends_tug_the_turns_before_the_prompt() {
        let tug = AnsweringTug::default();
        let follow_up = api_contract::schema("EquityResearchQuestion")["examples"][1].take();
        let first = json!({"prompt": "How did Apple do in November?", "turns": []});
        for question in [follow_up, first] {
            assert_eq!(
                text(tug.ask(question).await).await,
                server_sent(&example_events())
            );
        }

        assert_eq!(
            *tug.0.lock().unwrap(),
            vec![
                equity_research_agent_example("Question", 1),
                json!({"prompt": "How did Apple do in November?"}),
            ]
        );
    }

    #[tokio::test]
    async fn refuses_turns_that_it_can_not_send_tug() {
        let tug = AnsweringTug::default();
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
            let response = tug
                .ask(json!({"prompt": prompt, "turns": turns.clone()}))
                .await;
            assert_eq!(response.status().as_u16(), status, "{turns}");
            let reply = text_with_status(response).await;
            if let Some(code) = code {
                let failure: Value = serde_json::from_str(&reply).unwrap();
                assert_eq!(failure["code"], code, "{turns}");
            }
        }
        assert_eq!(tug.0.lock().unwrap().len(), 2, "only what fits reaches Tug");
    }

    /// Tug's suggestions as AgentCore passes them on: the reply, or a failure status.
    #[derive(Clone, Debug)]
    struct SuggestingTug {
        status: u16,
        reply: Value,
        sent: Arc<Mutex<Vec<Value>>>,
    }

    impl HttpConnector for SuggestingTug {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            assert_eq!(request.headers().get("accept"), Some("application/json"));
            let sent: Value =
                serde_json::from_slice(request.body().bytes().expect("Brook sends JSON")).unwrap();
            check_tug_request(&sent);
            self.sent.lock().unwrap().push(sent);
            let mut response = HttpResponse::new(
                self.status.try_into().unwrap(),
                SdkBody::from(self.reply.to_string()),
            );
            response
                .headers_mut()
                .insert("content-type", "application/json");
            if self.status != 200 {
                response
                    .headers_mut()
                    .insert("x-amzn-errortype", "RuntimeClientError");
            }
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    impl SuggestingTug {
        fn replying(status: u16, reply: Value) -> Self {
            Self {
                status,
                reply,
                sent: Arc::default(),
            }
        }

        async fn suggest(&self, draft: Value) -> (StatusCode, Value) {
            let path = "/v1/equity-research/suggestions";
            let request = axum::http::Request::post(path)
                .header(header::CONTENT_TYPE, "application/json")
                .header(header::AUTHORIZATION, format!("Bearer {TOKEN}"))
                .body(Body::from(draft.to_string()))
                .unwrap();
            let response = brook_with(self, None).oneshot(request).await.unwrap();
            let status = response.status();
            let body = axum::body::to_bytes(response.into_body(), 1 << 20)
                .await
                .unwrap();
            let body = String::from_utf8(body.to_vec()).unwrap();
            check_reply("POST", path, status.as_u16(), &body);
            (status, serde_json::from_str(&body).unwrap())
        }
    }

    #[tokio::test]
    async fn passes_on_the_suggestions_of_tug_for_a_draft() {
        let draft = equity_research_agent_example("QuestionDraft", 0);
        for index in [0, 1] {
            let suggestions = equity_research_agent_example("QuestionSuggestions", index);
            let tug = SuggestingTug::replying(200, suggestions.clone());
            assert_eq!(
                tug.suggest(draft.clone()).await,
                (StatusCode::OK, suggestions)
            );
            assert_eq!(*tug.sent.lock().unwrap(), vec![draft.clone()]);
        }
    }

    #[tokio::test]
    async fn refuses_a_draft_that_it_can_not_send_tug() {
        let suggestions = equity_research_agent_example("QuestionSuggestions", 0);
        let tug = SuggestingTug::replying(200, suggestions);
        let too_long = "x".repeat(CONVERSATION_SETTINGS.max_prompt_chars + 1);
        for (draft, status, code) in [
            (
                json!({"draft": " "}),
                StatusCode::BAD_REQUEST,
                "invalid_prompt",
            ),
            (
                json!({"draft": too_long}),
                StatusCode::BAD_REQUEST,
                "invalid_prompt",
            ),
            (
                json!({"draft": "Apple?", "model": "nova"}),
                StatusCode::UNPROCESSABLE_ENTITY,
                "invalid_request",
            ),
        ] {
            let (replied, failure) = tug.suggest(draft).await;
            assert_eq!((replied, failure["code"].as_str()), (status, Some(code)));
        }
        assert!(tug.sent.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn a_failure_of_tug_is_an_upstream_error() {
        let unavailable = json!({"code": "model_unavailable", "message": "detail"});
        for (tug, code) in [
            (SuggestingTug::replying(424, unavailable), "upstream_error"),
            (
                SuggestingTug::replying(200, json!({"questions": "Apple?"})),
                "upstream_invalid",
            ),
        ] {
            let (replied, failure) = tug.suggest(json!({"draft": "Apple?"})).await;
            assert_eq!(
                (replied, failure["code"].as_str()),
                (StatusCode::BAD_GATEWAY, Some(code))
            );
        }
    }

    struct SavingBrook(Router);

    impl SavingBrook {
        async fn with_saved_question() -> Self {
            let store = DynamoDbFixture::default().store();
            let brook = Self(brook_with(&AgentCoreFixture::default(), Some(store)));
            let mut conversation = conversation::example();
            conversation["version"] = json!(0);
            let messages = conversation["messages"].as_array_mut().unwrap();
            messages.pop();
            conversation["shownMessageId"] = messages.last().unwrap()["id"].clone();
            let saved = brook
                .call(TOKEN, "PUT", &saved_at(), &conversation)
                .await
                .status();
            assert_eq!(saved, StatusCode::OK);
            brook
        }

        async fn call(&self, token: &str, method: &str, path: &str, body: &Value) -> Response {
            let request = axum::http::Request::builder()
                .method(method)
                .uri(path)
                .header(header::CONTENT_TYPE, "application/json")
                .header(header::AUTHORIZATION, format!("Bearer {token}"))
                .body(Body::from(body.to_string()))
                .unwrap();
            self.0.clone().oneshot(request).await.unwrap()
        }

        async fn ask(&self, token: &str, model: &str) -> Response {
            let body =
                json!({"prompt": "Test question", "model": model, "answerIds": answer_ids()});
            let response = self.call(token, "POST", "/v1/equity-research", &body).await;
            assert_eq!(response.status(), StatusCode::OK);
            response
        }

        async fn conversation(&self) -> Value {
            let response = self.call(TOKEN, "GET", &saved_at(), &Value::Null).await;
            let body = axum::body::to_bytes(response.into_body(), 1 << 20)
                .await
                .unwrap();
            serde_json::from_slice(&body).unwrap()
        }
    }

    fn answer_ids() -> Value {
        api_contract::example("AnswerIds")
    }

    fn saved_at() -> String {
        let id = answer_ids()["conversationId"].as_str().unwrap().to_owned();
        format!("/v1/conversations/{id}")
    }

    /// The body of a successful answer, checked against the conversations API.
    async fn text(response: Response) -> String {
        assert_eq!(response.status(), StatusCode::OK);
        text_with_status(response).await
    }

    async fn text_with_status(response: Response) -> String {
        let status = response.status().as_u16();
        let body = axum::body::to_bytes(response.into_body(), 1 << 20)
            .await
            .unwrap();
        let body = String::from_utf8(body.to_vec()).unwrap();
        check_reply("POST", "/v1/equity-research", status, &body);
        body
    }

    #[tokio::test]
    async fn saves_the_answer_before_it_says_done() {
        let brook = SavingBrook::with_saved_question().await;

        let reply = text(brook.ask(TOKEN, "sonnet").await).await;

        assert!(reply.contains("\"conversationVersion\":2"), "{reply}");
        let saved = brook.conversation().await;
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
        let brook = SavingBrook::with_saved_question().await;

        drop(brook.ask(TOKEN, "sonnet").await);

        tokio::time::timeout(std::time::Duration::from_secs(5), async {
            while brook.conversation().await["version"] != 2 {
                tokio::time::sleep(std::time::Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("Brook saves the answer");
    }

    #[tokio::test]
    async fn saves_why_an_answer_failed() {
        let brook = SavingBrook::with_saved_question().await;

        text(brook.ask(TOKEN, "opus").await).await;

        let saved = brook.conversation().await;
        assert_eq!(saved["messages"][3]["failure"]["code"], "model_unavailable");
    }

    #[tokio::test]
    async fn never_saves_an_answer_to_another_users_conversation() {
        let brook = SavingBrook::with_saved_question().await;

        let reply = text(brook.ask(OTHER_USER_TOKEN, "sonnet").await).await;

        assert!(reply.contains("event: done"), "{reply}");
        assert!(!reply.contains("conversationVersion"), "{reply}");
        assert_eq!(brook.conversation().await["version"], 1);
    }
}
