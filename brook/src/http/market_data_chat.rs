use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    http::{HeaderValue, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
    routing::post,
};
use serde::{Deserialize, Serialize};

use crate::{
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::tug::{MarketDataChat, TugEvent, TugReplies},
    conversation::CONVERSATION,
};

use super::error_response::HttpError;

pub(super) fn router(tug: Option<MarketDataChat>) -> Router {
    Router::new()
        .route("/v1/market-data/chat", post(reply))
        .with_state(tug)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MarketDataRequest {
    prompt: String,
    model: Option<String>,
    stream: Option<bool>,
}

#[derive(Serialize)]
struct Progress {
    message: String,
}

async fn reply(
    State(tug): State<Option<MarketDataChat>>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<MarketDataRequest>, JsonRejection>,
) -> Result<Response, HttpError> {
    let tug = tug.ok_or(AppError::TugNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a prompt")
    })?;
    let max_chars = CONVERSATION.max_prompt_chars;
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
    let stream = request.stream.unwrap_or(true);
    let replies = tug
        .start(&user, &request.prompt, request.model.as_deref(), stream)
        .await
        .map_err(AppError::from)?;
    let mut response = if stream {
        sse_reply(replies)
    } else {
        json_reply(replies).await?
    };
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    Ok(response)
}

fn sse_reply(mut replies: TugReplies) -> Response {
    let events = async_stream::stream! {
        loop {
            match replies.next_event().await.map_err(AppError::from) {
                Ok(TugEvent::Progress(message)) => {
                    yield Event::default().event("progress").json_data(Progress { message });
                }
                Ok(TugEvent::Answer(reply)) => {
                    yield Event::default().event("answer").json_data(reply);
                    break;
                }
                Err(error) => {
                    yield Event::default().event("error").json_data(HttpError::from(error).into_payload());
                    break;
                }
            }
        }
    };
    Sse::new(events)
        .keep_alive(
            KeepAlive::new()
                .interval(CONVERSATION.stream_keepalive())
                .text("keepalive"),
        )
        .into_response()
}

async fn json_reply(mut replies: TugReplies) -> Result<Response, HttpError> {
    loop {
        if let TugEvent::Answer(reply) = replies.next_event().await.map_err(AppError::from)? {
            return Ok(Json(reply).into_response());
        }
    }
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
    use axum::{body::Body, http::StatusCode};
    use tower::ServiceExt;

    use crate::{
        auth::{
            Authorizer,
            tests::{CLIENT_ID, ISSUER, OTHER_USER_TOKEN, PUBLIC_KEY, REFRESHED_TOKEN, TOKEN},
        },
        clients::{bedrock::BedrockChat, tug::TugRuntime},
        http::router,
    };

    use super::*;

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
                let prompt: serde_json::Value = serde_json::from_slice(
                    request.body().bytes().expect("Brook sends a JSON request"),
                )
                .unwrap();
                let body = match prompt["model"].as_str() {
                    Some(model) if prompt["stream"] == true => {
                        content_type = "text/event-stream; charset=utf-8";
                        match model {
                            "sonnet" => concat!(
                                "data: {\"progress\": \"Running query 1\"}\n\n",
                                "data: {\"answer\": \"Streamed\", \"query_ids\": []}\n\n",
                            ),
                            "opus" => concat!(
                                "data: {\"progress\": \"Asking the model\"}\n\n",
                                "data: {\"code\": \"model_unavailable\"}\n\n",
                            ),
                            "broken" => "data: {\"error\": \"internal detail\"}\n\n",
                            _ => "data: {\"progress\": \"Running query 1\"}\n\n",
                        }
                    }
                    Some("sonnet") => r#"{"answer":"Selected Sonnet","query_ids":[]}"#,
                    Some("unknown") => r#"{"code":"unsupported_model"}"#,
                    Some("opus") => r#"{"code":"model_unavailable"}"#,
                    _ => r#"{"answer":"Fixture answer","query_ids":[]}"#,
                };
                HttpResponse::new(200.try_into().unwrap(), SdkBody::from(body))
            };
            response.headers_mut().insert("content-type", content_type);
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    #[tokio::test]
    async fn reuses_tug_sessions_for_refreshed_tokens_and_isolates_users() {
        let fixture = AgentCoreFixture::default();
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
        let authorizer = Authorizer::with_key(PUBLIC_KEY, ISSUER, CLIENT_ID.to_owned()).unwrap();
        let app = router(bedrock, Some(tug), Arc::new(authorizer), None);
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
        assert_eq!(&body[..], br#"{"answer":"Selected Sonnet","query_ids":[]}"#);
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

        for (request, events) in [
            (
                r#"{"prompt":"Test question","model":"sonnet","stream":true}"#,
                concat!(
                    "event: progress\ndata: {\"message\":\"Running query 1\"}\n\n",
                    "event: answer\ndata: {\"answer\":\"Streamed\",\"query_ids\":[]}\n\n",
                ),
            ),
            (
                r#"{"prompt":"Test question","model":"opus","stream":true}"#,
                concat!(
                    "event: progress\ndata: {\"message\":\"Asking the model\"}\n\n",
                    "event: error\ndata: {\"code\":\"model_unavailable\",\"message\":\"The selected model is unavailable. Choose another model\"}\n\n",
                ),
            ),
            (
                r#"{"prompt":"Test question","model":"broken","stream":true}"#,
                "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Could not invoke Tug\"}\n\n",
            ),
            (
                r#"{"prompt":"Test question","model":"cut-off","stream":true}"#,
                concat!(
                    "event: progress\ndata: {\"message\":\"Running query 1\"}\n\n",
                    "event: error\ndata: {\"code\":\"upstream_error\",\"message\":\"Tug response was interrupted\"}\n\n",
                ),
            ),
            (
                // A Tug that cannot stream yet replies with plain JSON.
                r#"{"prompt":"Test question","stream":true}"#,
                "event: answer\ndata: {\"answer\":\"Fixture answer\",\"query_ids\":[]}\n\n",
            ),
            (
                // Streams unless asked not to.
                r#"{"prompt":"Test question","model":"sonnet"}"#,
                concat!(
                    "event: progress\ndata: {\"message\":\"Running query 1\"}\n\n",
                    "event: answer\ndata: {\"answer\":\"Streamed\",\"query_ids\":[]}\n\n",
                ),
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
}
