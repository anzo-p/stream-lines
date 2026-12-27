mod answer_recorder;
#[cfg(test)]
mod api_contract;
mod app_error;
mod auth;
mod clients;
mod config;
mod conversation;
mod fingerprints;
mod http;
mod reply_stream;
mod shared_answer;

use std::io::{IsTerminal, stdout};

use anyhow::{Context, Result};
use aws_sdk_bedrockagentcore::config::StalledStreamProtectionConfig;
use tokio::net::TcpListener;
use tracing::info;
use tracing_subscriber::EnvFilter;

use crate::{
    auth::Authorizer,
    clients::{
        bedrock::LanguageModel,
        cognito::UserDirectory,
        dynamodb::{ConversationStore, SharedAnswerStore},
        tug::EquityResearchAgent,
    },
    config::{CONVERSATION_SETTINGS, Config},
    http::{ConversationAccess, Sharing},
};

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_ansi(stdout().is_terminal())
        .init();

    let aws = aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
    let config = Config::read(&aws).await?;

    let tokens = config.tokens;
    let authorizer = match tokens.local_public_key {
        Some(key) => Authorizer::with_key(&key, &tokens.issuer, tokens.client_id, tokens.scope)
            .context("load Brook's RSA verification key")?,
        None => {
            Authorizer::with_published_keys(&tokens.issuer, tokens.client_id, tokens.scope).await?
        }
    };
    let access = ConversationAccess {
        authorizer,
        token_header: tokens.request_header,
    };
    let language_model = LanguageModel::new(
        aws_sdk_bedrockruntime::Client::new(&aws),
        CONVERSATION_SETTINGS.language_model.model_id.clone(),
    );
    let equity_research_agent = config.tug.map(|tug| {
        // The SDK drops a stream after a few silent seconds, but a model call takes longer.
        // EquityResearchAgent has its own deadline.
        let agentcore = aws_sdk_bedrockagentcore::config::Builder::from(&aws)
            .stalled_stream_protection(StalledStreamProtectionConfig::disabled())
            .build();
        EquityResearchAgent::new(
            aws_sdk_bedrockagentcore::Client::from_conf(agentcore),
            tug.runtime,
            tug.session_key,
            tug.preferences_memory_id,
        )
    });

    let conversations = config
        .conversations_table
        .map(|table| ConversationStore::new(&aws, table));
    let sharing = config
        .sharing
        .zip(conversations.clone())
        .map(|(settings, conversations)| Sharing {
            conversations,
            shared_answers: SharedAnswerStore::new(&aws, settings.shared_answers_table),
            users: UserDirectory::new(&aws, settings.user_pool_id),
        });

    let listener = TcpListener::bind(config.listen_address)
        .await
        .context("bind Brook listener")?;
    info!(
        address = %listener.local_addr()?,
        region = %config.region,
        tug_configured = equity_research_agent.is_some(),
        conversations_configured = conversations.is_some(),
        sharing_configured = sharing.is_some(),
        "Brook listening"
    );
    http::serve(
        listener,
        language_model,
        equity_research_agent,
        conversations,
        sharing,
        access,
        shutdown_signal(),
    )
    .await?;
    Ok(())
}

async fn shutdown_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        let mut terminate = signal(SignalKind::terminate()).expect("install SIGTERM handler");
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {},
            _ = terminate.recv() => {},
        }
    }
    #[cfg(not(unix))]
    let _ = tokio::signal::ctrl_c().await;
}
