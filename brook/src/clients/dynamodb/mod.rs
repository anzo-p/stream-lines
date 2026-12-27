mod conversations;
mod shared_answers;

use std::{
    collections::HashMap,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use anyhow::Context;
use aws_sdk_dynamodb::{
    Client,
    config::timeout::TimeoutConfig,
    error::{ProvideErrorMetadata, SdkError},
    types::AttributeValue,
};
use serde::{Serialize, de::DeserializeOwned};
use tracing::error;

use crate::domain::conversation::KEPT_AFTER_LAST_SAVE;

pub(crate) use self::conversations::{ConversationStore, SavedConversation};
pub(crate) use self::shared_answers::{SharedAnswerStore, StoredSharedAnswer};

const PATIENCE: Duration = Duration::from_secs(10);

type Item = HashMap<String, AttributeValue>;

#[derive(Debug)]
pub(crate) enum StoreError {
    NotFound,
    Outdated,
    NotYours,
    TooLong,
    Failed,
}

fn client(aws: &aws_config::SdkConfig) -> Client {
    let config = aws_sdk_dynamodb::config::Builder::from(aws)
        .timeout_config(TimeoutConfig::builder().operation_timeout(PATIENCE).build())
        .build();
    Client::from_conf(config)
}

fn json(value: &impl Serialize) -> Result<String, StoreError> {
    serde_json::to_string(value).map_err(|error| {
        error!(%error, "could not encode an item");
        StoreError::Failed
    })
}

fn content_attributes(content: String, format: &str, now: u64) -> Item {
    HashMap::from([
        (
            "expiresAt".to_owned(),
            number(now + KEPT_AFTER_LAST_SAVE.as_secs()),
        ),
        ("format".to_owned(), AttributeValue::N(format.to_owned())),
        ("content".to_owned(), AttributeValue::S(content)),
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

fn format(item: &Item) -> Option<&str> {
    item.get("format")?.as_n().ok().map(String::as_str)
}

fn read<T: DeserializeOwned>(item: &Item, expected_format: &str) -> Result<T, StoreError> {
    let content = item
        .get("content")
        .filter(|_| format(item) == Some(expected_format));
    parsed("content", content.and_then(|content| content.as_s().ok()))
}

fn parsed<T: DeserializeOwned>(attribute: &str, json: Option<&String>) -> Result<T, StoreError> {
    let value = json
        .context("missing, not text, or in another format")
        .and_then(|json| serde_json::from_str(json).context("not as the protocol describes"));
    value.map_err(|error| {
        error!(
            attribute,
            error = format!("{error:#}"),
            "could not read a saved item"
        );
        StoreError::Failed
    })
}

fn failed<E: ProvideErrorMetadata>(action: &str, error: &SdkError<E>) -> StoreError {
    error!(
        action,
        code = error.code().unwrap_or("none"),
        %error,
        "DynamoDB failed"
    );
    StoreError::Failed
}

#[cfg(test)]
pub(crate) mod tests {
    use std::sync::{Arc, Mutex};

    use serde_json::{Value, json};

    use crate::{
        auth::tests::user,
        clients::tests::aws_answered_by,
        domain::{conversation::Conversation, fingerprints::Fingerprints},
    };

    use super::{shared_answers::NOT_SHARED_BY_ANOTHER, *};

    const CONVERSATIONS: &str = "conversations";
    const SHARED_ANSWERS: &str = "shared-answers";

    #[derive(Clone, PartialEq, Eq, Hash)]
    struct TableKey {
        table: String,
        partition_key: String,
        sort_key: String,
    }

    #[derive(Clone, Default)]
    pub(crate) struct DynamoDbFixture(Arc<Mutex<HashMap<TableKey, Value>>>);

    impl DynamoDbFixture {
        pub(crate) fn store(&self) -> ConversationStore {
            ConversationStore::new(&self.aws(), CONVERSATIONS.into())
        }

        pub(crate) fn shared_answers(&self) -> SharedAnswerStore {
            SharedAnswerStore::new(&self.aws(), SHARED_ANSWERS.into())
        }

        fn aws(&self) -> aws_config::SdkConfig {
            let fixture = self.clone();
            aws_answered_by(move |operation, request| fixture.reply(operation, request))
        }

        pub(crate) async fn record_all(&self, subject: &str, conversation: Value) {
            self.record_all_but(subject, conversation, &[]).await;
        }

        pub(crate) async fn record_all_but(
            &self,
            subject: &str,
            conversation: Value,
            written_by_bridge: &[&Value],
        ) {
            let conversation: Conversation = serde_json::from_value(conversation).unwrap();
            let mut fingerprints = Fingerprints::default();
            for message in conversation.messages() {
                if !written_by_bridge.contains(&&json!(message.id())) {
                    fingerprints.add(conversation.id, message);
                }
            }
            self.store()
                .save(&user(subject), conversation, &fingerprints)
                .await
                .unwrap();
        }

        pub(crate) async fn saved_with_fingerprints(
            &self,
            subject: &str,
            id: &Value,
        ) -> SavedConversation {
            let id = id.as_str().unwrap().parse().unwrap();
            let saved = self.store().get_with_fingerprints(&user(subject), id).await;
            saved.unwrap()
        }

        pub(crate) fn set_everywhere(&self, attribute: &str, value: Value) {
            for item in self.0.lock().unwrap().values_mut() {
                item[attribute] = value.clone();
            }
        }

        fn reply(&self, operation: &str, request: &Value) -> (u16, Value) {
            let mut items = self.0.lock().unwrap();
            let table = request["TableName"].as_str().unwrap();
            let key = |item: &Value| {
                let part = |name: &str| item[name]["S"].as_str().unwrap().to_owned();
                let (partition_key, sort_key) = match table {
                    CONVERSATIONS => (part("userId"), part("conversationId")),
                    SHARED_ANSWERS => (part("sharedAnswerId"), String::new()),
                    other => panic!("Brook has no table {other}"),
                };
                TableKey {
                    table: table.into(),
                    partition_key,
                    sort_key,
                }
            };
            let values = &request["ExpressionAttributeValues"];
            let number =
                |value: &Value| -> u64 { value["N"].as_str().unwrap_or("0").parse().unwrap() };
            let live = |item: &Value| number(&item["expiresAt"]) > number(&values[":now"]);
            let allowed = |existing: Option<&Value>| match request["ConditionExpression"].as_str() {
                None => true,
                Some("attribute_not_exists(conversationId) OR expiresAt <= :now") => {
                    !existing.is_some_and(live)
                }
                Some("#version = :replaced AND expiresAt > :now") => {
                    existing.is_some_and(|old| live(old) && old["version"] == values[":replaced"])
                }
                Some(NOT_SHARED_BY_ANOTHER) => {
                    existing.is_none_or(|old| old["userId"] == values[":user"])
                }
                Some(other) => panic!("the fixture knows no condition {other}"),
            };
            let refusal = |existing: Option<&Value>| {
                let mut refusal = json!({
                    "__type": "com.amazonaws.dynamodb.v20120810#ConditionalCheckFailedException",
                    "message": "The conditional request failed",
                });
                if let Some(old) = existing {
                    refusal["Item"] = old.clone();
                }
                (400, refusal)
            };
            match operation {
                "GetItem" => {
                    let found = items.get(&key(&request["Key"]));
                    (200, found.map_or(json!({}), |item| json!({"Item": item})))
                }
                "DeleteItem" => {
                    let key = key(&request["Key"]);
                    if !allowed(items.get(&key)) {
                        return refusal(items.get(&key));
                    }
                    items.remove(&key);
                    (200, json!({}))
                }
                "Query" => {
                    let user = values[":user"]["S"].as_str().unwrap();
                    let found: Vec<_> = items
                        .iter()
                        .filter(|(key, item)| {
                            key.table == table && key.partition_key == user && live(item)
                        })
                        .map(|(_, item)| item)
                        .collect();
                    (200, json!({"Items": found, "Count": found.len()}))
                }
                "PutItem" => {
                    let item = &request["Item"];
                    let existing = items.get(&key(item));
                    if !allowed(existing) {
                        return refusal(existing);
                    }
                    items.insert(key(item), item.clone());
                    (200, json!({}))
                }
                other => panic!("Brook has no permission for {other}"),
            }
        }
    }
}
