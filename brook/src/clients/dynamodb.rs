use std::{
    collections::HashMap,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, ensure};
use aws_sdk_dynamodb::{
    Client,
    config::timeout::TimeoutConfig,
    error::{ProvideErrorMetadata, SdkError},
    operation::put_item::PutItemError,
    types::{AttributeValue, ReturnValuesOnConditionCheckFailure},
};
use tracing::error;
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    conversation::{Conversation, ConversationSummary, KEPT_AFTER_LAST_SAVE},
};

const PATIENCE: Duration = Duration::from_secs(10);
const CONTENT_FORMAT: &str = "1";

type Item = HashMap<String, AttributeValue>;

#[derive(Clone)]
pub(crate) struct ConversationStore {
    client: Client,
    table: String,
}

#[derive(Debug)]
pub(crate) enum StoreError {
    NotFound,
    Outdated,
    Failed,
}

impl ConversationStore {
    pub(crate) fn new(aws: &aws_config::SdkConfig, table: String) -> Self {
        let config = aws_sdk_dynamodb::config::Builder::from(aws)
            .timeout_config(TimeoutConfig::builder().operation_timeout(PATIENCE).build())
            .build();
        Self {
            client: Client::from_conf(config),
            table,
        }
    }

    /// Newest first.
    pub(crate) async fn list(
        &self,
        user: &AuthenticatedUser,
    ) -> Result<Vec<ConversationSummary>, StoreError> {
        let mut pages = self
            .client
            .query()
            .table_name(&self.table)
            .consistent_read(true)
            .key_condition_expression("userId = :user")
            .filter_expression("expiresAt > :now")
            .expression_attribute_values(":user", AttributeValue::S(user.subject.clone()))
            .expression_attribute_values(":now", number(now()))
            .into_paginator()
            .send();
        let mut found = Vec::new();
        while let Some(page) = pages.next().await {
            for item in page.map_err(|error| failed("list", &error))?.items() {
                let expires_at = expiry(item).unwrap_or_default();
                found.push((expires_at, read(item)?.into_summary()));
            }
        }
        found.sort_by_key(|(expires_at, _)| std::cmp::Reverse(*expires_at));
        Ok(found.into_iter().map(|(_, summary)| summary).collect())
    }

    pub(crate) async fn get(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
    ) -> Result<Conversation, StoreError> {
        let found = self
            .client
            .get_item()
            .table_name(&self.table)
            .consistent_read(true)
            .set_key(Some(key(user, id)))
            .send()
            .await
            .map_err(|error| failed("get", &error))?;
        let item = found
            .item
            .filter(|item| !has_expired(item))
            .ok_or(StoreError::NotFound)?;
        read(&item)
    }

    /// Saves over the version that the caller last got, and returns the new version.
    pub(crate) async fn save(
        &self,
        user: &AuthenticatedUser,
        mut conversation: Conversation,
    ) -> Result<u64, StoreError> {
        let replaced_version = conversation.version;
        conversation.version = replaced_version.saturating_add(1);
        let content = serde_json::to_string(&conversation).map_err(|error| {
            error!(%error, "could not encode a conversation");
            StoreError::Failed
        })?;
        let now = now();
        let mut item = key(user, conversation.id);
        item.extend([
            ("version".to_owned(), number(conversation.version)),
            (
                "expiresAt".to_owned(),
                number(now + KEPT_AFTER_LAST_SAVE.as_secs()),
            ),
            (
                "format".to_owned(),
                AttributeValue::N(CONTENT_FORMAT.to_owned()),
            ),
            ("content".to_owned(), AttributeValue::S(content)),
        ]);
        let put = self
            .client
            .put_item()
            .table_name(&self.table)
            .set_item(Some(item))
            .expression_attribute_values(":now", number(now))
            .return_values_on_condition_check_failure(ReturnValuesOnConditionCheckFailure::AllOld);
        let put = if replaced_version == 0 {
            put.condition_expression("attribute_not_exists(conversationId) OR expiresAt <= :now")
        } else {
            put.condition_expression("#version = :replaced AND expiresAt > :now")
                .expression_attribute_names("#version", "version")
                .expression_attribute_values(":replaced", number(replaced_version))
        };
        match put.send().await {
            Ok(_) => Ok(conversation.version),
            Err(error) => Err(match error.as_service_error() {
                Some(PutItemError::ConditionalCheckFailedException(refused)) => {
                    match refused.item() {
                        Some(item) if !has_expired(item) => StoreError::Outdated,
                        _ => StoreError::NotFound,
                    }
                }
                _ => failed("save", &error),
            }),
        }
    }

    pub(crate) async fn delete(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
    ) -> Result<(), StoreError> {
        self.client
            .delete_item()
            .table_name(&self.table)
            .set_key(Some(key(user, id)))
            .send()
            .await
            .map_err(|error| failed("delete", &error))?;
        Ok(())
    }
}

