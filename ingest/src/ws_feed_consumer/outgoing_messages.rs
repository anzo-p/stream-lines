use crate::config::parameter_store::read_parameter;
use crate::errors::ProcessError;
use serde::{Deserialize, Serialize};
use tokio::sync::OnceCell;

static CREDS: OnceCell<AlpacaCreds> = OnceCell::const_new();

struct AlpacaCreds {
    key: String,
    secret: String,
}

async fn get_creds() -> Result<&'static AlpacaCreds, ProcessError> {
    CREDS
        .get_or_try_init(|| async {
            Ok(AlpacaCreds {
                key: read_parameter("/prod/alpaca/api-key").await?,
                secret: read_parameter("/prod/alpaca/api-secret").await?,
            })
        })
        .await
}

#[derive(Serialize, Deserialize)]
pub struct AuthMessage {
    action: String,
    key: String,
    secret: String,
}

impl AuthMessage {
    pub async fn new() -> Result<Self, ProcessError> {
        let creds = get_creds().await?;
        Ok(Self {
            action: "auth".to_string(),
            key: creds.key.clone(),
            secret: creds.secret.clone(),
        })
    }
}

#[derive(Serialize)]
pub struct SubMessage {
    action: String,
    trades: Vec<String>,
    quotes: Vec<String>,
}

impl SubMessage {
    pub fn new(trades: &Vec<String>) -> Result<Self, ProcessError> {
        Ok(SubMessage {
            action: "subscribe".to_string(),
            trades: trades.clone(),
            quotes: trades.clone(),
        })
    }
}
