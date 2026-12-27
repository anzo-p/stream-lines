use std::{
    sync::{Arc, Mutex, PoisonError},
    time::Duration,
};

use aws_config::SdkConfig;
use tokio::time::Instant;

use super::TugError;
use crate::config::TugRuntimeArn;

const RUNTIME_ARN_MAX_AGE: Duration = Duration::from_secs(60);

#[derive(Clone)]
pub enum TugRuntime {
    Fixed(Arc<str>),
    Parameter(Arc<RuntimeParameter>),
}

pub struct RuntimeParameter {
    client: aws_sdk_ssm::Client,
    name: String,
    last_read: Mutex<Option<(Arc<str>, Instant)>>,
}

impl TugRuntime {
    pub(crate) fn new(arn: TugRuntimeArn, aws: &SdkConfig) -> Self {
        match arn {
            TugRuntimeArn::Fixed(arn) => Self::Fixed(arn.into()),
            TugRuntimeArn::InParameter(name) => {
                Self::from_parameter(aws_sdk_ssm::Client::new(aws), name)
            }
        }
    }

    pub(super) fn from_parameter(client: aws_sdk_ssm::Client, name: String) -> Self {
        Self::Parameter(Arc::new(RuntimeParameter {
            client,
            name,
            last_read: Mutex::new(None),
        }))
    }

    pub(super) async fn arn(&self) -> Result<Arc<str>, TugError> {
        let parameter = match self {
            Self::Fixed(arn) => return Ok(arn.clone()),
            Self::Parameter(parameter) => parameter,
        };
        let last_read = parameter
            .last_read
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        if let Some((arn, read_at)) = last_read
            && read_at.elapsed() < RUNTIME_ARN_MAX_AGE
        {
            return Ok(arn);
        }
        let output = parameter
            .client
            .get_parameter()
            .name(&parameter.name)
            .send()
            .await
            .map_err(|error| {
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_parameter_not_found())
                {
                    TugError::Offline
                } else {
                    TugError::InvocationFailed("runtime_parameter".to_owned())
                }
            })?;
        let arn: Arc<str> = output
            .parameter()
            .and_then(|parameter| parameter.value())
            .filter(|arn| !arn.trim().is_empty())
            .ok_or(TugError::Offline)?
            .into();
        *parameter
            .last_read
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some((arn.clone(), Instant::now()));
        Ok(arn)
    }

    pub(super) fn forget_arn(&self) {
        if let Self::Parameter(parameter) = self {
            *parameter
                .last_read
                .lock()
                .unwrap_or_else(PoisonError::into_inner) = None;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use aws_sdk_bedrockagentcore::primitives::SdkBody;
    use aws_sdk_ssm::config::{BehaviorVersion, Credentials, Region};
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::json;

    const RUNTIME_ARN: &str = "arn:aws:bedrock-agentcore:eu-north-1:123456789012:runtime/tug-1";

    #[derive(Clone, Debug, Default)]
    struct ParameterStoreFixture {
        reads: Arc<Mutex<usize>>,
        parameter_exists: bool,
    }

    impl HttpConnector for ParameterStoreFixture {
        fn call(&self, _request: HttpRequest) -> HttpConnectorFuture {
            *self.reads.lock().unwrap() += 1;
            let (status, body) = if self.parameter_exists {
                (
                    200,
                    json!({"Parameter": {"Name": "/tug", "Type": "String", "Value": RUNTIME_ARN}}),
                )
            } else {
                (
                    400,
                    json!({"__type": "ParameterNotFound", "message": "missing"}),
                )
            };
            let mut response =
                HttpResponse::new(status.try_into().unwrap(), SdkBody::from(body.to_string()));
            response
                .headers_mut()
                .insert("content-type", "application/x-amz-json-1.1");
            HttpConnectorFuture::ready(Ok(response))
        }
    }

    fn runtime_in(fixture: &ParameterStoreFixture) -> TugRuntime {
        let connector = fixture.clone();
        let client = aws_sdk_ssm::Client::from_conf(
            aws_sdk_ssm::Config::builder()
                .behavior_version(BehaviorVersion::latest())
                .region(Region::new("eu-north-1"))
                .credentials_provider(Credentials::new("key", "secret", None, None, "test"))
                .http_client(http_client_fn(move |_, _| {
                    SharedHttpConnector::new(connector.clone())
                }))
                .build(),
        );
        TugRuntime::from_parameter(client, "/tug".to_owned())
    }

    #[tokio::test]
    async fn reads_the_runtime_arn_again_only_when_it_is_old_or_forgotten() {
        let fixture = ParameterStoreFixture {
            parameter_exists: true,
            ..Default::default()
        };
        let runtime = runtime_in(&fixture);
        for _ in 0..2 {
            assert_eq!(runtime.arn().await.ok().as_deref(), Some(RUNTIME_ARN));
        }
        assert_eq!(*fixture.reads.lock().unwrap(), 1);
        runtime.forget_arn();
        assert_eq!(runtime.arn().await.ok().as_deref(), Some(RUNTIME_ARN));
        assert_eq!(*fixture.reads.lock().unwrap(), 2);
    }

    #[tokio::test]
    async fn tug_is_offline_while_its_parameter_is_missing() {
        let runtime = runtime_in(&ParameterStoreFixture::default());
        assert!(matches!(runtime.arn().await, Err(TugError::Offline)));
    }
}
