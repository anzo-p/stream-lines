mod bedrock_chat;
mod error_response;
mod insights_chat;

use std::{future::Future, io, sync::Arc};

use aws_lc_rs::constant_time;
use axum::{
    Router,
    extract::{DefaultBodyLimit, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::Response,
    routing::get,
};
use tokio::net::TcpListener;

use crate::{
    app_error::AppError,
    auth::Authorizer,
    clients::{bedrock::BedrockChat, tug::InsightsChat},
};

use self::error_response::HttpError;

const MAX_BODY_BYTES: usize = 64 * 1024;
/// For a market-data prompt and for each question in a chat.
const MAX_PROMPT_CHARS: usize = 4000;
const CHAT_SCOPE: &str = "brook/chat";
/// CloudFront adds it to every request it passes on.
const ORIGIN_TOKEN_HEADER: &str = "x-origin-verify";

pub(crate) async fn serve(
    listener: TcpListener,
    chat: BedrockChat,
    tug: Option<InsightsChat>,
    authorizer: Arc<Authorizer>,
    origin_token: Option<String>,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(listener, router(chat, tug, authorizer, origin_token))
        .with_graceful_shutdown(shutdown)
        .await
}

fn router(
    chat: BedrockChat,
    tug: Option<InsightsChat>,
    authorizer: Arc<Authorizer>,
    origin_token: Option<String>,
) -> Router {
    let api = bedrock_chat::router(chat)
        .merge(insights_chat::router(tug))
        .route_layer(middleware::from_fn_with_state(
            authorizer,
            require_chat_access,
        ));
    // The last layer runs first: a call that bypasses CloudFront is refused before its token is read.
    let api = match origin_token {
        Some(token) => api.route_layer(middleware::from_fn_with_state(
            Arc::<str>::from(token),
            require_origin_token,
        )),
        None => api,
    };
    api.layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
        .layer(middleware::from_fn(add_security_headers))
}

async fn require_origin_token(
    State(token): State<Arc<str>>,
    request: Request,
    next: Next,
) -> Result<Response, HttpError> {
    let presented = request
        .headers()
        .get(ORIGIN_TOKEN_HEADER)
        .map(HeaderValue::as_bytes)
        .unwrap_or_default();
    constant_time::verify_slices_are_equal(presented, token.as_bytes())
        .map_err(|_| AppError::Forbidden)?;
    Ok(next.run(request).await)
}

/// Replies are data, never pages: a browser must not render, frame or cache them.
async fn add_security_headers(request: Request, next: Next) -> Response {
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    for (name, value) in [
        (header::X_CONTENT_TYPE_OPTIONS, "nosniff"),
        (
            header::CONTENT_SECURITY_POLICY,
            "default-src 'none'; frame-ancestors 'none'",
        ),
        (header::X_FRAME_OPTIONS, "DENY"),
        (header::REFERRER_POLICY, "no-referrer"),
        (header::STRICT_TRANSPORT_SECURITY, "max-age=63072000"),
    ] {
        headers.insert(name, HeaderValue::from_static(value));
    }
    headers
        .entry(header::CACHE_CONTROL)
        .or_insert(HeaderValue::from_static("no-store"));
    response
}

fn bearer_token(headers: &HeaderMap) -> Option<&str> {
    let mut values = headers.get_all(header::AUTHORIZATION).iter();
    let (scheme, token) = values.next()?.to_str().ok()?.split_once(' ')?;
    if values.next().is_some() || !scheme.eq_ignore_ascii_case("Bearer") {
        return None;
    }
    Some(token.trim_start_matches(' '))
}

async fn require_chat_access(
    State(authorizer): State<Arc<Authorizer>>,
    mut request: Request,
    next: Next,
) -> Result<Response, HttpError> {
    let token = bearer_token(request.headers()).ok_or(AppError::Unauthorized)?;
    let user = authorizer
        .authorize(token, CHAT_SCOPE)
        .map_err(AppError::from)?;
    request.extensions_mut().insert(user);
    Ok(next.run(request).await)
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use aws_lc_rs::hmac;
    use aws_sdk_bedrockagentcore::{
        config::{BehaviorVersion, Config, Credentials, Region},
        primitives::SdkBody,
    };
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use axum::body::Body;
    use tower::ServiceExt;

    use crate::{
        auth::tests::{
            AUDIENCE, CLIENT_ID, ISSUER, OTHER_USER_TOKEN, PUBLIC_KEY, REFRESHED_TOKEN, TOKEN,
        },
        clients::tug::TugRuntime,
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
    async fn refuses_calls_that_bypass_cloudfront_and_marks_every_reply_as_data() {
        let bedrock = BedrockChat::new(
            aws_sdk_bedrockruntime::Client::from_conf(
                aws_sdk_bedrockruntime::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .build(),
            ),
            "fixture-model".into(),
        );
        let authorizer =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, CLIENT_ID.to_owned()).unwrap();
        let origin_token = "fixture-origin-token-0123456789abcdef";
        let app = router(
            bedrock,
            None,
            Arc::new(authorizer),
            Some(origin_token.to_owned()),
        );
        let send = |origin: Option<&str>| {
            let mut request = axum::http::Request::post("/v1/market-data/chat")
                .header(header::CONTENT_TYPE, "application/json")
                .header(header::AUTHORIZATION, format!("Bearer {TOKEN}"));
            if let Some(origin) = origin {
                request = request.header(ORIGIN_TOKEN_HEADER, origin);
            }
            app.clone().oneshot(
                request
                    .body(Body::from(r#"{"prompt":"Test question"}"#))
                    .unwrap(),
            )
        };
        for origin in [
            None,
            Some("wrong"),
            Some("fixture-origin-token-0123456789abcdeF"),
        ] {
            assert_eq!(send(origin).await.unwrap().status(), StatusCode::FORBIDDEN);
        }
        // Past CloudFront's check, this Brook has no Tug to ask.
        assert_eq!(
            send(Some(origin_token)).await.unwrap().status(),
            StatusCode::SERVICE_UNAVAILABLE
        );

        let health = app
            .clone()
            .oneshot(
                axum::http::Request::get("/healthz")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(health.status(), StatusCode::NO_CONTENT);
        for response in [health, send(None).await.unwrap()] {
            let headers = response.headers();
            assert_eq!(headers[header::X_CONTENT_TYPE_OPTIONS], "nosniff");
            assert_eq!(headers[header::CACHE_CONTROL], "no-store");
            assert_eq!(headers[header::X_FRAME_OPTIONS], "DENY");
            assert_eq!(
                headers[header::CONTENT_SECURITY_POLICY],
                "default-src 'none'; frame-ancestors 'none'"
            );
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
        let tug = InsightsChat::new(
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
        let authorizer =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, CLIENT_ID.to_owned()).unwrap();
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
            r#"{"prompt":"Test question","model":"sonnet"}"#,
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
                r#"{"prompt":"Test question","model":"unknown"}"#,
                StatusCode::BAD_REQUEST,
            ),
            (
                r#"{"prompt":"Test question","model":"opus"}"#,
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
                    "event: error\ndata: {\"code\":\"model_unavailable\",\"message\":\"The selected Tug model is unavailable. Check Bedrock model access or choose another model\"}\n\n",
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
        ] {
            let response = send(Some(TOKEN), request).await.unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            let body = axum::body::to_bytes(response.into_body(), 4096)
                .await
                .unwrap();
            assert_eq!(std::str::from_utf8(&body).unwrap(), events);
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
}
