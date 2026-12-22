use std::{env, fs, net::SocketAddr};

use anyhow::{Context, Result, anyhow, bail, ensure};
use aws_config::SdkConfig;
use aws_lc_rs::{hmac, rand::SystemRandom};
use axum::http::HeaderName;

use crate::clients::tug::TugRuntime;

const DEFAULT_LISTEN_ADDRESS: &str = "127.0.0.1:8080";

pub(crate) struct Config {
    pub(crate) listen_address: SocketAddr,
    pub(crate) region: String,
    pub(crate) tokens: TokenSettings,
    pub(crate) tug: Option<TugSettings>,
    pub(crate) conversations_table: Option<String>,
    pub(crate) sharing: Option<SharingSettings>,
}

pub(crate) struct TokenSettings {
    pub(crate) request_header: HeaderName,
    pub(crate) issuer: String,
    pub(crate) client_id: String,
    pub(crate) scope: String,
    pub(crate) local_public_key: Option<Vec<u8>>,
}

pub(crate) struct SharingSettings {
    pub(crate) shared_answers_table: String,
    pub(crate) user_pool_id: String,
}

pub(crate) struct TugSettings {
    pub(crate) runtime: TugRuntime,
    pub(crate) session_key: hmac::Key,
    pub(crate) preferences_memory_id: Option<String>,
}

impl Config {
    pub(crate) async fn read(aws: &SdkConfig) -> Result<Self> {
        let on_lambda = env::var_os("AWS_LAMBDA_FUNCTION_NAME").is_some();
        let listen_address: SocketAddr = optional_env("BROOK_LISTEN_ADDR")?
            .as_deref()
            .unwrap_or(DEFAULT_LISTEN_ADDRESS)
            .parse()
            .context("invalid BROOK_LISTEN_ADDR")?;
        let region = aws
            .region()
            .context("set AWS_REGION or configure an AWS profile region")?
            .to_string();
        let tokens = TokenSettings {
            request_header: required_header_name("BROOK_JWT_REQUEST_HEADER")?,
            issuer: required_env("BROOK_JWT_ISSUER")?,
            client_id: required_env("BROOK_JWT_CLIENT_ID")?,
            scope: required_env("BROOK_JWT_SCOPE")?,
            local_public_key: local_jwt_public_key(on_lambda)?,
        };
        let tug = match tug_runtime(aws)? {
            Some(runtime) => Some(TugSettings {
                runtime,
                session_key: tug_session_key(aws, on_lambda).await?,
                preferences_memory_id: optional_env("BROOK_PREFERENCES_MEMORY_ID")?,
            }),
            None => None,
        };
        let conversations_table = optional_env("BROOK_CONVERSATIONS_TABLE")?;
        let sharing = sharing()?;
        ensure!(
            sharing.is_none() || conversations_table.is_some(),
            "to share answers, set BROOK_CONVERSATIONS_TABLE too"
        );
        Ok(Self {
            listen_address,
            region,
            tokens,
            tug,
            conversations_table,
            sharing,
        })
    }
}

fn sharing() -> Result<Option<SharingSettings>> {
    let table = optional_env("BROOK_SHARED_ANSWERS_TABLE")?;
    match (table, optional_env("BROOK_USER_POOL_ID")?) {
        (Some(shared_answers_table), Some(user_pool_id)) => Ok(Some(SharingSettings {
            shared_answers_table,
            user_pool_id,
        })),
        (None, None) => Ok(None),
        _ => bail!("to share answers, set both BROOK_SHARED_ANSWERS_TABLE and BROOK_USER_POOL_ID"),
    }
}

fn local_jwt_public_key(on_lambda: bool) -> Result<Option<Vec<u8>>> {
    let pem = optional_env("BROOK_JWT_PUBLIC_KEY")?;
    let path = optional_env("BROOK_JWT_PUBLIC_KEY_FILE")?;
    ensure!(
        !on_lambda || (pem.is_none() && path.is_none()),
        "on Lambda, Brook checks tokens with the issuer's keys: unset BROOK_JWT_PUBLIC_KEY and BROOK_JWT_PUBLIC_KEY_FILE"
    );
    if let Some(pem) = pem {
        return Ok(Some(pem.into_bytes()));
    }
    match path {
        Some(path) => Ok(Some(
            fs::read(path).context("read BROOK_JWT_PUBLIC_KEY_FILE")?,
        )),
        None => Ok(None),
    }
}

fn tug_runtime(aws: &SdkConfig) -> Result<Option<TugRuntime>> {
    if let Some(runtime_arn) = optional_env("TUG_RUNTIME_ARN")? {
        return Ok(Some(TugRuntime::Fixed(runtime_arn.into())));
    }
    Ok(optional_env("TUG_RUNTIME_ARN_PARAMETER")?
        .map(|name| TugRuntime::from_parameter(aws_sdk_ssm::Client::new(aws), name)))
}

async fn tug_session_key(aws: &SdkConfig, on_lambda: bool) -> Result<hmac::Key> {
    let plain_key = optional_env("BROOK_TUG_SESSION_KEY")?;
    let secret_id = optional_env("BROOK_TUG_SESSION_KEY_SECRET")?;
    ensure!(
        !on_lambda || (plain_key.is_none() && secret_id.is_some()),
        "on Lambda, set BROOK_TUG_SESSION_KEY_SECRET and not BROOK_TUG_SESSION_KEY"
    );
    let hex_key = match (plain_key, secret_id) {
        (Some(key), _) => key,
        (None, Some(secret_id)) => secret_text(aws, &secret_id).await?,
        (None, None) => {
            return hmac::Key::generate(hmac::HMAC_SHA256, &SystemRandom::new())
                .context("generate Brook's Tug session key");
        }
    };
    let mut key = [0; 32];
    hex::decode_to_slice(hex_key.trim(), &mut key)
        .map_err(|_| anyhow!("the Tug session key must be 32 bytes encoded as hex"))?;
    Ok(hmac::Key::new(hmac::HMAC_SHA256, &key))
}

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

fn required_env(name: &str) -> Result<String> {
    optional_env(name)?.with_context(|| format!("set {name}"))
}

fn required_header_name(name: &str) -> Result<HeaderName> {
    required_env(name)?
        .parse()
        .with_context(|| format!("{name} must be a header name"))
}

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
