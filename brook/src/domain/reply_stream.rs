//! A reply's events, as protocol/conversations/reply-stream.v1.schema.json defines them.

use std::borrow::Cow;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::conversation::Guidance;

#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "event", content = "data", rename_all = "snake_case")]
pub(crate) enum ReplyStreamEvent {
    Guidance(AnswerGuidance),
    Progress(Progress),
    Delta(Delta),
    Done(Done),
    Error(Failure),
    #[serde(other, skip_serializing)]
    Unknown,
}

impl ReplyStreamEvent {
    pub(crate) fn from_name_and_data(name: &str, data: Value) -> serde_json::Result<Self> {
        let event = serde_json::from_value(json!({"event": name, "data": data}));
        let name_is_unknown = || {
            matches!(
                serde_json::from_value(json!({ "event": name })),
                Ok(Self::Unknown)
            )
        };
        match event {
            Err(_) if name_is_unknown() => Ok(Self::Unknown),
            event => event,
        }
    }

    pub(crate) fn name_and_data(&self) -> serde_json::Result<(String, String)> {
        let tagged = serde_json::to_value(self)?;
        let name = tagged["event"].as_str().unwrap_or_default().to_owned();
        Ok((name, tagged["data"].to_string()))
    }
}

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(crate) struct AnswerGuidance {
    pub(crate) guidance: Guidance,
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

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Failure {
    pub(crate) code: Cow<'static, str>,
    pub(crate) message: Cow<'static, str>,
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    fn schema() -> Value {
        serde_json::from_str(include_str!(
            "../../../protocol/conversations/reply-stream.v1.schema.json"
        ))
        .expect("the reply events schema is JSON")
    }

    pub(crate) fn event_example(event: &str, fields: &[&str]) -> Value {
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
        let done = ReplyStreamEvent::from_name_and_data("done", json!({"query_ids": ["query-1"]}))
            .unwrap();
        assert_eq!(
            done,
            ReplyStreamEvent::Done(Done {
                conversation_version: None
            })
        );
    }

    #[test]
    fn knows_an_event_it_cannot_read_from_one_it_does_not_know() {
        let chart = ReplyStreamEvent::from_name_and_data("chart", json!({"rows": [[1, 2]]}));
        assert_eq!(chart.unwrap(), ReplyStreamEvent::Unknown);
        assert!(ReplyStreamEvent::from_name_and_data("delta", json!({"answer": "text"})).is_err());
        assert!(ReplyStreamEvent::from_name_and_data("done", json!(null)).is_err());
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
