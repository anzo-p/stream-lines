use crate::errors::ProcessError;
use aws_config::BehaviorVersion;
use tokio::sync::OnceCell;

static SHARED_SECRET: OnceCell<String> = OnceCell::const_new();

pub async fn read_parameter(name: &str) -> Result<String, ProcessError> {
    let config = aws_config::load_defaults(BehaviorVersion::latest()).await;
    let out = aws_sdk_ssm::Client::new(&config)
        .get_parameter()
        .name(name)
        .with_decryption(true)
        .send()
        .await
        .map_err(|e| ProcessError::AwsSdkError(format!("get_parameter failed for {name}: {e:?}")))?;

    out.parameter()
        .and_then(|parameter| parameter.value())
        .map(str::to_owned)
        .ok_or_else(|| ProcessError::AwsSdkError(format!("parameter {name} has no value")))
}

pub async fn get_internal_shared_secret() -> Result<&'static str, ProcessError> {
    SHARED_SECRET
        .get_or_try_init(|| read_parameter("/prod/internal/shared-secret"))
        .await
        .map(String::as_str)
}
