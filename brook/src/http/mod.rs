mod bedrock_chat;
mod error_response;
mod guards;
mod market_data_chat;

use std::{future::Future, io, sync::Arc};

use axum::{Router, extract::DefaultBodyLimit, http::StatusCode, middleware, routing::get};
use tokio::net::TcpListener;

use crate::{
    auth::Authorizer,
    clients::{bedrock::BedrockChat, tug::MarketDataChat},
    config::OriginToken,
    conversation::CONVERSATION,
};

pub(crate) async fn serve(
    listener: TcpListener,
    chat: BedrockChat,
    tug: Option<MarketDataChat>,
    authorizer: Arc<Authorizer>,
    origin_token: Option<OriginToken>,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(listener, router(chat, tug, authorizer, origin_token))
        .with_graceful_shutdown(shutdown)
        .await
}

fn router(
    chat: BedrockChat,
    tug: Option<MarketDataChat>,
    authorizer: Arc<Authorizer>,
    origin_token: Option<OriginToken>,
) -> Router {
    let api = bedrock_chat::router(chat)
        .merge(market_data_chat::router(tug))
        .route_layer(middleware::from_fn_with_state(
            authorizer,
            guards::require_chat_access,
        ));
    // The last layer runs first: a call that bypasses CloudFront is refused before its token is read.
    let api = match origin_token {
        Some(token) => api.route_layer(middleware::from_fn_with_state(
            Arc::new(token),
            guards::require_origin_token,
        )),
        None => api,
    };
    api.layer(DefaultBodyLimit::max(CONVERSATION.max_request_bytes()))
        .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
        .layer(middleware::from_fn(guards::add_security_headers))
}
