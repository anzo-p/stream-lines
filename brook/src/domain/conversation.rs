use std::{collections::HashMap, sync::LazyLock, time::Duration};

use serde::{Deserialize, Deserializer, Serialize};
use time::{
    OffsetDateTime, PrimitiveDateTime,
    format_description::{self, OwnedFormatItem, well_known::Rfc3339},
};
use uuid::Uuid;

use super::reply_stream::Failure;
use crate::config::{CONVERSATION_SETTINGS, failure_codes};

pub(crate) const KEPT_AFTER_LAST_SAVE: Duration = Duration::from_secs(90 * 24 * 60 * 60);

static UTC_TIME: LazyLock<OwnedFormatItem> = LazyLock::new(|| {
    format_description::parse_owned::<2>(
        "[year]-[month]-[day]T[hour]:[minute]:[second][optional [.[subsecond]]]Z",
    )
    .expect("the form of a UTC time is valid")
});

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Conversation {
    pub(crate) id: Uuid,
    pub(crate) version: u64,
    title: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_guidance: Option<Guidance>,
    #[serde(skip_serializing_if = "Option::is_none")]
    shared_by: Option<String>,
    updated_at: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    list_position: Option<serde_json::Number>,
    shown_message_id: Uuid,
    messages: Vec<Message>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "kebab-case")]
pub(crate) enum Mode {
    LanguageModel,
    EquityResearch,
}

/// How far Tug guides the choice of indicators, as the question to Tug names it.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Guidance {
    Guided,
    Exploratory,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Message {
    id: Uuid,
    #[serde(deserialize_with = "present_even_if_null")]
    parent_id: Option<Uuid>,
    role: Role,
    text: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    progress: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    failure: Option<Failure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    answered_at: Option<String>,
    // Left out when empty, so that answers from before it keep their fingerprints.
    #[serde(skip_serializing_if = "Option::is_none")]
    guidance: Option<Guidance>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Role {
    User,
    Assistant,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Turn {
    pub(crate) role: Role,
    pub(crate) content: String,
}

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
    pub(crate) failure: Option<Failure>,
    pub(crate) guidance: Option<Guidance>,
}

impl Answer {
    pub(crate) fn new(id: Uuid) -> Self {
        Self {
            id,
            text: String::new(),
            progress: Vec::new(),
            failure: None,
            guidance: None,
        }
    }
}

#[derive(Debug, PartialEq)]
pub(crate) enum AddedAnswer {
    Added,
    AlreadyAnswered,
    NoQuestion,
    IdOfAnotherMessage,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    list_position: Option<serde_json::Number>,
}

impl Conversation {
    pub(crate) fn validate(&self) -> Result<(), &'static str> {
        if self.title.trim().is_empty() {
            return Err("The conversation needs a title");
        }
        if !is_utc_time(&self.updated_at) {
            return Err(
                "updatedAt must be a UTC time with seconds from 00 to 59, such as 2026-12-20T12:30:00Z",
            );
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
                    if !is_utc_time(time) {
                        return Err(
                            "answeredAt must be a UTC time with seconds from 00 to 59, such as 2026-12-20T12:30:00Z",
                        );
                    }
                }
                None if !is_answer => {}
                _ => return Err("Each answer needs answeredAt, and no question can have it"),
            }
            if message.guidance.is_some() && !is_answer {
                return Err("Only an answer can have guidance");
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
                    .is_none_or(|failure| failure.code == failure_codes().stopped)
        });
        if already_answered {
            return AddedAnswer::AlreadyAnswered;
        }
        let failed_answer = self.messages.iter().position(|old| old.id == answer.id);
        if failed_answer.is_some_and(|index| self.messages[index].parent_id != Some(question_id)) {
            return AddedAnswer::IdOfAnotherMessage;
        }
        if self.shown_message_id == question_id {
            self.shown_message_id = answer.id;
        }
        let now = utc_time_now();
        self.updated_at = now.clone();
        let message = Message {
            id: answer.id,
            parent_id: Some(question_id),
            role: Role::Assistant,
            text: answer.text,
            progress: answer.progress,
            failure: answer.failure,
            answered_at: Some(now),
            guidance: answer.guidance,
        };
        match failed_answer {
            Some(index) => self.messages[index] = message,
            None => self.messages.push(message),
        }
        AddedAnswer::Added
    }

    pub(crate) fn copied(
        id: Uuid,
        mode: Mode,
        equity_research_model: Option<String>,
        equity_research_guidance: Option<Guidance>,
        shared_by: String,
        branch: Vec<Message>,
    ) -> Self {
        let first_question = branch.first().expect("a shared answer has its question");
        let answer = branch.last().expect("a shared answer has its answer");
        Self {
            id,
            version: 0,
            title: title_of(&first_question.text),
            mode,
            equity_research_model,
            equity_research_guidance,
            shared_by: Some(shared_by),
            updated_at: utc_time_now(),
            list_position: None,
            shown_message_id: answer.id,
            messages: branch,
        }
    }

    pub(crate) fn into_summary(self) -> ConversationSummary {
        ConversationSummary {
            id: self.id,
            version: self.version,
            title: self.title,
            mode: self.mode,
            shared_by: self.shared_by,
            updated_at: self.updated_at,
            list_position: self.list_position,
        }
    }

    pub(crate) fn mode(&self) -> Mode {
        self.mode
    }

    pub(crate) fn equity_research_model(&self) -> Option<&str> {
        self.equity_research_model.as_deref()
    }

    pub(crate) fn equity_research_guidance(&self) -> Option<Guidance> {
        self.equity_research_guidance
    }

    pub(crate) fn messages(&self) -> &[Message] {
        &self.messages
    }

    pub(crate) fn messages_mut(&mut self) -> &mut [Message] {
        &mut self.messages
    }

    pub(crate) fn message(&self, id: Uuid) -> Option<&Message> {
        self.messages.iter().find(|message| message.id == id)
    }

    pub(crate) fn branch_to(&self, message_id: Uuid) -> Option<Vec<&Message>> {
        let by_id: HashMap<Uuid, &Message> = self
            .messages
            .iter()
            .map(|message| (message.id, message))
            .collect();
        let mut branch = vec![*by_id.get(&message_id)?];
        while let Some(parent_id) = branch.last()?.parent_id {
            let parents_loop = branch.len() == self.messages.len();
            if parents_loop {
                return None;
            }
            branch.push(by_id.get(&parent_id)?);
        }
        branch.reverse();
        Some(branch)
    }

    pub(crate) fn branch_to_finished_answer(&self, answer_id: Uuid) -> Option<Vec<&Message>> {
        let branch = self.branch_to(answer_id)?;
        branch.last()?.is_finished_answer().then_some(branch)
    }
}

