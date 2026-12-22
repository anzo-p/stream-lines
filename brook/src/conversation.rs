use std::{collections::HashMap, time::Duration};

use serde::{Deserialize, Serialize};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};
use uuid::Uuid;

use crate::config::CONVERSATION_SETTINGS;

pub(crate) const KEPT_AFTER_LAST_SAVE: Duration = Duration::from_secs(90 * 24 * 60 * 60);
const STOPPED_BY_USER: &str = "stopped";

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Conversation {
    pub(crate) id: Uuid,
    pub(crate) version: u64,
    title: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    shared_by: Option<String>,
    updated_at: String,
    shown_message_id: Uuid,
    messages: Vec<Message>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "kebab-case")]
pub(crate) enum Mode {
    LanguageModel,
    EquityResearch,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Message {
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
    #[serde(skip_serializing_if = "Option::is_none")]
    answered_at: Option<String>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Role {
    User,
    Assistant,
}

/// A question or an answer, as one of the messages that a model reads.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Turn {
    pub(crate) role: Role,
    pub(crate) content: String,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct MessageFailure {
    pub(crate) code: String,
    pub(crate) message: String,
}

/// Where Brook saves the answer to a question.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct AnswerIds {
    pub(crate) conversation_id: Uuid,
    pub(crate) question_id: Uuid,
    pub(crate) answer_id: Uuid,
}

#[derive(Clone)]
pub(crate) struct Answer {
    id: Uuid,
    pub(crate) text: String,
    pub(crate) progress: Vec<String>,
    pub(crate) failure: Option<MessageFailure>,
}

impl Answer {
    pub(crate) fn new(id: Uuid) -> Self {
        Self {
            id,
            text: String::new(),
            progress: Vec::new(),
            failure: None,
        }
    }
}

#[derive(Debug, PartialEq)]
pub(crate) enum AddedAnswer {
    Added,
    AlreadyAnswered,
    NoQuestion,
    TooLong,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ConversationSummary {
    id: Uuid,
    version: u64,
    title: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    shared_by: Option<String>,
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
            let is_answer = message.role == Role::Assistant;
            match &message.answered_at {
                Some(time) if is_answer => {
                    if OffsetDateTime::parse(time, &Rfc3339).is_err() {
                        return Err(
                            "answeredAt must be a date and time, such as 2026-12-20T12:30:00Z",
                        );
                    }
                }
                None if !is_answer => {}
                _ => return Err("Each answer needs answeredAt, and no question can have it"),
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

    pub(crate) fn add_answer(&mut self, question_id: Uuid, answer: Answer) -> AddedAnswer {
        let is_question =
            |message: &Message| message.id == question_id && matches!(message.role, Role::User);
        if !self.messages.iter().any(is_question) {
            return AddedAnswer::NoQuestion;
        }
        let already_answered = self.messages.iter().any(|message| {
            message.parent_id == Some(question_id)
                && message
                    .failure
                    .as_ref()
                    .is_none_or(|failure| failure.code == STOPPED_BY_USER)
        });
        if already_answered {
            return AddedAnswer::AlreadyAnswered;
        }
        if self.shown_message_id == question_id {
            self.shown_message_id = answer.id;
        }
        let now = OffsetDateTime::now_utc()
            .replace_nanosecond(0)
            .expect("zero nanoseconds are valid")
            .format(&Rfc3339)
            .expect("the current time has an RFC 3339 form");
        self.updated_at = now.clone();
        let message = Message {
            id: answer.id,
            parent_id: Some(question_id),
            role: Role::Assistant,
            text: answer.text,
            progress: answer.progress,
            failure: answer.failure,
            answered_at: Some(now),
        };
        match self.messages.iter_mut().find(|old| old.id == message.id) {
            Some(failed_answer) => *failed_answer = message,
            None => self.messages.push(message),
        }
        let bytes = serde_json::to_vec(self).map_or(usize::MAX, |json| json.len());
        if bytes > CONVERSATION_SETTINGS.saved_conversation.max_bytes {
            return AddedAnswer::TooLong;
        }
        AddedAnswer::Added
    }

    pub(crate) fn into_summary(self) -> ConversationSummary {
        ConversationSummary {
            id: self.id,
            version: self.version,
            title: self.title,
            mode: self.mode,
            shared_by: self.shared_by,
            updated_at: self.updated_at,
        }
    }

    pub(crate) fn mode(&self) -> Mode {
        self.mode
    }

    pub(crate) fn equity_research_model(&self) -> Option<&str> {
        self.equity_research_model.as_deref()
    }

    /// The answer and its question, if the answer has text and did not fail. The question comes
    /// without its parent, as a first question.
    pub(crate) fn finished_answer(&self, answer_id: Uuid) -> Option<(Message, Message)> {
        let answer = self.messages.iter().find(|message| {
            message.id == answer_id
                && message.role == Role::Assistant
                && message.failure.is_none()
                && !message.text.is_empty()
        })?;
        let question = self
            .messages
            .iter()
            .find(|message| Some(message.id) == answer.parent_id)?;
        let first_question = Message {
            parent_id: None,
            ..question.clone()
        };
        Some((first_question, answer.clone()))
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use serde_json::{Value, json};

    use crate::api_contract;

    use super::*;

    pub(crate) fn example() -> Value {
        api_contract::example("Conversation")
    }

    /// Bridge first saves a conversation at version 0.
    pub(crate) fn with_version(version: u64) -> Value {
        let mut conversation = example();
        conversation["version"] = json!(version);
        conversation
    }

    fn check(conversation: Value) -> Result<(), String> {
        serde_json::from_value::<Conversation>(conversation)
            .map_err(|error| error.to_string())?
            .validate()
            .map_err(str::to_owned)
    }

    #[test]
    fn keeps_every_field_of_the_protocols_examples() {
        let examples = api_contract::schema("Conversation")["examples"].take();
        for example in examples.as_array().unwrap() {
            let conversation: Conversation = serde_json::from_value(example.clone()).unwrap();
            assert_eq!(conversation.validate(), Ok(()));
            assert_eq!(&serde_json::to_value(&conversation).unwrap(), example);
        }
    }

    #[test]
    fn requires_the_fields_that_the_protocol_requires() {
        for field in api_contract::schema("Conversation")["required"]
            .as_array()
            .unwrap()
        {
            let mut conversation = example();
            let fields = conversation.as_object_mut().unwrap();
            fields.remove(field.as_str().unwrap()).unwrap();
            assert!(check(conversation).is_err(), "{field}");
        }
        for field in api_contract::schema("Message")["required"]
            .as_array()
            .unwrap()
        {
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
            serde_json::from_value(api_contract::schema("ConversationSummary")["required"].take())
                .unwrap();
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
            ("/messages/3/answeredAt", json!("yesterday")),
            ("/mode", json!("other")),
        ] {
            let mut conversation = example();
            *conversation.pointer_mut(pointer).unwrap() = value;
            assert!(check(conversation).is_err(), "{pointer}");
        }
    }

    #[test]
    fn picks_out_a_finished_answer_with_its_question_as_a_first_one() {
        let shared = api_contract::example("SharedAnswer");
        let mut conversation = example();
        conversation["messages"][2]["parentId"] = conversation["messages"][1]["id"].clone();
        let conversation: Conversation = serde_json::from_value(conversation).unwrap();
        let id = |message: &Value| message["id"].as_str().unwrap().parse().unwrap();

        let (question, answer) = conversation.finished_answer(id(&shared["answer"])).unwrap();
        assert_eq!(serde_json::to_value(question).unwrap(), shared["question"]);
        assert_eq!(serde_json::to_value(answer).unwrap(), shared["answer"]);
        let failed = &example()["messages"][1];
        let question = &example()["messages"][0];
        for not_finished in [failed, question] {
            assert!(conversation.finished_answer(id(not_finished)).is_none());
        }
    }

    #[test]
    fn requires_answered_at_on_answers_only() {
        let mut unanswered_time = example();
        let answer = unanswered_time["messages"][3].as_object_mut().unwrap();
        answer.remove("answeredAt").unwrap();
        assert!(check(unanswered_time).is_err());

        let mut question_with_time = example();
        let question = question_with_time["messages"][0].as_object_mut().unwrap();
        question.insert("answeredAt".into(), json!("2026-12-20T12:30:00Z"));
        assert!(check(question_with_time).is_err());
    }

    #[test]
    fn adds_an_answer_only_where_one_is_missing_or_failed() {
        let answer_ids: AnswerIds =
            serde_json::from_value(api_contract::example("AnswerIds")).unwrap();
        let answered_with = |answer: Option<Value>| -> Conversation {
            let mut conversation = example();
            let messages = conversation["messages"].as_array_mut().unwrap();
            let mut old = messages.pop().unwrap();
            if let Some(failure) = answer {
                old["failure"] = failure;
                messages.push(old);
            } else {
                conversation["shownMessageId"] = messages.last().unwrap()["id"].clone();
            }
            serde_json::from_value(conversation).unwrap()
        };
        let failure = |code: &str| json!({"code": code, "message": "detail"});
        let mut answer = Answer::new(answer_ids.answer_id);
        answer.text = "Saved by Brook".into();

        for old in [None, Some(failure("network"))] {
            let mut conversation = answered_with(old);
            let added = conversation.add_answer(answer_ids.question_id, answer.clone());
            assert_eq!(added, AddedAnswer::Added);
            assert_eq!(conversation.validate(), Ok(()));
            assert_eq!(conversation.messages.len(), 4);
            assert_eq!(conversation.messages[3].text, "Saved by Brook");
            assert_eq!(conversation.shown_message_id, answer_ids.answer_id);
        }

        let mut stopped = answered_with(Some(failure(STOPPED_BY_USER)));
        assert_eq!(
            stopped.add_answer(answer_ids.question_id, answer.clone()),
            AddedAnswer::AlreadyAnswered
        );
        let mut other = answered_with(None);
        assert_eq!(
            other.add_answer(answer_ids.conversation_id, answer.clone()),
            AddedAnswer::NoQuestion
        );
        answer.text = "x".repeat(CONVERSATION_SETTINGS.saved_conversation.max_bytes);
        assert_eq!(
            other.add_answer(answer_ids.question_id, answer),
            AddedAnswer::TooLong
        );
    }
}
