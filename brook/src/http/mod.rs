mod conversations;
mod equity_research;
mod error_response;
mod guards;
mod language_model;
mod reply_stream;

use std::{future::Future, io, sync::Arc};

use axum::{Router, extract::DefaultBodyLimit, http::StatusCode, middleware, routing::get};
use tokio::net::TcpListener;

pub(crate) use guards::ConversationAccess;

use crate::{
    clients::{bedrock::LanguageModel, dynamodb::ConversationStore, tug::EquityResearchAgent},
    config::CONVERSATION_SETTINGS,
};

pub(crate) async fn serve(
    listener: TcpListener,
    language_model: LanguageModel,
    equity_research_agent: Option<EquityResearchAgent>,
    conversations: Option<ConversationStore>,
    access: ConversationAccess,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(
        listener,
        router(language_model, equity_research_agent, conversations, access),
    )
    .with_graceful_shutdown(shutdown)
    .await
}

fn router(
    language_model: LanguageModel,
    equity_research_agent: Option<EquityResearchAgent>,
    conversations: Option<ConversationStore>,
    access: ConversationAccess,
) -> Router {
    let api = language_model::router(language_model, conversations.clone())
        .merge(equity_research::router(
            equity_research_agent,
            conversations.clone(),
        ))
        .merge(conversations::router(conversations))
        .route_layer(middleware::from_fn_with_state(
            Arc::new(access),
            guards::require_conversation_access,
        ));
    api.layer(DefaultBodyLimit::max(
        CONVERSATION_SETTINGS.max_request_bytes(),
    ))
    .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
    .layer(middleware::from_fn(guards::add_security_headers))
}
