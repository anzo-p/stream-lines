use axum::{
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
    clients::{bedrock::ConverseStream, tug::TugReplyStream},
    config::CONVERSATION_SETTINGS,
    conversation::MessageFailure,
    reply_stream::ReplyStreamEvent,
};

use super::error_response::HttpError;

pub(super) enum ReplyStream {
    LanguageModel(ConverseStream),
    EquityResearch(TugReplyStream),
}

impl ReplyStream {
    pub(super) fn respond(self, recorder: Option<AnswerRecorder>) -> Response {
        let mut response = server_sent(self.run(recorder));
        response
            .headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        response
    }

    async fn next_event(&mut self) -> Result<ReplyStreamEvent, AppError> {
        Ok(match self {
            Self::LanguageModel(stream) => stream.next_event().await?,
            Self::EquityResearch(stream) => stream.next_event().await?,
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
                        Ok(ReplyStreamEvent::Done(done)) => {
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
                let last = matches!(event, Ok(ReplyStreamEvent::Done(_)) | Err(_));
                let caller_left = sender.send(event).is_err();
                if last || (caller_left && recorder.is_none()) {
                    break;
                }
            }
        });
        events
    }
}

type Events = mpsc::UnboundedReceiver<Result<ReplyStreamEvent, AppError>>;

fn server_sent(mut received: Events) -> Response {
    let events = async_stream::stream! {
        while let Some(event) = received.recv().await {
            let event = match event {
                Ok(ReplyStreamEvent::Unknown) => continue,
                Ok(event) => event,
                Err(error) => ReplyStreamEvent::Error(HttpError::from(error).into_payload()),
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
