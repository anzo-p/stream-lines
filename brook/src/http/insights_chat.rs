use axum::{
    Extension, Json, Router,
    extract::{State, rejection::JsonRejection},
    http::{HeaderValue, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
    routing::post,
};
use serde::{Deserialize, Serialize};

use crate::{
    app_error::AppError,
    auth::AuthenticatedUser,
    clients::tug::{InsightsChat, TugEvent, TugReplies},
    conversation::CONVERSATION,
};

use super::error_response::HttpError;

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
    #[serde(default)]
    stream: bool,
}

#[derive(Serialize)]
struct Progress {
    message: String,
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
    let max_chars = CONVERSATION.max_prompt_chars;
    if request.prompt.trim().is_empty() || request.prompt.chars().count() > max_chars {
        return Err(AppError::InvalidPrompt(max_chars).into());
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
    let replies = tug
        .start(
            &user,
            &request.prompt,
            request.model.as_deref(),
            request.stream,
        )
        .await
        .map_err(AppError::from)?;
    let mut response = if request.stream {
        sse_reply(replies)
    } else {
        json_reply(replies).await?
    };
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    Ok(response)
}

fn sse_reply(mut replies: TugReplies) -> Response {
    let events = async_stream::stream! {
        loop {
            match replies.next_event().await.map_err(AppError::from) {
                Ok(TugEvent::Progress(message)) => {
                    yield Event::default().event("progress").json_data(Progress { message });
                }
                Ok(TugEvent::Answer(reply)) => {
                    yield Event::default().event("answer").json_data(reply);
                    break;
                }
                Err(error) => {
                    yield Event::default().event("error").json_data(HttpError::from(error).into_payload());
                    break;
                }
            }
        }
    };
    Sse::new(events)
        .keep_alive(
            KeepAlive::new()
                .interval(CONVERSATION.stream_keepalive())
                .text("keepalive"),
        )
        .into_response()
}

async fn json_reply(mut replies: TugReplies) -> Result<Response, HttpError> {
    loop {
        if let TugEvent::Answer(reply) = replies.next_event().await.map_err(AppError::from)? {
            return Ok(Json(reply).into_response());
        }
    }
}
