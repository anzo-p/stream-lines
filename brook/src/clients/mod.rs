pub(crate) mod bedrock;
pub(crate) mod cognito;
pub(crate) mod dynamodb;
pub(crate) mod tug;

#[cfg(test)]
pub(crate) mod tests {
    use std::fmt;

    use aws_config::{BehaviorVersion, Region, SdkConfig};
    use aws_sdk_dynamodb::config::{Credentials, SharedCredentialsProvider};
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::Value;

    /// AWS as `reply` answers it, with a status and JSON for each operation and its JSON request.
    pub(crate) fn aws_answered_by(
        reply: impl Fn(&str, &Value) -> (u16, Value) + Send + Sync + 'static,
    ) -> SdkConfig {
        let connector = SharedHttpConnector::new(JsonFixture(reply));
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
            .http_client(http_client_fn(move |_, _| connector.clone()))
            .build()
    }

    struct JsonFixture<F>(F);

    impl<F> fmt::Debug for JsonFixture<F> {
        fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            formatter.write_str("JsonFixture")
        }
    }

    impl<F: Fn(&str, &Value) -> (u16, Value) + Send + Sync> HttpConnector for JsonFixture<F> {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let operation = match request.headers().get("x-amz-target") {
                Some(target) => target.rsplit('.').next().unwrap(),
                // Bedrock names the operation last in the path, as in /model/{id}/converse.
                None => request.uri().rsplit('/').next().unwrap(),
            };
            let body = serde_json::from_slice(request.body().bytes().unwrap()).unwrap();
            let (status, reply) = (self.0)(operation, &body);
            HttpConnectorFuture::ready(Ok(HttpResponse::new(
                status.try_into().unwrap(),
                reply.to_string().into(),
            )))
        }
    }
}
