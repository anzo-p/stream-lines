use std::{collections::HashMap, sync::LazyLock, time::Duration};

use serde::Deserialize;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ConversationSettings {
    pub(crate) max_prompt_chars: usize,
    pub(crate) language_model_limits: TurnLimits,
    pub(crate) equity_research_limits: TurnLimits,
    pub(crate) language_model: LanguageModelSettings,
    pub(crate) titles: TitleSettings,
    pub(crate) saved_conversation: SavedConversationLimits,
    pub(crate) question_helper: QuestionHelperSettings,
    pub(crate) preferences: PreferenceSettings,
    stream_keepalive_seconds: u64,
    patience: HashMap<String, Patience>,
    failure_codes: FailureCodeSettings,
}

#[derive(Deserialize)]
struct FailureCodeSettings {
    codes: FailureCodes,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct FailureCodes {
    pub(crate) conversation_not_found: String,
    pub(crate) conversation_outdated: String,
    pub(crate) conversation_too_long: String,
    pub(crate) model_unavailable: String,
    pub(crate) shared_answer_not_found: String,
    pub(crate) stopped: String,
    pub(crate) unauthorized: String,
    pub(crate) unsupported_model: String,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Patience {
    Seconds {
        seconds: u64,
    },
    After {
        after: String,
        #[serde(rename = "plusSeconds")]
        plus_seconds: u64,
    },
}

#[derive(Deserialize)]
pub(crate) struct PreferenceSettings {
    pub(crate) namespace: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct QuestionHelperSettings {
    pub(crate) max_suggestions: usize,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct TurnLimits {
    pub(crate) max_messages: usize,
    pub(crate) max_chars: usize,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct LanguageModelSettings {
    pub(crate) model_id: String,
    pub(crate) instruction: String,
    pub(crate) max_tokens: i32,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct TitleSettings {
    pub(crate) instruction: String,
    pub(crate) max_tokens: i32,
    pub(crate) max_words: usize,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SavedConversationLimits {
    pub(crate) max_bytes: usize,
}

const ESCAPED_CHAR_OUTSIDE_BMP: &str = r"\ud83d\ude00";
const MAX_JSON_BYTES_PER_CHAR: usize = ESCAPED_CHAR_OUTSIDE_BMP.len();
const JSON_BYTES_PER_MESSAGE: usize = 64;
const JSON_BYTES_AROUND_MESSAGES: usize = 1024;

impl TurnLimits {
    fn max_request_bytes(&self) -> usize {
        self.max_chars * MAX_JSON_BYTES_PER_CHAR
            + self.max_messages * JSON_BYTES_PER_MESSAGE
            + JSON_BYTES_AROUND_MESSAGES
    }
}

impl ConversationSettings {
    pub(crate) fn max_request_bytes(&self) -> usize {
        self.language_model_limits
            .max_request_bytes()
            .max(self.equity_research_limits.max_request_bytes())
    }

    pub(crate) fn stream_keepalive(&self) -> Duration {
        Duration::from_secs(self.stream_keepalive_seconds)
    }

    pub(crate) fn tug_patience(&self) -> Duration {
        self.patience("brook")
    }

    pub(crate) fn question_helper_patience(&self) -> Duration {
        self.patience("brookQuestionHelper")
    }

    pub(crate) fn language_model_start_patience(&self) -> Duration {
        self.patience("languageModelStart")
    }

    pub(crate) fn language_model_pause_patience(&self) -> Duration {
        self.patience("languageModelPause")
    }

    pub(crate) fn title_patience(&self) -> Duration {
        self.patience("title")
    }

    pub(crate) fn language_model_stream_patience(&self) -> Duration {
        self.patience("languageModelStream")
    }

    fn patience(&self, name: &str) -> Duration {
        Duration::from_secs(self.patience_seconds(name))
    }

    fn patience_seconds(&self, name: &str) -> u64 {
        let (mut name, mut total) = (name, 0);
        for _ in 0..=self.patience.len() {
            match &self.patience[name] {
                Patience::Seconds { seconds } => return total + seconds,
                Patience::After {
                    after,
                    plus_seconds,
                } => {
                    assert!(
                        *plus_seconds > 0,
                        "the patience of {name} must outlast {after}"
                    );
                    total += plus_seconds;
                    name = after;
                }
            }
        }
        panic!("the patience of {name} depends on itself");
    }
}

pub(crate) fn failure_codes() -> &'static FailureCodes {
    &CONVERSATION_SETTINGS.failure_codes.codes
}

pub(crate) static CONVERSATION_SETTINGS: LazyLock<ConversationSettings> = LazyLock::new(|| {
    serde_json::from_str(include_str!(
        "../../../protocol/conversations/settings.json"
    ))
    .expect("protocol/conversations/settings.json must hold the conversation limits")
});

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_shared_file() {
        assert!(CONVERSATION_SETTINGS.max_prompt_chars > 0);
        assert!(
            CONVERSATION_SETTINGS.language_model_limits.max_chars
                >= 2 * CONVERSATION_SETTINGS.max_prompt_chars
        );
        assert!(CONVERSATION_SETTINGS.language_model_limits.max_messages >= 3);
        assert!(
            CONVERSATION_SETTINGS.equity_research_limits.max_chars
                >= 2 * CONVERSATION_SETTINGS.max_prompt_chars
        );
        assert!(CONVERSATION_SETTINGS.equity_research_limits.max_messages >= 3);
        assert!(
            !CONVERSATION_SETTINGS
                .language_model
                .model_id
                .trim()
                .is_empty()
        );
        assert!(
            !CONVERSATION_SETTINGS
                .language_model
                .instruction
                .trim()
                .is_empty()
        );
        assert!(CONVERSATION_SETTINGS.language_model.max_tokens > 0);
        assert!(CONVERSATION_SETTINGS.stream_keepalive() > Duration::ZERO);
    }

    fn longest_content_and_messages(limits: &TurnLimits, count: usize) -> (String, String) {
        let content = ESCAPED_CHAR_OUTSIDE_BMP.repeat(limits.max_chars / limits.max_messages);
        let message = format!(r#"{{"role":"assistant","content":"{content}"}}"#);
        (content, vec![message; count].join(","))
    }

    #[test]
    fn fits_the_longest_question_of_either_mode_in_one_request() {
        let answer_ids = crate::api_contract::example("AnswerIds");
        let limits = &CONVERSATION_SETTINGS.language_model_limits;
        let (_, messages) = longest_content_and_messages(limits, limits.max_messages);
        let to_language_model = format!(r#"{{"messages":[{messages}],"answerIds":{answer_ids}}}"#);
        let limits = &CONVERSATION_SETTINGS.equity_research_limits;
        let (prompt, turns) = longest_content_and_messages(limits, limits.max_messages - 1);
        let model = "m".repeat(32);
        let to_equity_research = format!(
            r#"{{"prompt":"{prompt}","model":"{model}","turns":[{turns}],"answerIds":{answer_ids}}}"#
        );

        for body in [to_language_model, to_equity_research] {
            assert!(serde_json::from_str::<serde_json::Value>(&body).is_ok());
            assert!(body.len() <= CONVERSATION_SETTINGS.max_request_bytes());
        }
    }

    #[test]
    fn fits_the_longest_saved_conversation_in_one_dynamodb_item() {
        let (max_item_bytes, room_for_other_attributes) = (400 * 1024, 1024);
        assert!(
            CONVERSATION_SETTINGS.saved_conversation.max_bytes + room_for_other_attributes
                <= max_item_bytes
        );
    }

    #[test]
    fn waits_for_tug_longer_than_tug_works() {
        assert!(CONVERSATION_SETTINGS.tug_patience() > CONVERSATION_SETTINGS.patience("tug"));
    }

    #[test]
    fn waits_for_suggestions_longer_than_tug_works_and_less_than_lambda_runs() {
        let waits = CONVERSATION_SETTINGS.question_helper_patience();
        assert!(waits > CONVERSATION_SETTINGS.patience("questionHelper"));
        assert!(waits < CONVERSATION_SETTINGS.patience("brookLambda"));
        assert!(CONVERSATION_SETTINGS.question_helper.max_suggestions > 0);
    }

    #[test]
    fn lets_a_language_model_reply_finish_before_lambda_stops_brook() {
        let reply = CONVERSATION_SETTINGS.language_model_start_patience()
            + CONVERSATION_SETTINGS.language_model_stream_patience();
        assert!(CONVERSATION_SETTINGS.language_model_pause_patience() > Duration::ZERO);
        assert!(
            CONVERSATION_SETTINGS.language_model_pause_patience()
                < CONVERSATION_SETTINGS.language_model_stream_patience()
        );
        assert!(CONVERSATION_SETTINGS.patience("brookLambda") > reply);
    }
}
