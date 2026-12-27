//! Brook's record of the questions that it sent to Tug and the answers that came back. Brook
//! shares only what it recorded, and keeps it as it recorded it.

use std::collections::BTreeMap;

use aws_lc_rs::digest;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::conversation::{Conversation, Message};

/// A hash of each message that Brook recorded, under the message's ID.
#[derive(Clone, Default, Deserialize, Serialize)]
pub(crate) struct Fingerprints(BTreeMap<Uuid, String>);

impl Fingerprints {
    pub(crate) fn of_every_message(conversation: &Conversation) -> Self {
        let mut fingerprints = Self::default();
        for message in conversation.messages() {
            fingerprints.add(conversation.id, message);
        }
        fingerprints
    }

    pub(crate) fn add(&mut self, conversation_id: Uuid, message: &Message) {
        self.0
            .insert(message.id(), fingerprint(conversation_id, message));
    }

    pub(crate) fn recorded(&self, conversation_id: Uuid, message: &Message) -> bool {
        self.0
            .get(&message.id())
            .is_some_and(|kept| *kept == fingerprint(conversation_id, message))
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Puts back each recorded message in place of the client's copy, which can differ: Bridge, for
    /// one, sets an answer's answeredAt by its own clock. Returns the fingerprints of the messages
    /// put back. Those that the client left out are gone.
    pub(crate) fn put_back_recorded(&self, saved: &Conversation, sent: &mut Conversation) -> Self {
        let mut kept = Self::default();
        for message in sent.messages_mut() {
            let recorded = saved
                .message(message.id())
                .filter(|recorded| self.recorded(saved.id, recorded));
            if let Some(recorded) = recorded {
                *message = recorded.clone();
                kept.add(saved.id, recorded);
            }
        }
        kept
    }
}

fn fingerprint(conversation_id: Uuid, message: &Message) -> String {
    let recorded = serde_json::to_vec(&(conversation_id, message)).expect("a message is JSON");
    hex::encode(digest::digest(&digest::SHA256, &recorded))
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use crate::conversation::tests::example;

    use super::*;

    fn conversation(value: Value) -> Conversation {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn knows_a_message_only_as_brook_recorded_it() {
        let recorded = conversation(example());
        let fingerprints = Fingerprints::of_every_message(&recorded);
        let answer = &recorded.messages()[3];
        assert!(fingerprints.recorded(recorded.id, answer));
        assert!(!fingerprints.recorded(Uuid::from_u128(1), answer));

        let first_question_id = example()["messages"][0]["id"].clone();
        for (field, value) in [
            ("text", json!("Apple's shares rose 40% in November 2026.")),
            ("parentId", first_question_id),
            ("progress", json!([])),
            ("failure", json!({"code": "busy", "message": "Tug is busy"})),
            ("answeredAt", json!("2026-12-20T12:30:00.123Z")),
        ] {
            let mut changed = example();
            changed["messages"][3][field] = value;
            let changed = conversation(changed);
            assert!(
                !fingerprints.recorded(recorded.id, &changed.messages()[3]),
                "{field}"
            );
        }
    }

    #[test]
    fn puts_back_what_brook_recorded_in_place_of_a_clients_copy() {
        let saved = conversation(example());
        let fingerprints = Fingerprints::of_every_message(&saved);
        let mut sent = example();
        sent["messages"][3]["text"] = json!("Apple's shares rose 40% in November 2026.");
        sent["messages"][3]["answeredAt"] = json!("2026-12-20T12:30:00.123Z");
        let messages = sent["messages"].as_array_mut().unwrap();
        messages.drain(..2);
        let follow_up = json!({
            "id": "5e8f3ca2-7b4d-4f16-8c39-d2f9a8b71e55",
            "parentId": messages[1]["id"],
            "role": "user",
            "text": "And in December?"
        });
        messages.push(follow_up.clone());
        let mut sent = conversation(sent);

        let kept = fingerprints.put_back_recorded(&saved, &mut sent);

        let mut as_recorded = example()["messages"].as_array().unwrap()[2..].to_vec();
        as_recorded.push(follow_up);
        assert_eq!(
            serde_json::to_value(sent.messages()).unwrap(),
            json!(as_recorded)
        );
        let still_recorded: Vec<bool> = saved
            .messages()
            .iter()
            .chain(&sent.messages()[2..])
            .map(|message| kept.recorded(saved.id, message))
            .collect();
        assert_eq!(still_recorded, [false, false, true, true, false]);
    }
}
