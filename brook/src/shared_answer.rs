//! An answer that one user shares with the others, with its question and the questions and answers
//! before them on their branch.

use aws_lc_rs::digest;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    conversation::{Conversation, Message, Mode},
};

/// What Brook keeps of a shared answer: the same for everyone who reads it.
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct SharedAnswer {
    shared_by: String,
    mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    equity_research_model: Option<String>,
    // Answers shared before Brook kept the earlier messages have none.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    earlier_messages: Vec<Message>,
    question: Message,
    answer: Message,
}

/// A shared answer as one user reads it.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SharedAnswerView {
    pub(crate) id: Uuid,
    pub(crate) shared_by_you: bool,
    #[serde(flatten)]
    pub(crate) shared: SharedAnswer,
}

impl SharedAnswer {
    /// None unless the answer is a finished one of equity research.
    pub(crate) fn from_conversation(
        conversation: &Conversation,
        answer_id: Uuid,
        shared_by: String,
    ) -> Option<Self> {
        if conversation.mode() != Mode::EquityResearch {
            return None;
        }
        let mut branch = conversation.branch_to_finished_answer(answer_id)?;
        let answer = branch.pop()?;
        let question = branch.pop()?;
        Some(Self {
            shared_by,
            mode: conversation.mode(),
            equity_research_model: conversation.equity_research_model().map(str::to_owned),
            earlier_messages: branch,
            question,
            answer,
        })
    }
}

/// The same for the same answer of the same user, so that sharing it again gives the same link.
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

    use crate::{api_contract, auth::tests::user, conversation::tests::example};

    use super::*;

    #[test]
    fn copies_what_the_protocols_example_shows() {
        let wanted = api_contract::example("AnswerToShare");
        let shown = api_contract::example("SharedAnswer");
        let conversation: Conversation = serde_json::from_value(example()).unwrap();
        let answer_id = wanted["answerId"].as_str().unwrap().parse().unwrap();
        let shared_by = shown["sharedBy"].as_str().unwrap().to_owned();

        let shared = SharedAnswer::from_conversation(&conversation, answer_id, shared_by).unwrap();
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
        conversation["shownMessageId"] = messages[3]["id"].clone();
        conversation["messages"] = json!(messages);
        let conversation: Conversation = serde_json::from_value(conversation).unwrap();
        assert_eq!(conversation.validate(), Ok(()));
        let answer_id = shown["answer"]["id"].as_str().unwrap().parse().unwrap();
        let shared_by = shown["sharedBy"].as_str().unwrap().to_owned();

        let shared = SharedAnswer::from_conversation(&conversation, answer_id, shared_by).unwrap();
        let view = SharedAnswerView {
            id: shown["id"].as_str().unwrap().parse().unwrap(),
            shared_by_you: false,
            shared,
        };
        assert_eq!(serde_json::to_value(view).unwrap(), shown);
    }

    #[test]
    fn reads_an_answer_shared_before_brook_kept_the_earlier_messages() {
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
