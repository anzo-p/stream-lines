use std::sync::Arc;

use aws_lc_rs::constant_time;
use axum::{
    extract::{Request, State},
    http::{HeaderMap, HeaderName, HeaderValue, header},
    middleware::Next,
    response::Response,
};

use crate::{app_error::AppError, auth::Authorizer, config::OriginToken};

use super::error_response::HttpError;

pub(crate) struct ChatAccess {
    pub(crate) authorizer: Authorizer,
    pub(crate) token_header: HeaderName,
}

pub(super) async fn require_origin_token(
    State(token): State<Arc<OriginToken>>,
    request: Request,
    next: Next,
) -> Result<Response, HttpError> {
    let presented = request
        .headers()
        .get(&token.header)
        .map(HeaderValue::as_bytes)
        .unwrap_or_default();
    constant_time::verify_slices_are_equal(presented, token.value.as_bytes())
        .map_err(|_| AppError::Forbidden)?;
    Ok(next.run(request).await)
}

/// Replies are data, never pages: a browser must not render, frame or cache them.
pub(super) async fn add_security_headers(request: Request, next: Next) -> Response {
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

pub(super) async fn require_chat_access(
    State(access): State<Arc<ChatAccess>>,
    mut request: Request,
    next: Next,
) -> Result<Response, HttpError> {
    let token =
        bearer_token(request.headers(), &access.token_header).ok_or(AppError::Unauthorized)?;
    let user = access
        .authorizer
        .authorize(token)
        .await
        .map_err(AppError::from)?;
    request.extensions_mut().insert(user);
    Ok(next.run(request).await)
}

fn bearer_token<'a>(headers: &'a HeaderMap, name: &HeaderName) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let (scheme, token) = values.next()?.to_str().ok()?.split_once(' ')?;
    if values.next().is_some() || !scheme.eq_ignore_ascii_case("Bearer") {
        return None;
    }
    Some(token.trim_start_matches(' '))
}

#[cfg(test)]
mod tests {
    use aws_sdk_bedrockruntime::config::{BehaviorVersion, Region};
    use axum::{body::Body, http::StatusCode};
    use tower::ServiceExt;

    use crate::{
        auth::tests::{TOKEN, fixed_key},
        clients::bedrock::BedrockChat,
        http::router,
    };

    use super::*;

    fn bedrock() -> BedrockChat {
        BedrockChat::new(
            aws_sdk_bedrockruntime::Client::from_conf(
                aws_sdk_bedrockruntime::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .build(),
            ),
            "fixture-model".into(),
        )
    }

    fn access_with_token_in(header_name: &'static str) -> ChatAccess {
        ChatAccess {
            authorizer: fixed_key(),
            token_header: HeaderName::from_static(header_name),
        }
    }

    fn ask_market_data() -> axum::http::request::Builder {
        axum::http::Request::post("/v1/market-data/chat")
            .header(header::CONTENT_TYPE, "application/json")
    }

    const PROMPT: &str = r#"{"prompt":"Test question"}"#;

    #[tokio::test]
    async fn reads_the_token_only_from_the_configured_header() {
        let app = router(
            bedrock(),
            None,
            access_with_token_in("x-viewer-authorization"),
            None,
        );
        let bearer = format!("Bearer {TOKEN}");
        let in_authorization = ask_market_data().header(header::AUTHORIZATION, &bearer);
        let in_configured = ask_market_data()
            .header(header::AUTHORIZATION, "AWS4-HMAC-SHA256 Credential=fixture")
            .header("x-viewer-authorization", &bearer);

        for (request, status) in [
            (in_authorization, StatusCode::UNAUTHORIZED),
            // Past the token check, this Brook has no Tug to ask.
            (in_configured, StatusCode::SERVICE_UNAVAILABLE),
        ] {
            let response = app
                .clone()
                .oneshot(request.body(Body::from(PROMPT)).unwrap())
                .await
                .unwrap();
            assert_eq!(response.status(), status);
        }
    }

    #[tokio::test]
    async fn refuses_calls_that_bypass_cloudfront_and_marks_every_reply_as_data() {
        let origin_token = "fixture-origin-token-0123456789abcdef";
        let app = router(
            bedrock(),
            None,
            access_with_token_in("authorization"),
            Some(OriginToken {
                header: HeaderName::from_static("x-fixture-origin"),
                value: origin_token.to_owned(),
            }),
        );
        let send_as = |header_name: &'static str, origin: Option<&str>| {
            let mut request =
                ask_market_data().header(header::AUTHORIZATION, format!("Bearer {TOKEN}"));
            if let Some(origin) = origin {
                request = request.header(header_name, origin);
            }
            app.clone()
                .oneshot(request.body(Body::from(PROMPT)).unwrap())
        };
        let send = |origin: Option<&str>| send_as("x-fixture-origin", origin);
        for origin in [
            None,
            Some("wrong"),
            Some("fixture-origin-token-0123456789abcdeF"),
        ] {
            assert_eq!(send(origin).await.unwrap().status(), StatusCode::FORBIDDEN);
        }
        assert_eq!(
            send_as("x-origin-verify", Some(origin_token))
                .await
                .unwrap()
                .status(),
            StatusCode::FORBIDDEN
        );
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
}
