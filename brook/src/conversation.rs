use std::{collections::HashMap, time::Duration};

use serde::{Deserialize, Serialize};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};
use uuid::Uuid;

pub(crate) const KEPT_AFTER_LAST_SAVE: Duration = Duration::from_secs(90 * 24 * 60 * 60);

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Conversation {
    pub(crate) id: Uuid,
    pub(crate) version: u64,
    title: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    tug_model: Option<String>,
    updated_at: String,
    shown_message_id: Uuid,
    messages: Vec<Message>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Mode {
    Chat,
    MarketData,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Message {
    id: Uuid,
    // Serde would otherwise accept a message that leaves parentId out.
    #[serde(deserialize_with = "Option::deserialize")]
    parent_id: Option<Uuid>,
    role: Role,
    text: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    progress: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    failure: Option<MessageFailure>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Role {
    User,
    Assistant,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct MessageFailure {
    code: String,
    message: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ConversationSummary {
    id: Uuid,
    version: u64,
    title: String,
    mode: Mode,
    updated_at: String,
}

impl Conversation {
    /// Checks what serde does not. Says what is wrong, for the caller.
    pub(crate) fn validate(&self) -> Result<(), &'static str> {
        if self.title.trim().is_empty() {
            return Err("The conversation needs a title");
        }
        if OffsetDateTime::parse(&self.updated_at, &Rfc3339).is_err() {
            return Err("updatedAt must be a date and time, such as 2026-12-20T12:30:00Z");
        }
        let mut roles = HashMap::new();
        for message in &self.messages {
            let parent_role = match message.parent_id {
                None => None,
                Some(parent) => Some(
                    *roles
                        .get(&parent)
                        .ok_or("Each message must come after its parent")?,
                ),
            };
            let follows_its_parent = match message.role {
                Role::User => parent_role != Some(Role::User),
                Role::Assistant => parent_role == Some(Role::User),
            };
            if !follows_its_parent {
                return Err("Questions and answers must alternate, starting with a question");
            }
            if roles.insert(message.id, message.role).is_some() {
                return Err("Each message needs an ID of its own");
            }
        }
        if !roles.contains_key(&self.shown_message_id) {
            return Err("shownMessageId must be one of the messages");
        }
        Ok(())
    }

    pub(crate) fn into_summary(self) -> ConversationSummary {
        ConversationSummary {
            id: self.id,
            version: self.version,
            title: self.title,
            mode: self.mode,
            updated_at: self.updated_at,
        }
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use serde_json::{Value, json};

    use super::*;

    pub(crate) fn schema() -> Value {
        serde_json::from_str(include_str!(
            "../../protocol/json-schema/conversation.v1.schema.json"
        ))
        .unwrap()
    }

    pub(crate) fn example() -> Value {
        schema()["examples"][0].clone()
    }

    fn check(conversation: Value) -> Result<(), String> {
        serde_json::from_value::<Conversation>(conversation)
            .map_err(|error| error.to_string())?
            .validate()
            .map_err(str::to_owned)
    }

    #[test]
    fn keeps_every_field_of_the_protocols_example() {
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        assert_eq!(conversation.validate(), Ok(()));
        assert_eq!(serde_json::to_value(&conversation).unwrap(), example());
    }

    #[test]
    fn requires_the_fields_that_the_protocol_requires() {
        let schema = schema();
        for field in schema["required"].as_array().unwrap() {
            let mut conversation = example();
            let fields = conversation.as_object_mut().unwrap();
            fields.remove(field.as_str().unwrap()).unwrap();
            assert!(check(conversation).is_err(), "{field}");
        }
        for field in schema["$defs"]["message"]["required"].as_array().unwrap() {
            let mut conversation = example();
            let message = conversation["messages"][0].as_object_mut().unwrap();
            message.remove(field.as_str().unwrap()).unwrap();
            assert!(check(conversation).is_err(), "{field} of a message");
        }
    }

    #[test]
    fn summarizes_a_conversation_as_the_protocol_does() {
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        let summary = serde_json::to_value(conversation.into_summary()).unwrap();
        let mut fields: Vec<_> = summary.as_object().unwrap().keys().cloned().collect();
        let mut required: Vec<String> =
            serde_json::from_value(schema()["$defs"]["summary"]["required"].clone()).unwrap();
        fields.sort();
        required.sort();
        assert_eq!(fields, required);
    }

    #[test]
    fn refuses_messages_that_do_not_form_a_conversation() {
        let unknown_id = "9f9f9f9f-0000-4000-8000-000000000000";
        let first_id = example()["messages"][0]["id"].clone();
        for (pointer, value) in [
            ("/messages", json!([])),
            ("/messages/1/parentId", json!(unknown_id)),
            ("/messages/1/parentId", json!(null)),
            ("/messages/2/parentId", first_id.clone()),
            ("/messages/2/id", first_id),
            ("/shownMessageId", json!(unknown_id)),
            ("/title", json!(" ")),
            ("/updatedAt", json!("yesterday")),
            ("/mode", json!("other")),
        ] {
            let mut conversation = example();
            *conversation.pointer_mut(pointer).unwrap() = value;
            assert!(check(conversation).is_err(), "{pointer}");
        }
    }
}
