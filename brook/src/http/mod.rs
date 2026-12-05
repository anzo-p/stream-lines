mod bedrock_chat;
mod error_response;
mod insights_chat;

use std::{future::Future, io, sync::Arc};

use axum::{
    Router,
    extract::{DefaultBodyLimit, Request, State},
    http::{HeaderMap, StatusCode, header},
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
const CHAT_SCOPE: &str = "brook/chat";

pub(crate) async fn serve(
    listener: TcpListener,
    chat: BedrockChat,
    tug: Option<InsightsChat>,
    authorizer: Arc<Authorizer>,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(listener, router(chat, tug, authorizer))
        .with_graceful_shutdown(shutdown)
        .await
}

fn router(chat: BedrockChat, tug: Option<InsightsChat>, authorizer: Arc<Authorizer>) -> Router {
    bedrock_chat::router(chat)
        .merge(insights_chat::router(tug))
        .route_layer(middleware::from_fn_with_state(
            authorizer,
            require_chat_access,
        ))
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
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
    request: Request,
    next: Next,
) -> Result<Response, HttpError> {
    let token = bearer_token(request.headers()).ok_or(AppError::Unauthorized)?;
    authorizer
        .authorize(token, CHAT_SCOPE)
        .map_err(AppError::from)?;
    Ok(next.run(request).await)
}
