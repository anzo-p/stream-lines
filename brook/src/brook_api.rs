//! Brook's API as the protocol describes it. The tests hold Brook to it.

use jsonschema::Registry;
use serde_json::{Value, json};

const FOLDER: &str = "file:///protocol/conversations/";
const API: &str = "brook-api.v1.json";
const REPLY_EVENTS: &str = "reply-events.v1.schema.json";

pub(crate) fn brook_api() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/brook-api.v1.json"
    ))
    .expect("the API description is JSON")
}

fn reply_events() -> Value {
    serde_json::from_str(include_str!(
        "../../protocol/conversations/reply-events.v1.schema.json"
    ))
    .expect("the reply events are JSON")
}

pub(crate) fn schema(name: &str) -> Value {
    let schema = brook_api()["components"]["schemas"][name].take();
    assert!(schema.is_object(), "the API describes {name}");
    schema
}

pub(crate) fn example(name: &str) -> Value {
    schema(name)["examples"][0].take()
}

/// What the API says about one method at a path, such as `PUT /v1/conversations/<id>`.
pub(crate) fn operation(method: &str, path: &str) -> Value {
    let mut api = brook_api();
    let template = api["paths"]
        .as_object()
        .unwrap()
        .keys()
        .find(|template| matches(template, path))
        .unwrap_or_else(|| panic!("the API has no path {path}"))
        .clone();
    let operation = api["paths"][&template][method.to_lowercase()].take();
    assert!(operation.is_object(), "the API has no {method} {path}");
    operation
}

fn matches(template: &str, path: &str) -> bool {
    let (template, path) = (template.split('/'), path.split('/'));
    template.clone().count() == path.clone().count()
        && template
            .zip(path)
            .all(|(expected, given)| expected == given || expected.starts_with('{'))
}

/// Fails if this reply of Brook's is not one that the API describes.
pub(crate) fn check_reply(method: &str, path: &str, status: u16, body: &Value) {
    let responses = operation(method, path)["responses"].take();
    let mut response = responses
        .get(status.to_string())
        .or_else(|| responses.get("default"))
        .unwrap_or_else(|| panic!("the API has no reply {status} to {method} {path}"))
        .clone();
    if let Some(shared) = response["$ref"].as_str() {
        let name = shared.rsplit('/').next().unwrap();
        response = brook_api()["components"]["responses"][name].take();
    }
    match response["content"]["application/json"]["schema"]["$ref"].as_str() {
        Some(shape) => {
            if let Err(error) = fits(shape, body) {
                panic!("{method} {path} replied {status} with {body}, which {error}");
            }
        }
        None => assert_eq!(body, &Value::Null, "{method} {path} replied {status}"),
    }
}

/// Checks a value against a shape that the API names, such as `#/components/schemas/Failure`.
fn fits(shape: &str, value: &Value) -> Result<(), String> {
    let address = match shape.strip_prefix("./") {
        Some(other_file) => format!("{FOLDER}{other_file}"),
        None => format!("{FOLDER}{API}{shape}"),
    };
    let registry = Registry::new()
        .add(format!("{FOLDER}{API}"), brook_api())
        .and_then(|registry| registry.add(format!("{FOLDER}{REPLY_EVENTS}"), reply_events()))
        .and_then(|registry| registry.prepare())
        .expect("the API's files form one registry");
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
    for (name, schema) in brook_api()["components"]["schemas"].as_object().unwrap() {
        let shape = format!("#/components/schemas/{name}");
        for example in schema["examples"].as_array().into_iter().flatten() {
            assert_eq!(fits(&shape, example), Ok(()), "{name}");
            let mut extended = example.clone();
            extended["unknown"] = json!(1);
            assert!(
                fits(&shape, &extended).is_err(),
                "{name} takes unknown fields"
            );
        }
    }
}
