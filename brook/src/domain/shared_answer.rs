//! An answer that one user shares with the others, with its question and the questions and finished
//! answers before them on their branch.

use aws_lc_rs::digest;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use super::{
    conversation::{Conversation, Guidance, Message, Mode, finished_pairs, linked_in_order},
    fingerprints::Fingerprints,
};
use crate::auth::AuthenticatedUser;

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct SharedAnswer {
    shared_by: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_guidance: Option<Guidance>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    earlier_messages: Vec<Message>,
    question: Message,
    answer: Message,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SharedAnswerView {
    pub(crate) id: Uuid,
    pub(crate) shared_by_you: bool,
    #[serde(flatten)]
    pub(crate) shared: SharedAnswer,
}

#[derive(Debug, PartialEq)]
pub(crate) enum NotShareable {
    NotAFinishedAnswerOfEquityResearch,
    NotRecordedByBrook,
}

impl SharedAnswer {
    pub(crate) fn from_recorded(
        conversation: &Conversation,
        fingerprints: &Fingerprints,
        answer_id: Uuid,
        shared_by: String,
    ) -> Result<Self, NotShareable> {
        let branch = conversation
            .branch_to_finished_answer(answer_id)
            .filter(|_| conversation.mode() == Mode::EquityResearch)
            .ok_or(NotShareable::NotAFinishedAnswerOfEquityResearch)?;
        let [before_question @ .., question, answer] = branch.as_slice() else {
            return Err(NotShareable::NotAFinishedAnswerOfEquityResearch);
        };
        let mut shared = finished_pairs(before_question);
        shared.extend([*question, *answer]);
        let recorded = |message: &&Message| fingerprints.recorded(conversation.id, message);
        if !shared.iter().all(recorded) {
            return Err(NotShareable::NotRecordedByBrook);
        }
        let mut shared = linked_in_order(&shared);
        let (Some(answer), Some(question)) = (shared.pop(), shared.pop()) else {
            return Err(NotShareable::NotAFinishedAnswerOfEquityResearch);
        };
        Ok(Self {
            shared_by,
            mode: conversation.mode(),
            equity_research_model: conversation.equity_research_model().map(str::to_owned),
            equity_research_guidance: conversation.equity_research_guidance(),
            earlier_messages: shared,
            question,
            answer,
        })
    }

    pub(crate) fn into_conversation(self, shared_answer_id: Uuid) -> Conversation {
        let mut branch = self.earlier_messages;
        branch.extend([self.question, self.answer]);
        Conversation::copied(
            shared_answer_id,
            self.mode,
            self.equity_research_model,
            self.equity_research_guidance,
            self.shared_by,
            branch,
        )
    }
}

pub(crate) fn shared_answer_id(
    user: &AuthenticatedUser,
    conversation_id: Uuid,
    answer_id: Uuid,
) -> Uuid {
    let name = format!("{}\n{conversation_id}\n{answer_id}", user.subject);
    let digest = digest::digest(&digest::SHA256, name.as_bytes());
    let mut bytes = [0; 16];
    bytes.copy_from_slice(&digest.as_ref()[..16]);
    uuid::Builder::from_custom_bytes(bytes).into_uuid()
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use crate::domain::conversation::tests::example;
    use crate::{api_contract, auth::tests::user};

    use super::*;

    fn id(message: &Value) -> Uuid {
        message["id"].as_str().unwrap().parse().unwrap()
    }

    #[test]
    fn copies_what_the_protocols_example_shows() {
        let wanted = api_contract::example("AnswerToShare");
        let shown = api_contract::example("SharedAnswer");
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        let fingerprints = Fingerprints::of_every_message(&conversation);
        let answer_id = wanted["answerId"].as_str().unwrap().parse().unwrap();
        let shared_by = shown["sharedBy"].as_str().unwrap().to_owned();

        let shared =
            SharedAnswer::from_recorded(&conversation, &fingerprints, answer_id, shared_by)
                .unwrap();
        let view = SharedAnswerView {
            id: shown["id"].as_str().unwrap().parse().unwrap(),
            shared_by_you: false,
            shared,
        };
        assert_eq!(serde_json::to_value(view).unwrap(), shown);
    }

    #[test]
    fn copies_a_follow_up_with_its_branch_only() {
        let shown = api_contract::schema("SharedAnswer")["examples"][1].take();
        let mut messages = shown["earlierMessages"].as_array().unwrap().clone();
        messages.extend([shown["question"].clone(), shown["answer"].clone()]);
        let message = |id: u128, parent: &Value, text: &str| {
            let mut message =
                json!({ "id": Uuid::from_u128(id), "parentId": parent["id"], "text": text });
            let is_answer = parent["role"] == "user";
            message["role"] = json!(if is_answer { "assistant" } else { "user" });
            if is_answer {
                message["answeredAt"] = json!("2026-12-20T12:40:00Z");
            }
            message
        };
        let edited_question = message(1, &messages[1], "And in December?");
        let its_answer = message(2, &edited_question, "Apple's shares fell 0.4% in December.");
        let later_question = message(3, &messages[3], "Why?");
        messages.extend([edited_question, its_answer, later_question]);
        let mut conversation = example();
        conversation["equityResearchModel"] = shown["equityResearchModel"].clone();
        conversation["equityResearchGuidance"] = shown["equityResearchGuidance"].clone();
        conversation["shownMessageId"] = messages[3]["id"].clone();
        conversation["messages"] = json!(messages);
        let conversation: Conversation = serde_json::from_value(conversation).unwrap();
        assert_eq!(conversation.validate(), Ok(()));
        let fingerprints = Fingerprints::of_every_message(&conversation);
        let answer_id = id(&shown["answer"]);
        let shared_by = shown["sharedBy"].as_str().unwrap().to_owned();

        let shared =
            SharedAnswer::from_recorded(&conversation, &fingerprints, answer_id, shared_by)
                .unwrap();
        let view = SharedAnswerView {
            id: shown["id"].as_str().unwrap().parse().unwrap(),
            shared_by_you: false,
            shared,
        };
        assert_eq!(serde_json::to_value(view).unwrap(), shown);
    }

    #[test]
    fn shares_only_a_branch_that_brook_recorded() {
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        let messages = conversation.messages();
        let share = |recorded: &[Message]| {
            let mut fingerprints = Fingerprints::default();
            for message in recorded {
                fingerprints.add(conversation.id, message);
            }
            let shared_by = "sharer@example.com".to_owned();
            SharedAnswer::from_recorded(&conversation, &fingerprints, messages[3].id(), shared_by)
                .map(|_| ())
        };

        assert_eq!(share(&messages[2..]), Ok(()));
        for unrecorded_branch in [&messages[3..], &messages[..2], &[]] {
            assert_eq!(
                share(unrecorded_branch),
                Err(NotShareable::NotRecordedByBrook)
            );
        }
    }

    #[test]
    fn leaves_out_failed_and_empty_answers_with_their_questions_as_tug_never_read_them() {
        let message = |id: u128, role: &str, text: &str| {
            let parent_id = (id > 1).then(|| Uuid::from_u128(id - 1));
            let mut message = json!({
                "id": Uuid::from_u128(id),
                "parentId": parent_id,
                "role": role,
                "text": text
            });
            if role == "assistant" {
                message["answeredAt"] = json!("2026-12-20T12:40:00Z");
            }
            message
        };
        let mut failed = message(4, "assistant", "");
        failed["failure"] = json!({ "code": "busy", "message": "Tug is busy" });
        let empty = message(4, "assistant", "");

        for unfinished in [failed, empty] {
            let mut conversation = example();
            conversation["shownMessageId"] = json!(Uuid::from_u128(6));
            conversation["messages"] = json!([
                message(1, "user", "How did Apple do in October?"),
                message(2, "assistant", "Apple's shares rose 1.2% in October."),
                message(3, "user", "And in November?"),
                unfinished,
                message(5, "user", "And in December?"),
                message(6, "assistant", "Apple's shares fell 0.4% in December."),
            ]);
            let conversation: Conversation = serde_json::from_value(conversation).unwrap();
            assert_eq!(conversation.validate(), Ok(()));
            let messages = conversation.messages();
            let share = |recorded: &[&Message]| {
                let mut fingerprints = Fingerprints::default();
                for message in recorded {
                    fingerprints.add(conversation.id, message);
                }
                let shared_by = "sharer@example.com".to_owned();
                SharedAnswer::from_recorded(
                    &conversation,
                    &fingerprints,
                    messages[5].id(),
                    shared_by,
                )
            };
            let recorded_by_brook = [&messages[0], &messages[1], &messages[4], &messages[5]];

            let shared = share(&recorded_by_brook).unwrap();

            let shown = serde_json::to_value(&shared).unwrap();
            let earlier: Vec<&Value> = shown["earlierMessages"]
                .as_array()
                .unwrap()
                .iter()
                .collect();
            assert_eq!(
                earlier
                    .iter()
                    .map(|message| id(message))
                    .collect::<Vec<_>>(),
                [messages[0].id(), messages[1].id()]
            );
            assert_eq!(shown["question"]["parentId"], json!(messages[1].id()));
            assert_eq!(shown["answer"]["parentId"], json!(messages[4].id()));
            assert_eq!(
                shared.into_conversation(Uuid::from_u128(7)).validate(),
                Ok(())
            );
            assert_eq!(
                share(&recorded_by_brook[2..]).map(|_| ()),
                Err(NotShareable::NotRecordedByBrook)
            );
        }
    }

    #[test]
    fn becomes_a_conversation_of_the_readers_own() {
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        let fingerprints = Fingerprints::of_every_message(&conversation);
        let messages = example()["messages"].as_array().unwrap().clone();
        let shared_by = "sharer@example.com".to_owned();
        let shared =
            SharedAnswer::from_recorded(&conversation, &fingerprints, id(&messages[3]), shared_by)
                .unwrap();
        let copy_id = Uuid::from_u128(7);

        let copy = shared.into_conversation(copy_id);

        assert_eq!(copy.validate(), Ok(()));
        let copy = serde_json::to_value(copy).unwrap();
        let mut expected = example();
        let fields = expected.as_object_mut().unwrap();
        fields.remove("listPosition");
        fields.extend([
            ("id".into(), json!(copy_id)),
            ("version".into(), json!(0)),
            ("title".into(), messages[2]["text"].clone()),
            ("sharedBy".into(), json!("sharer@example.com")),
            ("updatedAt".into(), copy["updatedAt"].clone()),
            ("messages".into(), json!(messages[2..])),
        ]);
        assert_eq!(copy, expected);
    }

    #[test]
    fn reads_an_answer_to_a_first_question() {
        let mut kept = api_contract::example("SharedAnswer");
        let fields = kept.as_object_mut().unwrap();
        fields.remove("id");
        fields.remove("sharedByYou");
        assert!(!fields.contains_key("earlierMessages"));

        assert!(serde_json::from_value::<SharedAnswer>(kept).is_ok());
    }

    #[test]
    fn gives_each_answer_of_each_user_an_id_of_its_own() {
        let [conversation, answer, other] = [1, 2, 3].map(Uuid::from_u128);
        let id = shared_answer_id(&user("one"), conversation, answer);

        assert_eq!(id, shared_answer_id(&user("one"), conversation, answer));
        assert_eq!(id.get_version(), Some(uuid::Version::Custom));
        for different in [
            shared_answer_id(&user("two"), conversation, answer),
            shared_answer_id(&user("one"), other, answer),
            shared_answer_id(&user("one"), conversation, other),
        ] {
            assert_ne!(id, different);
        }
    }
}
