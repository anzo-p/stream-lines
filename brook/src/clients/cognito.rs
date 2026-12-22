//! The users who sign in to Bridge, as Cognito knows them.

use std::time::Duration;

use aws_sdk_cognitoidentityprovider::{
    Client, config::timeout::TimeoutConfig, error::ProvideErrorMetadata,
};
use tracing::error;

use crate::auth::AuthenticatedUser;

const PATIENCE: Duration = Duration::from_secs(5);

#[derive(Clone)]
pub(crate) struct UserDirectory {
    client: Client,
    user_pool_id: String,
}

#[derive(Debug)]
pub(crate) struct DirectoryError;

impl UserDirectory {
    pub(crate) fn new(aws: &aws_config::SdkConfig, user_pool_id: String) -> Self {
        let config = aws_sdk_cognitoidentityprovider::config::Builder::from(aws)
            .timeout_config(TimeoutConfig::builder().operation_timeout(PATIENCE).build())
            .build();
        Self {
            client: Client::from_conf(config),
            user_pool_id,
        }
    }

    pub(crate) async fn email(&self, user: &AuthenticatedUser) -> Result<String, DirectoryError> {
        let found = self
            .client
            .admin_get_user()
            .user_pool_id(&self.user_pool_id)
            .username(&user.subject)
            .send()
            .await
            .map_err(|error| {
                error!(
                    code = error.code().unwrap_or("none"),
                    %error,
                    "could not look up a user"
                );
                DirectoryError
            })?;
        let email = found
            .user_attributes()
            .iter()
            .find(|attribute| attribute.name() == "email")
            .and_then(|attribute| attribute.value());
        email.map(str::to_owned).ok_or_else(|| {
            error!(user = user.subject.as_str(), "the user has no email");
            DirectoryError
        })
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use std::collections::HashMap;

    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::{Value, json};

    use crate::clients::tests::aws_answered_by;

    use super::*;

    /// Cognito with these users, by their subject and email.
    #[derive(Clone, Debug)]
    pub(crate) struct CognitoFixture(HashMap<String, String>);

    impl CognitoFixture {
        pub(crate) fn with_users<const N: usize>(users: [(&str, &str); N]) -> Self {
            let emails = users.map(|(subject, email)| (subject.to_owned(), email.to_owned()));
            Self(HashMap::from(emails))
        }

        pub(crate) fn directory(&self) -> UserDirectory {
            UserDirectory::new(&aws_answered_by(self.clone()), "eu-north-1_fixture".into())
        }

        fn reply(&self, operation: &str, request: &Value) -> (u16, Value) {
            assert_eq!(operation, "AdminGetUser", "Brook has no permission for it");
            assert_eq!(request["UserPoolId"], "eu-north-1_fixture");
            let subject = request["Username"].as_str().unwrap();
            match self.0.get(subject) {
                Some(email) => (
                    200,
                    json!({
                        "Username": subject,
                        "UserAttributes": [
                            {"Name": "sub", "Value": subject},
                            {"Name": "email", "Value": email},
                        ],
                    }),
                ),
                None => (
                    400,
                    json!({"__type": "UserNotFoundException", "message": "User does not exist."}),
                ),
            }
        }
    }

    impl HttpConnector for CognitoFixture {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let target = request.headers().get("x-amz-target").unwrap();
            let operation = target.rsplit('.').next().unwrap();
            let body = serde_json::from_slice(request.body().bytes().unwrap()).unwrap();
            let (status, reply) = self.reply(operation, &body);
            HttpConnectorFuture::ready(Ok(HttpResponse::new(
                status.try_into().unwrap(),
                reply.to_string().into(),
            )))
        }
    }

    fn user(subject: &str) -> AuthenticatedUser {
        AuthenticatedUser {
            issuer: "https://brook.test".into(),
            subject: subject.into(),
        }
    }

    #[tokio::test]
    async fn finds_the_email_of_a_user_by_the_subject_of_the_token() {
        let directory =
            CognitoFixture::with_users([("test-subject", "sharer@example.com")]).directory();

        assert_eq!(
            directory.email(&user("test-subject")).await.unwrap(),
            "sharer@example.com"
        );
        assert!(directory.email(&user("unknown-subject")).await.is_err());
    }
}
