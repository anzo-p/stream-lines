//! An answer that one user shares with the others, with its question.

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
        let (question, answer) = conversation.finished_answer(answer_id)?;
        Some(Self {
            shared_by,
            mode: conversation.mode(),
            equity_research_model: conversation.equity_research_model().map(str::to_owned),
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
    use serde_json::json;

    use crate::{api_contract, conversation::tests::example};

    use super::*;

    fn user(subject: &str) -> AuthenticatedUser {
        AuthenticatedUser {
            issuer: "https://brook.test".into(),
            subject: subject.into(),
        }
    }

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
    fn shares_only_equity_research() {
        let mut language_model = example();
        language_model["mode"] = json!("language-model");
        language_model
            .as_object_mut()
            .unwrap()
            .remove("equityResearchModel");
        let conversation: Conversation = serde_json::from_value(language_model).unwrap();
        let answer_id = api_contract::example("AnswerToShare")["answerId"]
            .as_str()
            .unwrap()
            .parse()
            .unwrap();

        assert!(SharedAnswer::from_conversation(&conversation, answer_id, "x".into()).is_none());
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
