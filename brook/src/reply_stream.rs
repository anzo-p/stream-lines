//! A reply's events, as protocol/conversations/reply-stream.v1.schema.json defines them.

use std::borrow::Cow;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "event", content = "data", rename_all = "snake_case")]
pub(crate) enum ReplyStreamEvent {
    Progress(Progress),
    Delta(Delta),
    Done(Done),
    Error(Failure),
    #[serde(other, skip_serializing)]
    Unknown,
}

impl ReplyStreamEvent {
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
#[serde(rename_all = "camelCase")]
pub(crate) struct Done {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) conversation_version: Option<u64>,
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct Failure {
    pub(crate) code: Cow<'static, str>,
    pub(crate) message: Cow<'static, str>,
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    fn schema() -> Value {
        serde_json::from_str(include_str!(
            "../../protocol/conversations/reply-stream.v1.schema.json"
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
            let event: ReplyStreamEvent = serde_json::from_value(example.clone()).unwrap();
            assert_eq!(&serde_json::to_value(&event).unwrap(), example);
        }
    }

    #[test]
    fn reads_the_done_of_a_tug_from_before_done_lost_its_fields() {
        let done = ReplyStreamEvent::read("done", json!({"query_ids": ["query-1"]})).unwrap();
        assert_eq!(
            done,
            ReplyStreamEvent::Done(Done {
                conversation_version: None
            })
        );
    }

    #[test]
    fn knows_an_event_it_cannot_read_from_one_it_does_not_know() {
        let chart = ReplyStreamEvent::read("chart", json!({"rows": [[1, 2]]}));
        assert_eq!(chart.unwrap(), ReplyStreamEvent::Unknown);
        assert!(ReplyStreamEvent::read("delta", json!({"answer": "text"})).is_err());
        assert!(ReplyStreamEvent::read("done", json!(null)).is_err());
    }

    #[test]
    fn gives_each_example_its_name_and_data() {
        for example in schema()["examples"].as_array().unwrap() {
            let event: ReplyStreamEvent = serde_json::from_value(example.clone()).unwrap();
            let (name, data) = event.name_and_data().unwrap();
            assert_eq!(name, example["event"]);
            assert_eq!(
                serde_json::from_str::<Value>(&data).unwrap(),
                example["data"]
            );
        }
    }
}
