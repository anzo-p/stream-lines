mod app_error;
mod auth;
mod clients;
mod conversation;
mod http;

use std::{
    env, fs,
    io::{IsTerminal, stdout},
    net::SocketAddr,
    sync::Arc,
};

use anyhow::{Context, Result, anyhow, ensure};
use aws_config::SdkConfig;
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
        .with_ansi(stdout().is_terminal())
        .init();

    let jwt_key = jwt_public_key()?;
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
    let tug = match tug_runtime(&aws)? {
        Some(runtime) => {
            // The SDK drops a stream after a few silent seconds, but a model call takes longer.
            // InsightsChat has its own deadline.
            let config = aws_sdk_bedrockagentcore::config::Builder::from(&aws)
                .stalled_stream_protection(StalledStreamProtectionConfig::disabled())
                .build();
            Some(clients::tug::InsightsChat::new(
                aws_sdk_bedrockagentcore::Client::from_conf(config),
                runtime,
                tug_session_key(&aws).await?,
            ))
        }
        None => None,
    };
    let origin_token = origin_token(&aws).await?;
    let tug_configured = tug.is_some();
    let listener = TcpListener::bind(address)
        .await
        .context("bind Brook listener")?;
    info!(
        address = %listener.local_addr()?,
        region = %region.as_ref(),
        tug_configured,
        origin_token_required = origin_token.is_some(),
        "Brook listening"
    );
    http::serve(
        listener,
        chat,
        tug,
        authorizer,
        origin_token,
        shutdown_signal(),
    )
    .await?;
    Ok(())
}

/// BROOK_JWT_PUBLIC_KEY holds the PEM, BROOK_JWT_PUBLIC_KEY_FILE names a file holding it.
fn jwt_public_key() -> Result<Vec<u8>> {
    if let Some(pem) = optional_env("BROOK_JWT_PUBLIC_KEY")? {
        return Ok(pem.into_bytes());
    }
    let path = env::var_os("BROOK_JWT_PUBLIC_KEY_FILE")
        .context("set BROOK_JWT_PUBLIC_KEY or BROOK_JWT_PUBLIC_KEY_FILE")?;
    fs::read(path).context("read BROOK_JWT_PUBLIC_KEY_FILE")
}

/// TUG_RUNTIME_ARN names Tug. TUG_RUNTIME_ARN_PARAMETER names a Parameter Store parameter
/// holding the ARN, for a Tug that gets a new one on every deploy.
fn tug_runtime(aws: &SdkConfig) -> Result<Option<clients::tug::TugRuntime>> {
    if let Some(runtime_arn) = optional_env("TUG_RUNTIME_ARN")? {
        return Ok(Some(clients::tug::TugRuntime::Fixed(runtime_arn.into())));
    }
    Ok(optional_env("TUG_RUNTIME_ARN_PARAMETER")?
        .map(|name| clients::tug::TugRuntime::from_parameter(aws_sdk_ssm::Client::new(aws), name)))
}

/// Keys Tug session IDs. Every running Brook needs the same key, or a follow-up question
/// starts a new Tug session. Without one, Brook makes a key of its own.
async fn tug_session_key(aws: &SdkConfig) -> Result<hmac::Key> {
    let hex_key = if let Some(key) = optional_env("BROOK_TUG_SESSION_KEY")? {
        key
    } else if let Some(secret_id) = optional_env("BROOK_TUG_SESSION_KEY_SECRET")? {
        secret_text(aws, &secret_id).await?
    } else {
        return hmac::Key::generate(hmac::HMAC_SHA256, &SystemRandom::new())
            .context("generate Brook's Tug session key");
    };
    let mut key = [0; 32];
    hex::decode_to_slice(hex_key.trim(), &mut key)
        .map_err(|_| anyhow!("the Tug session key must be 32 bytes encoded as hex"))?;
    Ok(hmac::Key::new(hmac::HMAC_SHA256, &key))
}

/// The token that CloudFront adds to each request, so that Brook refuses calls that bypass it.
/// Required on Lambda, where Brook is public. Optional elsewhere, such as on your computer.
async fn origin_token(aws: &SdkConfig) -> Result<Option<String>> {
    let on_lambda = env::var_os("AWS_LAMBDA_FUNCTION_NAME").is_some();
    let Some(secret_id) = optional_env("BROOK_ORIGIN_TOKEN_SECRET")? else {
        ensure!(!on_lambda, "set BROOK_ORIGIN_TOKEN_SECRET on Lambda");
        return Ok(None);
    };
    let token = secret_text(aws, &secret_id).await?;
    ensure!(
        token.len() >= 32,
        "the origin token must be at least 32 characters"
    );
    Ok(Some(token))
}

/// Errors name the secret, never its value.
async fn secret_text(aws: &SdkConfig, secret_id: &str) -> Result<String> {
    aws_sdk_secretsmanager::Client::new(aws)
        .get_secret_value()
        .secret_id(secret_id)
        .send()
        .await
        .with_context(|| format!("read the secret {secret_id}"))?
        .secret_string()
        .map(str::to_owned)
        .with_context(|| format!("the secret {secret_id} has no text"))
}

/// A nonempty value, or None when the variable is not set.
fn optional_env(name: &str) -> Result<Option<String>> {
    match env::var(name) {
        Ok(value) => {
            ensure!(!value.trim().is_empty(), "{name} must be nonempty");
            Ok(Some(value))
        }
        Err(env::VarError::NotPresent) => Ok(None),
        Err(error) => Err(error).with_context(|| format!("read {name}")),
    }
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