impl Message {
    pub(crate) fn id(&self) -> Uuid {
        self.id
    }

    pub(crate) fn role(&self) -> Role {
        self.role
    }

    pub(crate) fn text(&self) -> &str {
        &self.text
    }

    pub(crate) fn is_finished_answer(&self) -> bool {
        self.role == Role::Assistant && self.failure.is_none() && !self.text.is_empty()
    }
}

pub(crate) fn finished_pairs<'a>(questions_and_answers: &[&'a Message]) -> Vec<&'a Message> {
    questions_and_answers
        .chunks(2)
        .filter(|pair| {
            pair.last()
                .is_some_and(|answer| answer.is_finished_answer())
        })
        .flatten()
        .copied()
        .collect()
}

pub(crate) fn linked_in_order(messages: &[&Message]) -> Vec<Message> {
    let mut parent_id = None;
    messages
        .iter()
        .map(|message| {
            let linked = Message {
                parent_id,
                ..Message::clone(message)
            };
            parent_id = Some(message.id);
            linked
        })
        .collect()
}

fn present_even_if_null<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<Uuid>, D::Error> {
    Option::deserialize(deserializer)
}

fn is_utc_time(text: &str) -> bool {
    let year_has_no_sign = text.starts_with(|c: char| c.is_ascii_digit());
    year_has_no_sign && PrimitiveDateTime::parse(text, &*UTC_TIME).is_ok()
}

fn utc_time_now() -> String {
    OffsetDateTime::now_utc()
        .replace_nanosecond(0)
        .expect("zero nanoseconds are valid")
        .format(&Rfc3339)
        .expect("the current time has an RFC 3339 form")
}

