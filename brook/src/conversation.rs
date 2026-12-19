use std::{collections::HashMap, sync::LazyLock, time::Duration};

use serde::Deserialize;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Conversation {
    pub(crate) max_prompt_chars: usize,
    pub(crate) chat: ChatLimits,
    pub(crate) chat_model: ChatModel,
    stream_keepalive_seconds: u64,
    patience: HashMap<String, Patience>,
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

/// The history Bridge sends with each question. It leaves out the oldest turns to fit.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ChatLimits {
    pub(crate) max_messages: usize,
    pub(crate) max_chars: usize,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ChatModel {
    pub(crate) model_id: String,
    pub(crate) max_tokens: i32,
}

/// \uXXXX\uXXXX: a character outside the Basic Multilingual Plane, escaped in JSON.
const MAX_JSON_BYTES_PER_CHAR: usize = 12;
const JSON_BYTES_PER_MESSAGE: usize = 64;
const JSON_BYTES_AROUND_MESSAGES: usize = 1024;

impl Conversation {
    /// The largest request body that a chat within the limits can need.
    pub(crate) fn max_request_bytes(&self) -> usize {
        self.chat.max_chars * MAX_JSON_BYTES_PER_CHAR
            + self.chat.max_messages * JSON_BYTES_PER_MESSAGE
            + JSON_BYTES_AROUND_MESSAGES
    }

    pub(crate) fn stream_keepalive(&self) -> Duration {
        Duration::from_secs(self.stream_keepalive_seconds)
    }

    pub(crate) fn tug_patience(&self) -> Duration {
        self.patience("brook")
    }

    pub(crate) fn chat_start_patience(&self) -> Duration {
        self.patience("bedrockChatStart")
    }

    pub(crate) fn chat_pause_patience(&self) -> Duration {
        self.patience("bedrockChatPause")
    }

    pub(crate) fn chat_stream_patience(&self) -> Duration {
        self.patience("bedrockChatStream")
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

/// Built into Brook, so that a build always runs with the values it was tested with.
pub(crate) static CONVERSATION: LazyLock<Conversation> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../protocol/json-schema/conversation.json"))
        .expect("protocol/json-schema/conversation.json must hold the conversation limits")
});

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_shared_file() {
        assert!(CONVERSATION.max_prompt_chars > 0);
        assert!(CONVERSATION.chat.max_chars >= 2 * CONVERSATION.max_prompt_chars);
        assert!(CONVERSATION.chat.max_messages >= 3);
        assert!(!CONVERSATION.chat_model.model_id.trim().is_empty());
        assert!(CONVERSATION.chat_model.max_tokens > 0);
        assert!(CONVERSATION.stream_keepalive() > Duration::ZERO);
    }

    #[test]
    fn fits_the_longest_chat_in_one_request() {
        let limits = &CONVERSATION.chat;
        let content = "\\ud83d\\ude00".repeat(limits.max_chars / limits.max_messages);
        let message = format!(r#"{{"role":"assistant","content":"{content}"}}"#);
        let messages = vec![message; limits.max_messages].join(",");
        let body = format!(r#"{{"messages":[{messages}],"stream":true}}"#);

        assert!(serde_json::from_str::<serde_json::Value>(&body).is_ok());
        assert!(body.len() <= CONVERSATION.max_request_bytes());
    }

    #[test]
    fn waits_for_tug_longer_than_tug_works() {
        assert!(CONVERSATION.tug_patience() > CONVERSATION.patience("tug"));
    }

    #[test]
    fn lets_a_chat_reply_finish_before_lambda_stops_brook() {
        let chat = CONVERSATION.chat_start_patience() + CONVERSATION.chat_stream_patience();
        assert!(CONVERSATION.chat_pause_patience() > Duration::ZERO);
        assert!(CONVERSATION.chat_pause_patience() < CONVERSATION.chat_stream_patience());
        assert!(CONVERSATION.patience("brookLambda") > chat);
    }
}
