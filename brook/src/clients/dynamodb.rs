use std::{
    collections::HashMap,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use anyhow::Context;
use aws_sdk_dynamodb::{
    Client,
    config::timeout::TimeoutConfig,
    error::{ProvideErrorMetadata, SdkError},
    operation::{delete_item::DeleteItemError, put_item::PutItemError},
    types::{AttributeValue, ReturnValuesOnConditionCheckFailure},
};
use serde::{Serialize, de::DeserializeOwned};
use tracing::error;
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    config::CONVERSATION_SETTINGS,
    conversation::{Conversation, ConversationSummary, KEPT_AFTER_LAST_SAVE},
    fingerprints::Fingerprints,
    shared_answer::SharedAnswer,
};

const PATIENCE: Duration = Duration::from_secs(10);
const CONVERSATION_FORMAT: &str = "1";
/// Answers shared before Brook checked that it had recorded every message have format 1. Brook
/// no longer serves them.
const SHARED_ANSWER_FORMAT: &str = "2";

type Item = HashMap<String, AttributeValue>;

#[derive(Clone)]
pub(crate) struct ConversationStore {
    client: Client,
    table: String,
}

/// Each shared answer under its ID, with the user who shared it.
#[derive(Clone)]
pub(crate) struct SharedAnswerStore {
    client: Client,
    table: String,
}

#[derive(Debug)]
pub(crate) enum StoreError {
    NotFound,
    Outdated,
    NotYours,
    TooLong,
    Failed,
}

/// A conversation as saved, with the fingerprints of the messages in it that Brook recorded.
pub(crate) struct SavedConversation {
    pub(crate) conversation: Conversation,
    pub(crate) fingerprints: Fingerprints,
}

