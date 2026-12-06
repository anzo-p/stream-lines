use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    http::header,
    response::{IntoResponse, Response},
    routing::post,
};
use serde::Deserialize;

use crate::{app_error::AppError, auth::AuthenticatedUser, clients::tug::InsightsChat};

use super::error_response::HttpError;

const MAX_PROMPT_CHARS: usize = 4000;

pub(super) fn router(tug: Option<InsightsChat>) -> Router {
    Router::new()
        .route("/v1/market-data/chat", post(reply))
        .with_state(tug)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MarketDataRequest {
    prompt: String,
    model: Option<String>,
}

async fn reply(
    State(tug): State<Option<InsightsChat>>,
    Extension(user): Extension<AuthenticatedUser>,
    payload: Result<Json<MarketDataRequest>, JsonRejection>,
) -> Result<Response, HttpError> {
    let tug = tug.ok_or(AppError::TugNotConfigured)?;
    let Json(request) = payload.map_err(|error| {
        HttpError::invalid_request(error, "Expected a JSON body containing a prompt")
    })?;
    if request.prompt.trim().is_empty() || request.prompt.chars().count() > MAX_PROMPT_CHARS {
        return Err(AppError::InvalidPrompt(MAX_PROMPT_CHARS).into());
    }
    if let Some(model) = &request.model
        && (model.is_empty()
            || model.len() > 32
            || !model
                .bytes()
                .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-'))
    {
        return Err(AppError::UnsupportedTugModel.into());
    }
    let reply = tug
        .invoke(&user, &request.prompt, request.model.as_deref())
        .await
        .map_err(AppError::from)?;
    Ok(([(header::CACHE_CONTROL, "no-store")], Json(reply)).into_response())
}
