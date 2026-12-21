//! Saves an answer to its conversation, whether or not anyone still reads the reply.

use std::time::Duration;

use tokio::time::sleep;
use tracing::{info, warn};

use crate::{
    auth::AuthenticatedUser,
    clients::dynamodb::{ConversationStore, StoreError},
    conversation::{AddedAnswer, Answer, AnswerIds, MessageFailure},
    reply_stream::ReplyStreamEvent,
};

const ATTEMPTS: usize = 5;
const PAUSE_BETWEEN_ATTEMPTS: Duration = Duration::from_millis(300);

pub(crate) struct AnswerRecorder {
    store: ConversationStore,
    user: AuthenticatedUser,
    answer_ids: AnswerIds,
    answer: Answer,
}

impl AnswerRecorder {
    pub(crate) fn new(
        store: ConversationStore,
        user: AuthenticatedUser,
        answer_ids: AnswerIds,
    ) -> Self {
        let answer = Answer::new(answer_ids.answer_id);
        Self {
            store,
            user,
            answer_ids,
            answer,
        }
    }

    pub(crate) fn note(&mut self, event: &ReplyStreamEvent) {
        match event {
            ReplyStreamEvent::Progress(progress) => {
                self.answer.progress.push(progress.message.clone())
            }
            ReplyStreamEvent::Delta(delta) => self.answer.text.push_str(&delta.text),
            ReplyStreamEvent::Done(_) | ReplyStreamEvent::Error(_) | ReplyStreamEvent::Unknown => {}
        }
    }

    /// Returns the conversation's new version, or None if the answer was not saved.
    pub(crate) async fn save(&mut self, failure: Option<MessageFailure>) -> Option<u64> {
        self.answer.failure = failure;
        for attempt in 1..=ATTEMPTS {
            match self.try_to_save().await {
                Ok(version) => return version,
                // Bridge saves the question while it asks, so it can arrive after a quick answer.
                Err(StoreError::NotFound | StoreError::Outdated) if attempt < ATTEMPTS => {
                    sleep(PAUSE_BETWEEN_ATTEMPTS).await;
                }
                Err(error) => {
                    warn!(
                        user = self.user.subject.as_str(),
                        ?error,
                        "answer not saved"
                    );
                    return None;
                }
            }
        }
        None
    }

    async fn try_to_save(&self) -> Result<Option<u64>, StoreError> {
        let mut conversation = self
            .store
            .get(&self.user, self.answer_ids.conversation_id)
            .await?;
        match conversation.add_answer(self.answer_ids.question_id, self.answer.clone()) {
            AddedAnswer::Added => self.store.save(&self.user, conversation).await.map(Some),
            AddedAnswer::NoQuestion => Err(StoreError::NotFound),
            AddedAnswer::AlreadyAnswered => Ok(None),
            AddedAnswer::TooLong => {
                info!(
                    user = self.user.subject.as_str(),
                    "the conversation is too long for the answer"
                );
                Ok(None)
            }
        }
    }
}
