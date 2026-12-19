mod bedrock_chat;
mod error_response;
mod guards;
mod market_data_chat;
mod replies;

use std::{future::Future, io, sync::Arc};

use axum::{Router, extract::DefaultBodyLimit, http::StatusCode, middleware, routing::get};
use tokio::net::TcpListener;

pub(crate) use guards::ChatAccess;

use crate::{
    clients::{bedrock::BedrockChat, tug::MarketDataChat},
    conversation::CONVERSATION,
};

pub(crate) async fn serve(
    listener: TcpListener,
    chat: BedrockChat,
    tug: Option<MarketDataChat>,
    access: ChatAccess,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(listener, router(chat, tug, access))
        .with_graceful_shutdown(shutdown)
        .await
}

fn router(chat: BedrockChat, tug: Option<MarketDataChat>, access: ChatAccess) -> Router {
    let api = bedrock_chat::router(chat)
        .merge(market_data_chat::router(tug))
        .route_layer(middleware::from_fn_with_state(
            Arc::new(access),
            guards::require_chat_access,
        ));
    api.layer(DefaultBodyLimit::max(CONVERSATION.max_request_bytes()))
        .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
        .layer(middleware::from_fn(guards::add_security_headers))
}
