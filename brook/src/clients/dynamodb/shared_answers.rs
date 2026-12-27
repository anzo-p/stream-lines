use std::collections::HashMap;

use aws_sdk_dynamodb::{
    Client,
    operation::{delete_item::DeleteItemError, put_item::PutItemError},
    types::AttributeValue,
};
use tracing::error;
use uuid::Uuid;

use crate::{auth::AuthenticatedUser, domain::shared_answer::SharedAnswer};

use super::{
    Item, StoreError, client, content_attributes, failed, format, has_expired, json, now, read,
};

/// Format 1 is from before Brook recorded what it shares, and is no longer served.
const SHARED_ANSWER_FORMAT: &str = "2";
pub(super) const NOT_SHARED_BY_ANOTHER: &str =
    "attribute_not_exists(sharedAnswerId) OR userId = :user";

#[derive(Clone)]
pub(crate) struct SharedAnswerStore {
    client: Client,
    table: String,
}

pub(crate) struct StoredSharedAnswer {
    pub(crate) sharer_subject: String,
    pub(crate) shared: SharedAnswer,
}

impl SharedAnswerStore {
    pub(crate) fn new(aws: &aws_config::SdkConfig, table: String) -> Self {
        Self {
            client: client(aws),
            table,
        }
    }

    pub(crate) async fn put(
        &self,
        user: &AuthenticatedUser,
        id: Uuid,
        shared: &SharedAnswer,
    ) -> Result<(), StoreError> {
        let mut item = shared_answer_key(id);
        item.extend(content_attributes(
            json(shared)?,
            SHARED_ANSWER_FORMAT,
            now(),
        ));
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

    pub(crate) async fn get(&self, id: Uuid) -> Result<Option<StoredSharedAnswer>, StoreError> {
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
        let sharer_subject = item.get("userId").and_then(|user| user.as_s().ok());
        let Some(sharer_subject) = sharer_subject else {
            error!("a shared answer has no userId");
            return Err(StoreError::Failed);
        };
        Ok(Some(StoredSharedAnswer {
            sharer_subject: sharer_subject.clone(),
            shared: read(&item, SHARED_ANSWER_FORMAT)?,
        }))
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

fn shared_answer_key(id: Uuid) -> Item {
    HashMap::from([(
        "sharedAnswerId".to_owned(),
        AttributeValue::S(id.to_string()),
    )])
}
