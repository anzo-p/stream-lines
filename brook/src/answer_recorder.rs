//! Saves an answer to its conversation, whether or not anyone still reads the reply.

use std::time::Duration;

use tokio::time::sleep;
use tracing::{info, warn};

use uuid::Uuid;

use crate::{
    auth::AuthenticatedUser,
    clients::dynamodb::{ConversationStore, SavedConversation, StoreError},
    conversation::{AddedAnswer, Answer, AnswerIds, Conversation, MessageFailure, Turn},
    fingerprints::Fingerprints,
    reply_stream::ReplyStreamEvent,
};

const ATTEMPTS: usize = 5;
const PAUSE_BETWEEN_ATTEMPTS: Duration = Duration::from_millis(300);

pub(crate) struct AnswerRecorder {
    store: ConversationStore,
    user: AuthenticatedUser,
    answer_ids: AnswerIds,
    answer: Answer,
    sent_to_tug: Option<SentToTug>,
}

pub(crate) struct SentToTug {
    pub(crate) prompt: String,
    pub(crate) turns: Vec<Turn>,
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
            sent_to_tug: None,
        }
    }

    pub(crate) fn fingerprinting(mut self, sent_to_tug: SentToTug) -> Self {
        self.sent_to_tug = Some(sent_to_tug);
        self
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

    pub(crate) async fn save(&mut self, failure: Option<MessageFailure>) -> Option<u64> {
        self.answer.failure = failure;
        for attempt in 1..=ATTEMPTS {
            match self.try_to_save().await {
                Ok(version) => return version,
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
        let AnswerIds {
            conversation_id,
            question_id,
            answer_id,
        } = self.answer_ids;
        let SavedConversation {
            mut conversation,
            mut fingerprints,
        } = self
            .store
            .get_with_fingerprints(&self.user, conversation_id)
            .await?;
        let tug_read_what_brook_recorded = self.sent_to_tug.as_ref().is_some_and(|sent| {
            sent.matches_recorded_branch(&conversation, &fingerprints, question_id)
        });
        match conversation.add_answer(question_id, self.answer.clone()) {
            AddedAnswer::Added => {}
            AddedAnswer::NoQuestion => return Err(StoreError::NotFound),
            AddedAnswer::AlreadyAnswered => return Ok(None),
            AddedAnswer::IdOfAnotherMessage => {
                warn!(
                    user = self.user.subject.as_str(),
                    "the answer's ID is another message's"
                );
                return Ok(None);
            }
        }
        if tug_read_what_brook_recorded {
            for id in [question_id, answer_id] {
                let message = conversation
                    .message(id)
                    .expect("the answer and its question");
                fingerprints.add(conversation_id, message);
            }
        }
        match self
            .store
            .save(&self.user, conversation, &fingerprints)
            .await
        {
            Err(StoreError::TooLong) => {
                info!(
                    user = self.user.subject.as_str(),
                    "the conversation is too long for the answer"
                );
                Ok(None)
            }
            saved => saved.map(Some),
        }
    }
}

impl SentToTug {
    fn matches_recorded_branch(
        &self,
        conversation: &Conversation,
        fingerprints: &Fingerprints,
        question_id: Uuid,
    ) -> bool {
        let Some(branch) = conversation.branch_to(question_id) else {
            return false;
        };
        let Some((question, earlier)) = branch.split_last() else {
            return false;
        };
        let finished_pairs: Vec<_> = earlier
            .chunks(2)
            .filter(|pair| {
                pair.last()
                    .is_some_and(|answer| answer.is_finished_answer())
            })
            .flatten()
            .collect();
        let Some(newest) = finished_pairs.len().checked_sub(self.turns.len()) else {
            return false;
        };
        question.text() == self.prompt
            && self
                .turns
                .iter()
                .zip(&finished_pairs[newest..])
                .all(|(turn, message)| {
                    turn.role == message.role()
                        && turn.content == message.text()
                        && fingerprints.recorded(conversation.id, message)
                })
    }
}
