//! Brook's API and Tug's, as the protocol describes them. The tests hold Brook to them.

use jsonschema::Registry;
use serde_json::{Value, json};

const FOLDER: &str = "file:///protocol/conversations/";
const BROOK_API: &str = "brook-api.v1.json";
const TUG_API: &str = "tug-api.v1.json";
const REPLY_EVENTS: &str = "reply-events.v1.schema.json";

pub(crate) fn brook_api() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/brook-api.v1.json"
    ))
    .expect("Brook's API is JSON")
}

fn tug_api() -> Value {
    serde_json::from_str(include_str!("../../protocol/conversations/tug-api.v1.json"))
        .expect("Tug's API is JSON")
}

fn reply_events() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/reply-events.v1.schema.json"
    ))
    .expect("the reply events are JSON")
}

pub(crate) fn schema(name: &str) -> Value {
    let schema = brook_api()["components"]["schemas"][name].take();
    assert!(schema.is_object(), "Brook's API describes {name}");
    schema
}

pub(crate) fn example(name: &str) -> Value {
    schema(name)["examples"][0].take()
}

/// What Brook's API says about one method at a path, such as `PUT /v1/conversations/<id>`.
pub(crate) fn operation(method: &str, path: &str) -> Value {
    let mut api = brook_api();
    let template = api["paths"]
        .as_object()
        .unwrap()
        .keys()
        .find(|template| matches(template, path))
        .unwrap_or_else(|| panic!("Brook's API has no path {path}"))
        .clone();
    let operation = api["paths"][&template][method.to_lowercase()].take();
    assert!(operation.is_object(), "Brook's API has no {method} {path}");
    operation
}

fn matches(template: &str, path: &str) -> bool {
    let (template, path) = (template.split('/'), path.split('/'));
    template.clone().count() == path.clone().count()
        && template
            .zip(path)
            .all(|(expected, given)| expected == given || expected.starts_with('{'))
}

/// Fails if this reply of Brook's, with its body as sent, is not one that Brook's API describes.
pub(crate) fn check_reply(method: &str, path: &str, status: u16, body: &str) {
    let responses = operation(method, path)["responses"].take();
    let mut response = responses
        .get(status.to_string())
        .or_else(|| responses.get("default"))
        .unwrap_or_else(|| panic!("Brook's API has no reply {status} to {method} {path}"))
        .clone();
    if let Some(shared) = response["$ref"].as_str() {
        let name = shared.rsplit('/').next().unwrap();
        response = brook_api()["components"]["responses"][name].take();
    }
    let content = &response["content"];
    let checked = |shape: &str, value: Value| {
        if let Err(error) = fits(BROOK_API, shape, &value) {
            panic!("{method} {path} replied {status} with {value}, which {error}");
        }
    };
    if let Some(shape) = content["text/event-stream"]["schema"]["$ref"].as_str() {
        for event in server_sent_events(body) {
            checked(shape, event);
        }
    } else if let Some(shape) = content["application/json"]["schema"]["$ref"].as_str() {
        checked(shape, serde_json::from_str(body).unwrap_or(Value::Null));
    } else {
        assert_eq!(body, "", "{method} {path} replied {status}");
    }
}

/// Fails if a question that Brook sends Tug is not one that Tug's API describes.
pub(crate) fn check_tug_question(question: &Value) {
    if let Err(error) = fits(TUG_API, "#/components/schemas/Question", question) {
        panic!("Brook asked Tug {question}, which {error}");
    }
}

/// Each event of a body of server-sent events, as `{event, data}`. Keepalives are left out.
fn server_sent_events(body: &str) -> Vec<Value> {
    body.split("\n\n")
        .filter_map(|block| {
            let mut event = json!({});
            for line in block.lines() {
                if let Some(name) = line.strip_prefix("event: ") {
                    event["event"] = json!(name);
                } else if let Some(data) = line.strip_prefix("data: ") {
                    event["data"] = serde_json::from_str(data).unwrap_or(json!(data));
                }
            }
            (event != json!({})).then_some(event)
        })
        .collect()
}

/// Checks a value against a shape that a file of the protocol names, such as
/// `#/components/schemas/Failure` in Brook's API.
fn fits(file: &str, shape: &str, value: &Value) -> Result<(), String> {
    let address = match shape.strip_prefix("./") {
        Some(other_file) => format!("{FOLDER}{other_file}"),
        None => format!("{FOLDER}{file}{shape}"),
    };
    let registry = Registry::new()
        .add(format!("{FOLDER}{BROOK_API}"), brook_api())
        .and_then(|registry| registry.add(format!("{FOLDER}{TUG_API}"), tug_api()))
        .and_then(|registry| registry.add(format!("{FOLDER}{REPLY_EVENTS}"), reply_events()))
        .and_then(|registry| registry.prepare())
        .expect("the protocol's files form one registry");
    let validator = jsonschema::options()
        .with_registry(&registry)
        .should_validate_formats(true)
        .build(&json!({ "$ref": address }))
        .unwrap_or_else(|error| panic!("{shape} is a usable schema: {error}"));
    validator
        .validate(value)
        .map_err(|error| format!("fails at {}: {error}", error.instance_path()))
}

#[test]
fn the_examples_fit_their_shapes_and_unknown_fields_do_not() {
    for (file, api) in [(BROOK_API, brook_api()), (TUG_API, tug_api())] {
        for (name, schema) in api["components"]["schemas"].as_object().unwrap() {
            let shape = format!("#/components/schemas/{name}");
            for example in schema["examples"].as_array().into_iter().flatten() {
                assert_eq!(fits(file, &shape, example), Ok(()), "{name}");
                let mut extended = example.clone();
                extended["unknown"] = json!(1);
                assert!(
                    fits(file, &shape, &extended).is_err(),
                    "{name} takes unknown fields"
                );
            }
        }
    }
}

#[test]
fn the_events_fit_and_an_unknown_one_does_not() {
    for example in reply_events()["examples"].as_array().unwrap() {
        assert_eq!(
            fits(REPLY_EVENTS, "./reply-events.v1.schema.json", example),
            Ok(())
        );
    }
    let chart = json!({"event": "chart", "data": {"rows": []}});
    assert!(fits(REPLY_EVENTS, "./reply-events.v1.schema.json", &chart).is_err());
}