fn title_of(question: &str) -> String {
    let max_words = CONVERSATION_SETTINGS.titles.max_words;
    let words: Vec<&str> = question.split_whitespace().collect();
    match words.get(..max_words) {
        Some(first_words) if words.len() > max_words => format!("{}…", first_words.join(" ")),
        _ => words.join(" "),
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
    fn makes_the_turns_of_the_protocols_test_data() {
        let test_data = api_contract::turns_test_data();
        let messages: Vec<Message> = serde_json::from_value(test_data["messages"].clone()).unwrap();
        let branch: Vec<&Message> = messages.iter().collect();

        let turns: Vec<Value> = finished_pairs(&branch)
            .into_iter()
            .map(|message| json!({"role": message.role(), "content": message.text()}))
            .collect();

        assert_eq!(json!(turns), test_data["turns"]);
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
        let example = example();
        let conversation: Conversation = serde_json::from_value(example.clone()).unwrap();
        let summary = serde_json::to_value(conversation.into_summary()).unwrap();
        let mut fields: Vec<_> = summary.as_object().unwrap().keys().cloned().collect();
        let mut in_the_example: Vec<String> =
            api_contract::schema("ConversationSummary")["properties"]
                .as_object()
                .unwrap()
                .keys()
                .filter(|field| example.get(field.as_str()).is_some())
                .cloned()
                .collect();
        fields.sort();
        in_the_example.sort();
        assert_eq!(fields, in_the_example);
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
    fn picks_out_only_the_branch_of_a_finished_answer() {
        let id = |message: &Value| message["id"].as_str().unwrap().parse().unwrap();
        let branch = |conversation: Value, answer: &Value| {
            let conversation: Conversation = serde_json::from_value(conversation).unwrap();
            assert_eq!(conversation.validate(), Ok(()));
            let branch = conversation.branch_to_finished_answer(id(answer));
            branch.map(|messages| serde_json::to_value(messages).unwrap())
        };
        let messages = example()["messages"].as_array().unwrap().clone();
        let answer = &messages[3];
        let first_question_and_its_answer = json!(&messages[2..]);

        assert_eq!(
            branch(example(), answer),
            Some(first_question_and_its_answer)
        );

        let mut follow_up = example();
        follow_up["messages"][2]["parentId"] = messages[1]["id"].clone();
        let whole_branch = follow_up["messages"].clone();
        let later_question = json!({
            "id": "9f9f9f9f-0000-4000-8000-000000000000",
            "parentId": answer["id"],
            "role": "user",
            "text": "And in December?"
        });
        follow_up["messages"]
            .as_array_mut()
            .unwrap()
            .push(later_question);
        assert_eq!(branch(follow_up, answer), Some(whole_branch));

        for not_finished in [&example()["messages"][1], &example()["messages"][0]] {
            assert_eq!(branch(example(), not_finished), None);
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
    fn keeps_the_mode_on_answers_only() {
        let mut question_with_mode = example();
        assert_eq!(question_with_mode["messages"][3]["guidance"], "exploratory");
        assert!(check(question_with_mode.clone()).is_ok());
        let question = question_with_mode["messages"][0].as_object_mut().unwrap();
        question.insert("guidance".into(), json!("guided"));
        assert_eq!(
            check(question_with_mode),
            Err("Only an answer can have guidance".to_owned())
        );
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

        let mut stopped = answered_with(Some(failure(&failure_codes().stopped)));
        assert_eq!(
            stopped.add_answer(answer_ids.question_id, answer.clone()),
            AddedAnswer::AlreadyAnswered
        );
        let mut other = answered_with(None);
        assert_eq!(
            other.add_answer(answer_ids.conversation_id, answer.clone()),
            AddedAnswer::NoQuestion
        );
        let first_question_id = other.messages[0].id;
        let mut taken_id = Answer::new(first_question_id);
        taken_id.text = answer.text;
        assert_eq!(
            other.add_answer(answer_ids.question_id, taken_id),
            AddedAnswer::IdOfAnotherMessage
        );
        assert!(other.messages[0].role == Role::User);
    }

    #[test]
    fn takes_times_only_in_utc_with_seconds_from_00_to_59() {
        let pointers = ["/updatedAt", "/messages/3/answeredAt"];
        let at = |pointer: &str, time: &str| {
            let mut conversation = example();
            *conversation.pointer_mut(pointer).unwrap() = json!(time);
            check(conversation)
        };
        for time in [
            "2026-12-20T12:30:00Z",
            "2026-12-27T14:29:07.123Z",
            "2026-12-31T23:59:59.999999999Z",
        ] {
            for pointer in pointers {
                assert_eq!(at(pointer, time), Ok(()), "{pointer} {time}");
            }
        }
        for time in [
            "2026-12-31T23:59:60Z",
            "2026-12-31T23:59:60.5Z",
            "2026-12-20T12:30:00+00:00",
            "2026-12-20T14:30:00+02:00",
            "2026-12-20T12:30:00z",
            "2026-12-20 12:30:00Z",
            "2026-12-20T12:30Z",
            "2026-12-20T12:30:00.Z",
            "2026-02-30T12:30:00Z",
            "+2026-12-20T12:30:00Z",
            "-2026-12-20T12:30:00Z",
            "2026-12-20T12:30:00Z ",
        ] {
            for pointer in pointers {
                assert!(at(pointer, time).is_err(), "{pointer} {time}");
            }
        }
    }

    #[test]
    fn titles_a_copy_with_the_first_words_of_its_first_question() {
        let messages: Vec<Message> = serde_json::from_value(example()["messages"].clone()).unwrap();
        let max_words = CONVERSATION_SETTINGS.titles.max_words;
        let many_words: Vec<String> = (1..=max_words + 1).map(|n| format!("w{n}")).collect();
        let long_question = many_words.join(" ");
        let long_title = format!("{}…", many_words[..max_words].join(" "));
        for (question, title) in [
            (
                "How did Apple do in November?",
                "How did Apple do in November?",
            ),
            ("  How did\n Apple do? ", "How did Apple do?"),
            (long_question.as_str(), long_title.as_str()),
        ] {
            let mut branch = messages[2..].to_vec();
            branch[0].text = question.to_owned();
            let copy = Conversation::copied(
                Uuid::from_u128(1),
                Mode::EquityResearch,
                None,
                None,
                "sharer@example.com".into(),
                branch,
            );
            assert_eq!(copy.title, title);
            assert_eq!(copy.validate(), Ok(()));
        }
    }
}
