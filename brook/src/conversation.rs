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
}

impl Conversation {
    pub(crate) fn stream_keepalive(&self) -> Duration {
        Duration::from_secs(self.stream_keepalive_seconds)
    }

    pub(crate) fn tug_patience(&self) -> Duration {
        Duration::from_secs(self.patience_seconds("brook"))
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
        assert!(CONVERSATION.stream_keepalive() > Duration::ZERO);
    }

    #[test]
    fn waits_for_tug_longer_than_tug_works() {
        let tug = Duration::from_secs(CONVERSATION.patience_seconds("tug"));
        assert!(CONVERSATION.tug_patience() > tug);
    }
}