impl ConversationStore {
    pub(crate) fn new(aws: &aws_config::SdkConfig, table: String) -> Self {
        Self {
            client: client(aws),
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
                let conversation: Conversation = read(item, CONVERSATION_FORMAT)?;
                found.push((expires_at, conversation.into_summary()));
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
        Ok(self.get_with_fingerprints(user, id).await?.conversation)
    }

    pub(crate) async fn get_with_fingerprints(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
    ) -> Result<SavedConversation, StoreError> {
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
        let fingerprints = match item.get("fingerprints") {
            Some(fingerprints) => parsed("fingerprints", fingerprints.as_s().ok())?,
            None => Fingerprints::default(),
        };
        Ok(SavedConversation {
            conversation: read(&item, CONVERSATION_FORMAT)?,
            fingerprints,
        })
    }

    /// Saves over the version that the caller last got, and returns the new version.
    pub(crate) async fn save(
        &self,
        user: &AuthenticatedUser,
        mut conversation: Conversation,
        fingerprints: &Fingerprints,
    ) -> Result<u64, StoreError> {
        let replaced_version = conversation.version;
        conversation.version = replaced_version.saturating_add(1);
        let content = json(&conversation)?;
        let fingerprints = if fingerprints.is_empty() {
            None
        } else {
            Some(json(fingerprints)?)
        };
        let bytes = content.len() + fingerprints.as_ref().map_or(0, String::len);
        if bytes > CONVERSATION_SETTINGS.saved_conversation.max_bytes {
            return Err(StoreError::TooLong);
        }
        let now = now();
        let mut item = key(user, conversation.id);
        item.extend(stored(content, CONVERSATION_FORMAT, now));
        item.insert("version".to_owned(), number(conversation.version));
        if let Some(fingerprints) = fingerprints {
            item.insert("fingerprints".to_owned(), AttributeValue::S(fingerprints));
        }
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

impl SharedAnswerStore {
    pub(crate) fn new(aws: &aws_config::SdkConfig, table: String) -> Self {
        Self {
            client: client(aws),
            table,
        }
    }

    /// Shares the answer under its ID, for KEPT_AFTER_LAST_SAVE from now.
    pub(crate) async fn put(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
        shared: &SharedAnswer,
    ) -> Result<(), StoreError> {
        let mut item = shared_answer_key(id);
        item.extend(stored(json(shared)?, SHARED_ANSWER_FORMAT, now()));
        item.insert("userId".to_owned(), AttributeValue::S(user.subject.clone()));
        let put = self
            .client
            .put_item()
            .table_name(&self.table)
            .set_item(Some(item))
            .condition_expression(NOT_SHARED_BY_ANOTHER)
            .expression_attribute_values(":user", AttributeValue::S(user.subject.clone()));
        match put.send().await {
            Ok(_) => Ok(()),
            Err(error) => Err(match error.as_service_error() {
                Some(PutItemError::ConditionalCheckFailedException(_)) => StoreError::NotYours,
                _ => failed("share", &error),
            }),
        }
    }

    /// The subject of the user who shared it, and what they shared.
    pub(crate) async fn get(&self, id: Uuid) -> Result<Option<(String, SharedAnswer)>, StoreError> {
        let found = self
            .client
            .get_item()
            .table_name(&self.table)
            .consistent_read(true)
            .set_key(Some(shared_answer_key(id)))
            .send()
            .await
            .map_err(|error| failed("read a shared answer", &error))?;
        let Some(item) = found
            .item
            .filter(|item| !has_expired(item) && format(item) == Some(SHARED_ANSWER_FORMAT))
        else {
            return Ok(None);
        };
        let sharer = item.get("userId").and_then(|user| user.as_s().ok());
        let Some(sharer) = sharer else {
            error!("a shared answer has no userId");
            return Err(StoreError::Failed);
        };
        Ok(Some((sharer.clone(), read(&item, SHARED_ANSWER_FORMAT)?)))
    }

    pub(crate) async fn delete(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
    ) -> Result<(), StoreError> {
        let delete = self
            .client
            .delete_item()
            .table_name(&self.table)
            .set_key(Some(shared_answer_key(id)))
            .condition_expression(NOT_SHARED_BY_ANOTHER)
            .expression_attribute_values(":user", AttributeValue::S(user.subject.clone()));
        match delete.send().await {
            Ok(_) => Ok(()),
            Err(error) => Err(match error.as_service_error() {
                Some(DeleteItemError::ConditionalCheckFailedException(_)) => StoreError::NotYours,
                _ => failed("stop sharing", &error),
            }),
        }
    }
}

const NOT_SHARED_BY_ANOTHER: &str = "attribute_not_exists(sharedAnswerId) OR userId = :user";

fn client(aws: &aws_config::SdkConfig) -> Client {
    let config = aws_sdk_dynamodb::config::Builder::from(aws)
        .timeout_config(TimeoutConfig::builder().operation_timeout(PATIENCE).build())
        .build();
    Client::from_conf(config)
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

fn shared_answer_key(id: Uuid) -> Item {
    HashMap::from([(
        "sharedAnswerId".to_owned(),
        AttributeValue::S(id.to_string()),
    )])
}

fn json(value: &impl Serialize) -> Result<String, StoreError> {
    serde_json::to_string(value).map_err(|error| {
        error!(%error, "could not encode an item");
        StoreError::Failed
    })
}

/// The attributes that keep content in its format, until KEPT_AFTER_LAST_SAVE from now.
fn stored(content: String, format: &str, now: u64) -> Item {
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
        auth::tests::user, clients::tests::aws_answered_by, conversation::tests::with_version,
    };

    use super::*;

    const CONVERSATIONS: &str = "conversations";
    const SHARED_ANSWERS: &str = "shared-answers";

    /// The table, and the item's partition key and sort key in it.
    type TableKey = (String, String, String);

    /// Keeps the items of both tables by their key, and applies the conditions that Brook sends.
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

        /// Saves a conversation as if Brook had recorded every message in it.
        pub(crate) async fn record(&self, subject: &str, conversation: Value) {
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
                match table {
                    CONVERSATIONS => (table.into(), part("userId"), part("conversationId")),
                    SHARED_ANSWERS => (table.into(), part("sharedAnswerId"), String::new()),
                    other => panic!("Brook has no table {other}"),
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
                        .filter(|((of, owner, _), item)| of == table && owner == user && live(item))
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

    #[tokio::test]
    async fn counts_the_fingerprints_toward_the_size_of_a_saved_conversation() {
        let store = DynamoDbFixture::default().store();
        let with_answer_of = |bytes: usize| -> Conversation {
            let mut conversation = with_version(0);
            conversation["messages"][3]["text"] = json!("x".repeat(bytes));
            serde_json::from_value(conversation).unwrap()
        };
        let fingerprints = Fingerprints::of_every_message(&with_answer_of(0));
        let saved_bytes = |conversation: &Conversation| {
            let mut saved = conversation.clone();
            saved.version += 1;
            json(&saved).unwrap().len() + json(&fingerprints).unwrap().len()
        };
        let max_bytes = CONVERSATION_SETTINGS.saved_conversation.max_bytes;
        let room = max_bytes - saved_bytes(&with_answer_of(0));

        let too_long = store
            .save(
                &user("test-subject"),
                with_answer_of(room + 1),
                &fingerprints,
            )
            .await;
        assert!(matches!(too_long, Err(StoreError::TooLong)));
        let longest = store
            .save(&user("test-subject"), with_answer_of(room), &fingerprints)
            .await;
        assert_eq!(longest.unwrap(), 1);
    }
}
