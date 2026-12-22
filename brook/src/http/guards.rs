use std::sync::Arc;

use axum::{
    extract::{Request, State},
    http::{HeaderMap, HeaderName, HeaderValue, header},
    middleware::Next,
    response::Response,
};

use crate::{app_error::AppError, auth::Authorizer};

use super::error_response::HttpError;

pub(crate) struct ConversationAccess {
    pub(crate) authorizer: Authorizer,
    pub(crate) token_header: HeaderName,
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

pub(super) async fn require_conversation_access(
    State(access): State<Arc<ConversationAccess>>,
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
pub(super) mod tests {
    use aws_sdk_bedrockruntime::config::{BehaviorVersion, Region};
    use axum::{body::Body, http::StatusCode};
    use tower::ServiceExt;

    use crate::{
        auth::tests::{TOKEN, fixed_key},
        clients::bedrock::LanguageModel,
        http::router,
    };

    use super::*;

    pub(crate) fn language_model() -> LanguageModel {
        LanguageModel::new(
            aws_sdk_bedrockruntime::Client::from_conf(
                aws_sdk_bedrockruntime::Config::builder()
                    .behavior_version(BehaviorVersion::latest())
                    .region(Region::new("eu-north-1"))
                    .build(),
            ),
            "fixture-model".into(),
        )
    }

    fn access_with_token_in(header_name: &'static str) -> ConversationAccess {
        ConversationAccess {
            authorizer: fixed_key(),
            token_header: HeaderName::from_static(header_name),
        }
    }

    fn ask_equity_research() -> axum::http::request::Builder {
        axum::http::Request::post("/v1/equity-research")
            .header(header::CONTENT_TYPE, "application/json")
    }

    const PROMPT: &str = r#"{"prompt":"Test question"}"#;

    #[tokio::test]
    async fn reads_the_token_only_from_the_configured_header() {
        let app = router(
            language_model(),
            None,
            None,
            None,
            access_with_token_in("x-viewer-authorization"),
        );
        let bearer = format!("Bearer {TOKEN}");
        let in_authorization = ask_equity_research().header(header::AUTHORIZATION, &bearer);
        let in_configured = ask_equity_research()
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
    async fn marks_every_reply_as_data() {
        let app = router(
            language_model(),
            None,
            None,
            None,
            access_with_token_in("authorization"),
        );
        let health = axum::http::Request::get("/healthz").body(Body::empty());
        let unauthorized = ask_equity_research().body(Body::from(PROMPT));
        for request in [health.unwrap(), unauthorized.unwrap()] {
            let response = app.clone().oneshot(request).await.unwrap();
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
