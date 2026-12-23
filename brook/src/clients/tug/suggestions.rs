use aws_sdk_bedrockagentcore::primitives::ByteStream;
use serde::{Deserialize, Serialize};

use super::{TugError, read_json_reply};
use crate::config::CONVERSATION_SETTINGS;

const MAX_SUGGESTIONS_BYTES: usize = 64 * 1024;

/// Wordings of a draft question that Tug can answer from its data.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct QuestionSuggestions {
    questions: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    note: Option<String>,
}

impl QuestionSuggestions {
    pub(super) async fn read(body: ByteStream) -> Result<Self, TugError> {
        let suggestions: Self = read_json_reply(body, MAX_SUGGESTIONS_BYTES).await?;
        if suggestions.is_valid() {
            Ok(suggestions)
        } else {
            Err(TugError::InvalidReply)
        }
    }

    fn is_valid(&self) -> bool {
        self.questions.len() <= CONVERSATION_SETTINGS.question_helper.max_suggestions
            && self
                .questions
                .iter()
                .chain(&self.note)
                .all(|text| !text.is_empty())
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    async fn read(reply: serde_json::Value) -> Result<QuestionSuggestions, TugError> {
        QuestionSuggestions::read(ByteStream::from(reply.to_string().into_bytes())).await
    }

    #[tokio::test]
    async fn reads_suggestions_and_refuses_anything_else() {
        let most = CONVERSATION_SETTINGS.question_helper.max_suggestions;
        assert!(
            read(json!({"questions": ["A?"], "note": "No bonds."}))
                .await
                .is_ok()
        );
        assert!(
            read(json!({"questions": [], "note": "No bonds."}))
                .await
                .is_ok()
        );
        for reply in [
            json!({"questions": vec!["A?"; most + 1]}),
            json!({"questions": [""]}),
            json!({"questions": ["A?"], "note": ""}),
            json!({"code": "model_unavailable", "message": "Tug cannot use the model right now."}),
        ] {
            assert!(
                matches!(read(reply.clone()).await, Err(TugError::InvalidReply)),
                "{reply}"
            );
        }
        let too_large = json!({"questions": ["A?".repeat(MAX_SUGGESTIONS_BYTES)]});
        assert!(matches!(
            read(too_large).await,
            Err(TugError::ReplyTooLarge)
        ));
    }
}
