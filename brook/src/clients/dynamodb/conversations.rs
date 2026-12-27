use std::collections::HashMap;

use aws_sdk_dynamodb::{
    Client,
    operation::put_item::PutItemError,
    types::{AttributeValue, ReturnValuesOnConditionCheckFailure},
};
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    config::CONVERSATION_SETTINGS,
    domain::{
        conversation::{Conversation, ConversationSummary},
        fingerprints::Fingerprints,
    },
};

use super::{
    Item, StoreError, client, content_attributes, expiry, failed, has_expired, json, now, number,
    parsed, read,
};

const CONVERSATION_FORMAT: &str = "1";

#[derive(Clone)]
pub(crate) struct ConversationStore {
    client: Client,
    table: String,
}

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

    pub(crate) async fn list_newest_first(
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
        item.extend(content_attributes(content, CONVERSATION_FORMAT, now));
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

fn key(user: &AuthenticatedUser, id: Uuid) -> Item {
    HashMap::from([
        ("userId".to_owned(), AttributeValue::S(user.subject.clone())),
        (
            "conversationId".to_owned(),
            AttributeValue::S(id.to_string()),
        ),
    ])
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use crate::{
        auth::tests::user, clients::dynamodb::tests::DynamoDbFixture,
        domain::conversation::tests::with_version,
    };

    use super::*;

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
