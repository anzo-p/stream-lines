//! A reply's events, as protocol/conversations/reply-events.v1.schema.json defines them.

use std::borrow::Cow;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "event", content = "data", rename_all = "snake_case")]
pub(crate) enum ReplyEvent {
    Progress(Progress),
    Delta(Delta),
    Done(Done),
    Error(Failure),
    #[serde(other, skip_serializing)]
    Unknown,
}

impl ReplyEvent {
    /// An event Brook does not know reads as `Unknown`, but a known one with the wrong data fails.
    pub(crate) fn read(name: &str, data: Value) -> serde_json::Result<Self> {
        serde_json::from_value(json!({"event": name, "data": data})).or_else(|error| {
            match serde_json::from_value(json!({ "event": name })) {
                Ok(Self::Unknown) => Ok(Self::Unknown),
                _ => Err(error),
            }
        })
    }

    /// The event's name and its data as one line of JSON, as a server-sent event carries them.
    pub(crate) fn name_and_data(&self) -> serde_json::Result<(String, String)> {
        let tagged = serde_json::to_value(self)?;
        let name = tagged["event"].as_str().unwrap_or_default().to_owned();
        Ok((name, tagged["data"].to_string()))
    }
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Progress {
    pub(crate) message: String,
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Delta {
    pub(crate) text: String,
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Done {
    pub(crate) query_ids: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) stop_reason: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) usage: Option<Usage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) conversation_version: Option<u64>,
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Usage {
    pub(crate) input_tokens: i32,
    pub(crate) output_tokens: i32,
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Failure {
    pub(crate) code: Cow<'static, str>,
    pub(crate) message: Cow<'static, str>,
}

/// The whole reply as one object, for a request with `stream: false`.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Reply {
    pub(crate) text: String,
    #[serde(flatten)]
    pub(crate) done: Done,
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    fn schema() -> Value {
        serde_json::from_str(include_str!(
            "../../protocol/conversations/reply-events.v1.schema.json"
        ))
        .expect("the reply events schema is JSON")
    }

    /// The protocol's example of this event with exactly these fields.
    pub(crate) fn example(event: &str, fields: &[&str]) -> Value {
        schema()["examples"]
            .as_array()
            .expect("the schema has examples")
            .iter()
            .find(|example| {
                let data = example["data"].as_object().expect("each example has data");
                example["event"] == event
                    && data.len() == fields.len()
                    && fields.iter().all(|field| data.contains_key(*field))
            })
            .cloned()
            .unwrap_or_else(|| panic!("the schema has a {event} example with {fields:?}"))
    }

    #[test]
    fn reads_and_writes_every_example_event() {
        for example in schema()["examples"].as_array().unwrap() {
            let event: ReplyEvent = serde_json::from_value(example.clone()).unwrap();
            assert_eq!(&serde_json::to_value(&event).unwrap(), example);
        }
    }

    #[test]
    fn reads_and_writes_every_example_reply() {
        for example in schema()["$defs"]["reply"]["examples"].as_array().unwrap() {
            let reply: Reply = serde_json::from_value(example.clone()).unwrap();
            assert_eq!(&serde_json::to_value(&reply).unwrap(), example);
        }
    }

    #[test]
    fn knows_an_event_it_cannot_read_from_one_it_does_not_know() {
        let chart = ReplyEvent::read("chart", json!({"rows": [[1, 2]]}));
        assert_eq!(chart.unwrap(), ReplyEvent::Unknown);
        assert!(ReplyEvent::read("delta", json!({"answer": "text"})).is_err());
        assert!(ReplyEvent::read("done", json!(null)).is_err());
    }

    #[test]
    fn gives_each_example_its_name_and_data() {
        for example in schema()["examples"].as_array().unwrap() {
            let event: ReplyEvent = serde_json::from_value(example.clone()).unwrap();
            let (name, data) = event.name_and_data().unwrap();
            assert_eq!(name, example["event"]);
            assert_eq!(
                serde_json::from_str::<Value>(&data).unwrap(),
                example["data"]
            );
        }
    }
}
