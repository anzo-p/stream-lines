//! The users who sign in to Bridge, as Cognito knows them.

use std::time::Duration;

use aws_sdk_cognitoidentityprovider::{
    Client, config::timeout::TimeoutConfig, error::ProvideErrorMetadata,
};
use tracing::{error, warn};

use crate::auth::AuthenticatedUser;

const PATIENCE: Duration = Duration::from_secs(5);

#[derive(Clone)]
pub(crate) struct UserDirectory {
    client: Client,
    user_pool_id: String,
}

#[derive(Debug, PartialEq)]
pub(crate) enum DirectoryError {
    LookupFailed,
    EmailNotVerified,
}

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

    pub(crate) async fn verified_email(
        &self,
        user: &AuthenticatedUser,
    ) -> Result<String, DirectoryError> {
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
                DirectoryError::LookupFailed
            })?;
        let attribute = |name: &str| {
            found
                .user_attributes()
                .iter()
                .find(|attribute| attribute.name() == name)
                .and_then(|attribute| attribute.value())
        };
        let email = attribute("email").ok_or_else(|| {
            error!(user = user.subject.as_str(), "the user has no email");
            DirectoryError::LookupFailed
        })?;
        if attribute("email_verified") != Some("true") {
            warn!(
                user = user.subject.as_str(),
                "the user's email is not verified"
            );
            return Err(DirectoryError::EmailNotVerified);
        }
        Ok(email.to_owned())
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use std::collections::{HashMap, HashSet};

    use serde_json::{Value, json};

    use crate::{auth::tests::user, clients::tests::aws_answered_by};

    use super::*;

    /// Cognito with these users, by their subject and email, all verified unless told otherwise.
    #[derive(Clone)]
    pub(crate) struct CognitoFixture {
        emails: HashMap<String, String>,
        unverified: HashSet<String>,
    }

    impl CognitoFixture {
        pub(crate) fn with_users<const N: usize>(users: [(&str, &str); N]) -> Self {
            let emails = users.map(|(subject, email)| (subject.to_owned(), email.to_owned()));
            Self {
                emails: HashMap::from(emails),
                unverified: HashSet::new(),
            }
        }

        pub(crate) fn with_unverified_email(mut self, subject: &str) -> Self {
            self.unverified.insert(subject.to_owned());
            self
        }

        pub(crate) fn directory(&self) -> UserDirectory {
            let fixture = self.clone();
            let aws = aws_answered_by(move |operation, request| fixture.reply(operation, request));
            UserDirectory::new(&aws, "eu-north-1_fixture".into())
        }

        fn reply(&self, operation: &str, request: &Value) -> (u16, Value) {
            assert_eq!(operation, "AdminGetUser", "Brook has no permission for it");
            assert_eq!(request["UserPoolId"], "eu-north-1_fixture");
            let subject = request["Username"].as_str().unwrap();
            let verified = !self.unverified.contains(subject);
            match self.emails.get(subject) {
                Some(email) => (
                    200,
                    json!({
                        "Username": subject,
                        "UserAttributes": [
                            {"Name": "sub", "Value": subject},
                            {"Name": "email", "Value": email},
                            {"Name": "email_verified", "Value": verified.to_string()},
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

    #[tokio::test]
    async fn finds_the_verified_email_of_a_user_by_the_subject_of_the_token() {
        let directory = CognitoFixture::with_users([
            ("test-subject", "sharer@example.com"),
            ("another-test-subject", "changed@example.com"),
        ])
        .with_unverified_email("another-test-subject")
        .directory();

        assert_eq!(
            directory.verified_email(&user("test-subject")).await,
            Ok("sharer@example.com".to_owned())
        );
        assert_eq!(
            directory
                .verified_email(&user("another-test-subject"))
                .await,
            Err(DirectoryError::EmailNotVerified)
        );
        assert_eq!(
            directory.verified_email(&user("unknown-subject")).await,
            Err(DirectoryError::LookupFailed)
        );
    }
}
