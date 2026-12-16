use std::{sync::LazyLock, time::Duration};

use serde::Deserialize;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Conversation {
    /// For a market-data prompt and for each question in a chat.
    pub(crate) max_prompt_chars: usize,
    pub(crate) chat: ChatLimits,
    stream_keepalive_seconds: u64,
}

/// The history Bridge sends with each question. It leaves out the oldest turns to fit.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ChatLimits {
    pub(crate) max_messages: usize,
    pub(crate) max_chars: usize,
}

impl Conversation {
    pub(crate) fn stream_keepalive(&self) -> Duration {
        Duration::from_secs(self.stream_keepalive_seconds)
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
        assert!(CONVERSATION.stream_keepalive() > Duration::ZERO);
    }
}
