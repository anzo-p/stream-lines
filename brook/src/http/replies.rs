use axum::{
    Json,
    http::{HeaderValue, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
};

use tokio::sync::mpsc;

use crate::{
    answer_recorder::AnswerRecorder,
    app_error::AppError,
    clients::{bedrock::ChatStream, tug::TugReplies},
    config::CONVERSATION_SETTINGS,
    conversation::MessageFailure,
    reply_events::{Reply, ReplyEvent},
};

use super::error_response::HttpError;

pub(super) enum Replies {
    Chat(ChatStream),
    Tug(TugReplies),
}

impl Replies {
    pub(super) async fn respond(
        self,
        stream: bool,
        recorder: Option<AnswerRecorder>,
    ) -> Result<Response, HttpError> {
        let events = self.run(recorder);
        let mut response = if stream {
            server_sent(events)
        } else {
            collected(events).await?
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

    /// Reads the reply in a task of its own, so that a recorder gets all of it even when the
    /// caller leaves. Ends with done or an error.
    fn run(mut self, mut recorder: Option<AnswerRecorder>) -> Events {
        let (sender, events) = mpsc::unbounded_channel();
        tokio::spawn(async move {
            loop {
                let mut event = self.next_event().await;
                if let Some(recorder) = &mut recorder {
                    match &mut event {
                        Ok(ReplyEvent::Done(done)) => {
                            done.conversation_version = recorder.save(None).await;
                        }
                        Ok(event) => recorder.note(event),
                        Err(error) => {
                            let (code, message) = error.clone().details();
                            let failure = MessageFailure {
                                code: code.into(),
                                message: message.into(),
                            };
                            recorder.save(Some(failure)).await;
                        }
                    }
                }
                let last = matches!(event, Ok(ReplyEvent::Done(_)) | Err(_));
                let caller_left = sender.send(event).is_err();
                if last || (caller_left && recorder.is_none()) {
                    break;
                }
            }
        });
        events
    }
}

type Events = mpsc::UnboundedReceiver<Result<ReplyEvent, AppError>>;

fn server_sent(mut replies: Events) -> Response {
    let events = async_stream::stream! {
        while let Some(event) = replies.recv().await {
            let event = match event {
                Ok(ReplyEvent::Unknown) => continue,
                Ok(event) => event,
                Err(error) => ReplyEvent::Error(HttpError::from(error).into_payload()),
            };
            yield event
                .name_and_data()
                .map(|(name, data)| Event::default().event(name).data(data));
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

async fn collected(mut replies: Events) -> Result<Response, HttpError> {
    let mut text = String::new();
    while let Some(event) = replies.recv().await {
        match event? {
            ReplyEvent::Delta(delta) => text.push_str(&delta.text),
            ReplyEvent::Done(done) => return Ok(Json(Reply { text, done }).into_response()),
            ReplyEvent::Progress(_) | ReplyEvent::Error(_) | ReplyEvent::Unknown => {}
        }
    }
    Err(AppError::UpstreamIncomplete.into())
}
