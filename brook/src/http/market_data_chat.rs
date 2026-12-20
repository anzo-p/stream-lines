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
    clients::{dynamodb::ConversationStore, tug::MarketDataChat},
    config::CONVERSATION_SETTINGS,
    conversation::AnswerIds,
};

use super::{error_response::HttpError, replies::Replies};

pub(super) fn router(tug: Option<MarketDataChat>, store: Option<ConversationStore>) -> Router {
    Router::new()
        .route("/v1/market-data/chat", post(reply))
        .with_state((tug, store))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MarketDataRequest {
    prompt: String,
    model: Option<String>,
    stream: Option<bool>,
    #[serde(rename = "answerIds")]
    answer_ids: Option<AnswerIds>,
}

async fn reply(
    State((tug, store)): State<(Option<MarketDataChat>, Option<ConversationStore>)>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<MarketDataRequest>, JsonRejection>,
) -> Result<Response, HttpError> {
    let tug = tug.ok_or(AppError::TugNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a prompt")
    })?;
    let max_chars = CONVERSATION_SETTINGS.max_prompt_chars;
    if request.prompt.trim().is_empty() || request.prompt.chars().count() > max_chars {
        return Err(AppError::InvalidPrompt(max_chars).into());
    }
    if let Some(model) = &request.model
        && (model.is_empty()
            || model.len() > 32
            || !model
                .bytes()
                .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-'))
    {
        return Err(AppError::UnsupportedTugModel.into());
    }
    let replies = tug
        .start(&user, &request.prompt, request.model.as_deref())
        .await
        .map_err(AppError::from)?;
    let recorder = store
        .zip(request.answer_ids)
        .map(|(store, answer_ids)| AnswerRecorder::new(store, user, answer_ids));
    Replies::Tug(replies)
        .respond(request.stream.unwrap_or(true), recorder)
        .await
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
        auth::tests::{OTHER_USER_TOKEN, REFRESHED_TOKEN, TOKEN, fixed_key},
        brook_api,
        clients::{bedrock::BedrockChat, dynamodb::tests::DynamoDbFixture, tug::TugRuntime},
        conversation::tests as conversation,
        http::{ChatAccess, router},
        reply_events::tests::example,
    };

    use super::*;

    /// A market-data reply as the protocol's examples show it.
    fn example_events() -> Vec<Value> {
        vec![
            example("progress", &["message"]),
            example("delta", &["text"]),
            example("done", &["query_ids"]),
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
                assert_eq!(prompt["stream"], true, "Brook always asks Tug to stream");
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
                    Some("broken") => failure("tug_failed"),
                    Some(_) => progress.to_owned(),
                    None => concat!(
                        "event: delta\ndata: {\"text\": \"Fixture answer\"}\n\n",
                        "event: done\ndata: {\"query_ids\": []}\n\n",
                    )
                    .to_owned(),
                };
                HttpResponse::new(200.try_into().unwrap(), SdkBody::from(body))
            };
            response.headers_mut().insert("content-type", content_type);
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    fn brook_with(fixture: &AgentCoreFixture, store: Option<ConversationStore>) -> Router {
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
        let tug = MarketDataChat::new(
            client,
            TugRuntime::Fixed(
                "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug_test-a1b2c3d4e5"
                    .into(),
            ),
            hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]),
        );
        let direct_connector = fixture.clone();
        let bedrock = BedrockChat::new(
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
        let access = ChatAccess {
            authorizer: fixed_key(),
            token_header: header::AUTHORIZATION,
        };
        router(bedrock, Some(tug), store, access)
    }

    #[tokio::test]
    async fn reuses_tug_sessions_for_refreshed_tokens_and_isolates_users() {
        let fixture = AgentCoreFixture::default();
        let app = brook_with(&fixture, None);
        let send = |token: Option<&str>, body: &'static str| {
            let mut request = axum::http::Request::post("/v1/market-data/chat")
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
            r#"{"prompt":"Test question","model":"sonnet","stream":false}"#,
        )
        .await
        .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let body = axum::body::to_bytes(response.into_body(), 1024)
            .await
            .unwrap();
        let reply: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(reply["text"], example("delta", &["text"])["data"]["text"]);
        assert_eq!(
            reply["query_ids"],
            example("done", &["query_ids"])["data"]["query_ids"]
        );
        assert_eq!(
            send(Some(OTHER_USER_TOKEN), prompt).await.unwrap().status(),
            StatusCode::OK
        );

        for (request, status) in [
            (
                r#"{"prompt":"Test question","model":"unknown","stream":false}"#,
                StatusCode::BAD_REQUEST,
            ),
            (
                r#"{"prompt":"Test question","model":"opus","stream":false}"#,
                StatusCode::SERVICE_UNAVAILABLE,
            ),
            (
                r#"{"prompt":"Test question","model":"global.openai.gpt-6.2-sol"}"#,
                StatusCode::BAD_REQUEST,
            ),
        ] {
            assert_eq!(send(Some(TOKEN), request).await.unwrap().status(), status);
        }

        let streamed_examples = server_sent(&example_events());
        let asking_the_model = "event: progress\ndata: {\"message\":\"Asking the model\"}\n\n";
        for (request, events) in [
            (
                r#"{"prompt":"Test question","model":"sonnet","stream":true}"#,
                streamed_examples.clone(),
            ),
            (
                r#"{"prompt":"Test question","model":"opus","stream":true}"#,
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"model_unavailable\",\"message\":\"The selected model is unavailable. Choose another model\"}\n\n",
            ),
            (
                r#"{"prompt":"Test question","model":"broken","stream":true}"#,
                "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Could not invoke Tug\"}\n\n".to_owned(),
            ),
            (
                r#"{"prompt":"Test question","model":"cut-off","stream":true}"#,
                asking_the_model.to_owned()
                    + "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Tug response was interrupted\"}\n\n",
            ),
            (
                // Skips an event it does not know.
                r#"{"prompt":"Test question","model":"chart","stream":true}"#,
                streamed_examples.clone(),
            ),
            (
                // Streams unless asked not to.
                r#"{"prompt":"Test question","model":"sonnet"}"#,
                streamed_examples,
            ),
        ] {
            let response = send(Some(TOKEN), request).await.unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            let body = axum::body::to_bytes(response.into_body(), 4096)
                .await
                .unwrap();
            assert_eq!(std::str::from_utf8(&body).unwrap(), events);
        }

        let sessions = fixture.0.lock().unwrap();
        assert_eq!(sessions.len(), 12);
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
        let question: MarketDataRequest =
            serde_json::from_value(brook_api::example("MarketDataQuestion")).unwrap();
        assert!(question.answer_ids.is_some());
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
            let response = self
                .call(token, "POST", "/v1/market-data/chat", &body)
                .await;
            assert_eq!(response.status(), StatusCode::OK);
            response
        }

        async fn conversation(&self) -> Value {
            let response = self.call(TOKEN, "GET", &saved_at(), &Value::Null).await;
            serde_json::from_str(&text(response).await).unwrap()
        }
    }

    fn answer_ids() -> Value {
        brook_api::example("AnswerIds")
    }

    fn saved_at() -> String {
        let id = answer_ids()["conversationId"].as_str().unwrap().to_owned();
        format!("/v1/conversations/{id}")
    }

    async fn text(response: Response) -> String {
        let body = axum::body::to_bytes(response.into_body(), 1 << 20)
            .await
            .unwrap();
        String::from_utf8(body.to_vec()).unwrap()
    }

    #[tokio::test]
    async fn saves_the_answer_before_it_says_done() {
        let brook = SavingBrook::with_saved_question().await;

        let reply = text(brook.ask(TOKEN, "sonnet").await).await;

        assert!(reply.contains("\"conversation_version\":2"), "{reply}");
        let saved = brook.conversation().await;
        assert_eq!(saved["version"], 2);
        assert_eq!(saved["shownMessageId"], answer_ids()["answerId"]);
        assert_eq!(
            saved["messages"][3],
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
        assert!(!reply.contains("conversation_version"), "{reply}");
        assert_eq!(brook.conversation().await["version"], 1);
    }
}
