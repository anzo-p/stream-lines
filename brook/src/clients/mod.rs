pub(crate) mod bedrock;
pub(crate) mod cognito;
pub(crate) mod dynamodb;
pub(crate) mod tug;

#[cfg(test)]
pub(crate) mod tests {
    use aws_config::{BehaviorVersion, Region, SdkConfig};
    use aws_sdk_dynamodb::config::{Credentials, SharedCredentialsProvider};
    use aws_smithy_runtime_api::client::http::{
        HttpConnector, SharedHttpConnector, http_client_fn,
    };

    /// AWS as a fixture answers it, to give to the clients of AWS services.
    pub(crate) fn aws_answered_by(fixture: impl HttpConnector + Clone + 'static) -> SdkConfig {
        SdkConfig::builder()
            .behavior_version(BehaviorVersion::latest())
            .region(Region::new("eu-north-1"))
            .credentials_provider(SharedCredentialsProvider::new(Credentials::new(
                "fixture-key",
                "fixture-secret",
                None,
                None,
                "test",
            )))
            .http_client(http_client_fn(move |_, _| {
                SharedHttpConnector::new(fixture.clone())
            }))
            .build()
    }
}
