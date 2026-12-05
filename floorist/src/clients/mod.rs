pub mod glue;
pub mod influx;
pub mod s3;

use anyhow::{Context, Result};
use aws_config::{BehaviorVersion, SdkConfig};

pub(crate) async fn load_aws_config() -> Result<SdkConfig> {
    let config = aws_config::load_defaults(BehaviorVersion::latest()).await;
    config
        .region()
        .context("set AWS_REGION or configure an AWS profile region")?;
    Ok(config)
}
