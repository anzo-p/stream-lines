use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    routing::post,
};
use serde::{Deserialize, Serialize};

use crate::{
    app_error::AppError, auth::AuthenticatedUser, clients::bedrock::LanguageModel,
    config::CONVERSATION_SETTINGS,
};

use super::error_response::HttpError;

pub(super) fn router(language_model: LanguageModel) -> Router {
    Router::new()
        .route("/v1/titles", post(title))
        .with_state(language_model)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct QuestionToTitle {
    question: String,
}

#[derive(Serialize)]
struct Title {
    title: String,
}

async fn title(
    State(language_model): State<LanguageModel>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<QuestionToTitle>, JsonRejection>,
) -> Result<Json<Title>, HttpError> {
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a question")
    })?;
    let max_chars = CONVERSATION_SETTINGS.max_prompt_chars;
    if request.question.trim().is_empty() || request.question.chars().count() > max_chars {
        return Err(AppError::InvalidPrompt(max_chars).into());
    }
    let title = language_model
        .title(&user, request.question)
        .await
        .map_err(AppError::from)?;
    Ok(Json(Title { title }))
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use crate::{
        api_contract::example, auth::tests::TOKEN, clients::tests::aws_answered_by,
        http::tests::Brook,
    };

    use super::*;

    const TITLES: &str = "/v1/titles";

    /// Brook with a language model that replies as `reply` does to each Converse request.
    fn brook_with_model(reply: impl Fn(&Value) -> (u16, Value) + Send + Sync + 'static) -> Brook {
        let aws = aws_answered_by(move |operation, request| {
            assert_eq!(operation, "converse");
            reply(request)
        });
        let client = aws_sdk_bedrockruntime::Client::new(&aws);
        Brook::titling(LanguageModel::new(client, "fixture-model".into()))
    }

    fn model_reply(text: &str) -> (u16, Value) {
        let reply = json!({
            "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 120, "outputTokens": 9, "totalTokens": 129},
            "metrics": {"latencyMs": 300},
        });
        (200, reply)
    }

    #[tokio::test]
    async fn titles_the_question_as_the_settings_ask() {
        let question = example("QuestionToTitle");
        let expected = example("Title");
        let asked = question["question"].clone();
        let brook = brook_with_model(move |request| {
            let settings = &CONVERSATION_SETTINGS.titles;
            assert_eq!(request["system"], json!([{"text": settings.instruction}]));
            assert_eq!(request["inferenceConfig"]["maxTokens"], settings.max_tokens);
            assert_eq!(request["messages"][0]["content"][0]["text"], asked);
            model_reply("Title: \"Microsoft Revenue and Net Income 2025.\"")
        });

        assert_eq!(brook.post(TOKEN, TITLES, &question).await, (200, expected));
    }

    #[tokio::test]
    async fn refuses_a_blank_or_too_long_question_without_asking_the_model() {
        let brook = brook_with_model(|_| panic!("the model was asked"));
        let too_long = "q".repeat(CONVERSATION_SETTINGS.max_prompt_chars + 1);
        for question in ["  ".to_owned(), too_long] {
            let (status, reply) = brook
                .post(TOKEN, TITLES, &json!({"question": question}))
                .await;
            assert_eq!(
                (status, reply["code"].as_str()),
                (400, Some("invalid_prompt"))
            );
        }
    }

    #[tokio::test]
    async fn tells_when_the_model_fails_or_gives_no_title() {
        let question = example("QuestionToTitle");
        let failing = brook_with_model(|_| {
            (
                400,
                json!({"__type": "ValidationException", "message": "Malformed"}),
            )
        });
        let (status, reply) = failing.post(TOKEN, TITLES, &question).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (502, Some("upstream_error"))
        );

        let silent = brook_with_model(|_| model_reply(" \"\" "));
        let (status, reply) = silent.post(TOKEN, TITLES, &question).await;
        assert_eq!(
            (status, reply["code"].as_str()),
            (502, Some("upstream_invalid"))
        );
    }
}
