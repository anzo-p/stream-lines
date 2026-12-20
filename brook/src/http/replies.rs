use axum::{
    Json,
    http::{HeaderValue, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
};

use crate::{
    app_error::AppError,
    clients::{bedrock::ChatStream, tug::TugReplies},
    config::CONVERSATION_SETTINGS,
    reply_events::{Reply, ReplyEvent},
};

use super::error_response::HttpError;

pub(super) enum Replies {
    Chat(ChatStream),
    Tug(TugReplies),
}

impl Replies {
    pub(super) async fn respond(self, stream: bool) -> Result<Response, HttpError> {
        let mut response = if stream {
            self.server_sent()
        } else {
            self.collected().await?
        };
        response
            .headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        Ok(response)
    }

    async fn next_event(&mut self) -> Result<ReplyEvent, AppError> {
        Ok(match self {
            Self::Chat(stream) => stream.next_event().await?,
            Self::Tug(replies) => replies.next_event().await?,
        })
    }

    fn server_sent(mut self) -> Response {
        let events = async_stream::stream! {
            loop {
                let event = match self.next_event().await {
                    Ok(ReplyEvent::Unknown) => continue,
                    Ok(event) => event,
                    Err(error) => ReplyEvent::Error(HttpError::from(error).into_payload()),
                };
                let last = matches!(event, ReplyEvent::Done(_) | ReplyEvent::Error(_));
                yield event
                    .name_and_data()
                    .map(|(name, data)| Event::default().event(name).data(data));
                if last {
                    break;
                }
            }
        };
        Sse::new(events)
            .keep_alive(
                KeepAlive::new()
                    .interval(CONVERSATION_SETTINGS.stream_keepalive())
                    .text("keepalive"),
            )
            .into_response()
    }

    async fn collected(mut self) -> Result<Response, HttpError> {
        let mut text = String::new();
        loop {
            match self.next_event().await? {
                ReplyEvent::Delta(delta) => text.push_str(&delta.text),
                ReplyEvent::Done(done) => return Ok(Json(Reply { text, done }).into_response()),
                ReplyEvent::Progress(_) | ReplyEvent::Error(_) | ReplyEvent::Unknown => {}
            }
        }
    }
}