fn key(user: &AuthenticatedUser, id: Uuid) -> Item {
    HashMap::from([
        ("userId".to_owned(), AttributeValue::S(user.subject.clone())),
        (
            "conversationId".to_owned(),
            AttributeValue::S(id.to_string()),
        ),
    ])
}

fn number(value: u64) -> AttributeValue {
    AttributeValue::N(value.to_string())
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("the clock is past 1970")
        .as_secs()
}

fn expiry(item: &Item) -> Option<u64> {
    item.get("expiresAt")?.as_n().ok()?.parse().ok()
}

/// DynamoDB can delete an expired item days late.
fn has_expired(item: &Item) -> bool {
    expiry(item).is_none_or(|expires_at| expires_at <= now())
}

fn read(item: &Item) -> Result<Conversation, StoreError> {
    decode(item).map_err(|error| {
        error!(
            error = format!("{error:#}"),
            "could not read a saved conversation"
        );
        StoreError::Failed
    })
}

fn decode(item: &Item) -> anyhow::Result<Conversation> {
    let format = item.get("format").and_then(|format| format.as_n().ok());
    ensure!(
        format.is_some_and(|format| format == CONTENT_FORMAT),
        "unknown format {format:?}"
    );
    let content = item
        .get("content")
        .and_then(|content| content.as_s().ok())
        .context("no content")?;
    serde_json::from_str(content).context("the content does not match the protocol")
}

fn failed<E: ProvideErrorMetadata>(action: &str, error: &SdkError<E>) -> StoreError {
    error!(
        action,
        code = error.code().unwrap_or("none"),
        %error,
        "the conversation store failed"
    );
    StoreError::Failed
}

#[cfg(test)]
pub(crate) mod tests {
    use std::sync::{Arc, Mutex};

    use aws_config::{BehaviorVersion, Region, SdkConfig};
    use aws_sdk_dynamodb::config::{Credentials, SharedCredentialsProvider};
    use aws_smithy_runtime_api::client::{
        http::{HttpConnector, HttpConnectorFuture, SharedHttpConnector, http_client_fn},
        orchestrator::{HttpRequest, HttpResponse},
    };
    use serde_json::{Value, json};

    use super::*;

    /// Keeps items by their key, and applies the conditions that Brook sends.
    #[derive(Clone, Debug, Default)]
    pub(crate) struct DynamoDbFixture(Arc<Mutex<HashMap<(String, String), Value>>>);

    impl DynamoDbFixture {
        pub(crate) fn store(&self) -> ConversationStore {
            let connector = self.clone();
            let aws = SdkConfig::builder()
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
                    SharedHttpConnector::new(connector.clone())
                }))
                .build();
            ConversationStore::new(&aws, "conversations".into())
        }

        pub(crate) fn set_everywhere(&self, attribute: &str, value: Value) {
            for item in self.0.lock().unwrap().values_mut() {
                item[attribute] = value.clone();
            }
        }

        fn reply(&self, operation: &str, request: &Value) -> (u16, Value) {
            let mut items = self.0.lock().unwrap();
            let key = |item: &Value| {
                let part = |name: &str| item[name]["S"].as_str().unwrap().to_owned();
                (part("userId"), part("conversationId"))
            };
            let values = &request["ExpressionAttributeValues"];
            let number =
                |value: &Value| -> u64 { value["N"].as_str().unwrap_or("0").parse().unwrap() };
            let live = |item: &Value| number(&item["expiresAt"]) > number(&values[":now"]);
            match operation {
                "GetItem" => {
                    let found = items.get(&key(&request["Key"]));
                    (200, found.map_or(json!({}), |item| json!({"Item": item})))
                }
                "DeleteItem" => {
                    items.remove(&key(&request["Key"]));
                    (200, json!({}))
                }
                "Query" => {
                    let user = values[":user"]["S"].as_str().unwrap();
                    let found: Vec<_> = items
                        .iter()
                        .filter(|((owner, _), item)| owner == user && live(item))
                        .map(|(_, item)| item)
                        .collect();
                    (200, json!({"Items": found, "Count": found.len()}))
                }
                "PutItem" => {
                    let item = &request["Item"];
                    let existing = items.get(&key(item));
                    let allowed = match values.get(":replaced") {
                        None => !existing.is_some_and(live),
                        Some(replaced) => {
                            existing.is_some_and(|old| live(old) && old["version"] == *replaced)
                        }
                    };
                    if !allowed {
                        let mut refusal = json!({
                            "__type": "com.amazonaws.dynamodb.v20120810#ConditionalCheckFailedException",
                            "message": "The conditional request failed",
                        });
                        if let Some(old) = existing {
                            refusal["Item"] = old.clone();
                        }
                        return (400, refusal);
                    }
                    items.insert(key(item), item.clone());
                    (200, json!({}))
                }
                other => panic!("Brook has no permission for {other}"),
            }
        }
    }

    impl HttpConnector for DynamoDbFixture {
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
}
