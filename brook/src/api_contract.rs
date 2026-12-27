//! The conversations API and the equity research agent API, as the protocol describes them. The tests hold Brook to them.

use jsonschema::Registry;
use serde_json::{Value, json};

const FOLDER: &str = "file:///protocol/conversations/";
const CONVERSATIONS_API: &str = "conversations-api.v1.json";
const EQUITY_RESEARCH_AGENT_API: &str = "equity-research-agent-api.v1.json";
const REPLY_STREAM: &str = "reply-stream.v1.schema.json";

pub(crate) fn conversations_api() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/conversations-api.v1.json"
    ))
    .expect("the conversations API is JSON")
}

fn equity_research_agent_api() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/equity-research-agent-api.v1.json"
    ))
    .expect("the equity research agent API is JSON")
}

fn reply_stream() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/reply-stream.v1.schema.json"
    ))
    .expect("the reply stream is JSON")
}

pub(crate) fn schema(name: &str) -> Value {
    let schema = conversations_api()["components"]["schemas"][name].take();
    assert!(schema.is_object(), "the conversations API describes {name}");
    schema
}

pub(crate) fn example(name: &str) -> Value {
    schema(name)["examples"][0].take()
}

pub(crate) fn turns_test_data() -> Value {
    schema("EquityResearchQuestion")["properties"]["turns"]["x-test-data"].take()
}

pub(crate) fn conversations_api_operation(method: &str, path: &str) -> Value {
    let mut api = conversations_api();
    let template = api["paths"]
        .as_object()
        .unwrap()
        .keys()
        .find(|template| matches(template, path))
        .unwrap_or_else(|| panic!("the conversations API has no path {path}"))
        .clone();
    let operation = api["paths"][&template][method.to_lowercase()].take();
    assert!(
        operation.is_object(),
        "the conversations API has no {method} {path}"
    );
    operation
}

fn matches(template: &str, path: &str) -> bool {
    let (template, path) = (template.split('/'), path.split('/'));
    template.clone().count() == path.clone().count()
        && template
            .zip(path)
            .all(|(expected, given)| expected == given || expected.starts_with('{'))
}

pub(crate) fn assert_reply_fits_api(method: &str, path: &str, status: u16, body: &str) {
    let responses = conversations_api_operation(method, path)["responses"].take();
    let mut response = responses
        .get(status.to_string())
        .or_else(|| responses.get("default"))
        .unwrap_or_else(|| panic!("the conversations API has no reply {status} to {method} {path}"))
        .clone();
    if let Some(shared) = response["$ref"].as_str() {
        let name = shared.rsplit('/').next().unwrap();
        response = conversations_api()["components"]["responses"][name].take();
    }
    let content = &response["content"];
    let checked = |shape: &str, value: Value| {
        if let Err(error) = fits(CONVERSATIONS_API, shape, &value) {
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

pub(crate) fn assert_tug_request_fits_api(request: &Value) {
    if let Err(error) = fits(
        EQUITY_RESEARCH_AGENT_API,
        "#/paths/~1invocations/post/requestBody/content/application~1json/schema",
        request,
    ) {
        panic!("Brook sent Tug {request}, which {error}");
    }
}

pub(crate) fn equity_research_agent_example(name: &str, index: usize) -> Value {
    let example =
        equity_research_agent_api()["components"]["schemas"][name]["examples"][index].take();
    assert!(
        !example.is_null(),
        "the equity research agent API has example {index} of {name}"
    );
    example
}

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
            let is_keepalive = event == json!({});
            (!is_keepalive).then_some(event)
        })
        .collect()
}

fn fits(file: &str, shape: &str, value: &Value) -> Result<(), String> {
    let address = match shape.strip_prefix("./") {
        Some(other_file) => format!("{FOLDER}{other_file}"),
        None => format!("{FOLDER}{file}{shape}"),
    };
    let registry = Registry::new()
        .add(format!("{FOLDER}{CONVERSATIONS_API}"), conversations_api())
        .and_then(|registry| {
            registry.add(
                format!("{FOLDER}{EQUITY_RESEARCH_AGENT_API}"),
                equity_research_agent_api(),
            )
        })
        .and_then(|registry| registry.add(format!("{FOLDER}{REPLY_STREAM}"), reply_stream()))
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
    for (file, api) in [
        (CONVERSATIONS_API, conversations_api()),
        (EQUITY_RESEARCH_AGENT_API, equity_research_agent_api()),
    ] {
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
fn the_turns_test_data_fits_its_shapes() {
    let test_data = turns_test_data();
    for message in test_data["messages"].as_array().unwrap() {
        let shape = "#/components/schemas/Message";
        assert_eq!(fits(CONVERSATIONS_API, shape, message), Ok(()));
    }
    let shape = "#/components/schemas/EquityResearchQuestion/properties/turns";
    assert_eq!(fits(CONVERSATIONS_API, shape, &test_data["turns"]), Ok(()));
}

#[test]
fn the_events_fit_and_an_unknown_one_does_not() {
    for example in reply_stream()["examples"].as_array().unwrap() {
        assert_eq!(
            fits(REPLY_STREAM, "./reply-stream.v1.schema.json", example),
            Ok(())
        );
    }
    let chart = json!({"event": "chart", "data": {"rows": []}});
    assert!(fits(REPLY_STREAM, "./reply-stream.v1.schema.json", &chart).is_err());
}
