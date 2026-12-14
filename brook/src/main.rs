mod app_error;
mod auth;
mod clients;
mod http;

use std::{env, fs, net::SocketAddr, sync::Arc};

use anyhow::{Context, Result, ensure};
use aws_lc_rs::{hmac, rand::SystemRandom};
use aws_sdk_bedrockagentcore::config::StalledStreamProtectionConfig;
use tokio::net::TcpListener;
use tracing::info;
use tracing_subscriber::EnvFilter;

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .init();

    let jwt_key_path =
        env::var_os("BROOK_JWT_PUBLIC_KEY_FILE").context("set BROOK_JWT_PUBLIC_KEY_FILE")?;
    let jwt_key = fs::read(jwt_key_path).context("read BROOK_JWT_PUBLIC_KEY_FILE")?;
    let jwt_issuer = env::var("BROOK_JWT_ISSUER").context("set BROOK_JWT_ISSUER")?;
    let jwt_audience = env::var("BROOK_JWT_AUDIENCE").context("set BROOK_JWT_AUDIENCE")?;
    let jwt_client_id = env::var("BROOK_JWT_CLIENT_ID").context("set BROOK_JWT_CLIENT_ID")?;
    ensure!(
        !jwt_issuer.trim().is_empty()
            && !jwt_audience.trim().is_empty()
            && !jwt_client_id.trim().is_empty(),
        "BROOK_JWT_ISSUER, BROOK_JWT_AUDIENCE, and BROOK_JWT_CLIENT_ID must be nonempty"
    );
    let authorizer = Arc::new(
        auth::Authorizer::new(&jwt_key, &jwt_issuer, &jwt_audience, jwt_client_id)
            .context("load Brook's RSA verification key")?,
    );

    let model_id = env::var("BROOK_MODEL_ID").context("set BROOK_MODEL_ID")?;
    ensure!(
        !model_id.trim().is_empty(),
        "BROOK_MODEL_ID must be nonempty"
    );
    let address: SocketAddr = env::var("BROOK_LISTEN_ADDR")
        .unwrap_or_else(|_| "127.0.0.1:8080".into())
        .parse()
        .context("invalid BROOK_LISTEN_ADDR")?;

    let aws = aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
    let region = aws
        .region()
        .context("set AWS_REGION or configure an AWS profile region")?;
    let chat =
        clients::bedrock::BedrockChat::new(aws_sdk_bedrockruntime::Client::new(&aws), model_id);
    let tug = match env::var("BROOK_TUG_RUNTIME_ARN") {
        Ok(runtime_arn) => {
            ensure!(
                !runtime_arn.trim().is_empty(),
                "BROOK_TUG_RUNTIME_ARN must be nonempty"
            );
            // The SDK drops a stream after a few silent seconds, but a model call takes longer.
            // InsightsChat has its own deadline.
            let config = aws_sdk_bedrockagentcore::config::Builder::from(&aws)
                .stalled_stream_protection(StalledStreamProtectionConfig::disabled())
                .build();
            Some(clients::tug::InsightsChat::new(
                aws_sdk_bedrockagentcore::Client::from_conf(config),
                runtime_arn,
                tug_session_key()?,
            ))
        }
        Err(env::VarError::NotPresent) => None,
        Err(error) => return Err(error).context("read BROOK_TUG_RUNTIME_ARN"),
    };
    let tug_configured = tug.is_some();
    let listener = TcpListener::bind(address)
        .await
        .context("bind Brook listener")?;
    info!(
        address = %listener.local_addr()?,
        region = %region.as_ref(),
        tug_configured,
        "Brook listening"
    );
    http::serve(listener, chat, tug, authorizer, shutdown_signal()).await?;
    Ok(())
}

fn tug_session_key() -> Result<hmac::Key> {
    let value = match env::var("BROOK_TUG_SESSION_KEY") {
        Ok(value) => value,
        Err(env::VarError::NotPresent) => {
            return hmac::Key::generate(hmac::HMAC_SHA256, &SystemRandom::new())
                .context("generate Brook's Tug session key");
        }
        Err(error) => return Err(error).context("read BROOK_TUG_SESSION_KEY"),
    };
    let mut key = [0; 32];
    hex::decode_to_slice(value, &mut key)
        .context("BROOK_TUG_SESSION_KEY must be 32 bytes encoded as hex")?;
    Ok(hmac::Key::new(hmac::HMAC_SHA256, &key))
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
