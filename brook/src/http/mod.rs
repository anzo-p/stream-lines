mod bedrock_chat;
mod conversations;
mod error_response;
mod guards;
mod market_data_chat;
mod replies;

use std::{future::Future, io, sync::Arc};

use axum::{Router, extract::DefaultBodyLimit, http::StatusCode, middleware, routing::get};
use tokio::net::TcpListener;

pub(crate) use guards::ChatAccess;

use crate::{
    clients::{bedrock::BedrockChat, dynamodb::ConversationStore, tug::MarketDataChat},
    config::CONVERSATION_SETTINGS,
};

pub(crate) async fn serve(
    listener: TcpListener,
    chat: BedrockChat,
    tug: Option<MarketDataChat>,
    conversations: Option<ConversationStore>,
    access: ChatAccess,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(listener, router(chat, tug, conversations, access))
        .with_graceful_shutdown(shutdown)
        .await
}

fn router(
    chat: BedrockChat,
    tug: Option<MarketDataChat>,
    conversations: Option<ConversationStore>,
    access: ChatAccess,
) -> Router {
    let api = bedrock_chat::router(chat, conversations.clone())
        .merge(market_data_chat::router(tug, conversations.clone()))
        .merge(conversations::router(conversations))
        .route_layer(middleware::from_fn_with_state(
            Arc::new(access),
            guards::require_chat_access,
        ));
    api.layer(DefaultBodyLimit::max(
        CONVERSATION_SETTINGS.max_request_bytes(),
    ))
    .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
    .layer(middleware::from_fn(guards::add_security_headers))
}
