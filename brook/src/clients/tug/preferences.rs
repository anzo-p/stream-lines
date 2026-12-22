use aws_sdk_bedrockagentcore::{error::ProvideErrorMetadata, types::MemoryRecordDeleteInput};
use tracing::{info, warn};

use crate::{auth::AuthenticatedUser, config::CONVERSATION_SETTINGS};

use super::{EquityResearchAgent, user_ids::actor_id};

/// The most that one AgentCore call lists or deletes.
const RECORDS_PER_CALL: usize = 100;
/// Bounds the work of one request, far above the few preferences that AgentCore keeps of a user.
const MAX_LISTED_PAGES: usize = 20;

pub(crate) enum PreferencesError {
    NotConfigured,
    Failed,
}

impl EquityResearchAgent {
    /// Deletes all that AgentCore Memory has noted of the user's preferences.
    pub(crate) async fn forget_preferences(
        &self,
        user: &AuthenticatedUser,
    ) -> Result<(), PreferencesError> {
        let memory_id = self
            .preferences_memory_id
            .as_deref()
            .ok_or(PreferencesError::NotConfigured)?;
        let namespace = CONVERSATION_SETTINGS
            .preferences
            .namespace
            .replace("{actorId}", &actor_id(&self.session_key, user));
        let failed = |error_code: &str| {
            warn!(
                user = user.subject.as_str(),
                error_code, "Could not forget preferences"
            );
            PreferencesError::Failed
        };

        let mut records = Vec::new();
        let mut next_token = None;
        for _ in 0..MAX_LISTED_PAGES {
            let page = self
                .client
                .list_memory_records()
                .memory_id(memory_id)
                .namespace(&namespace)
                .max_results(RECORDS_PER_CALL as i32)
                .set_next_token(next_token)
                .send()
                .await
                .map_err(|error| failed(error.code().unwrap_or("transport")))?;
            records.extend(page.memory_record_summaries().iter().map(|record| {
                MemoryRecordDeleteInput::builder()
                    .memory_record_id(record.memory_record_id())
                    .namespace(&namespace)
                    .build()
                    .expect("a listed record has an ID")
            }));
            next_token = page.next_token().map(str::to_owned);
            if next_token.is_none() {
                break;
            }
        }

        for batch in records.chunks(RECORDS_PER_CALL) {
            let deleted = self
                .client
                .batch_delete_memory_records()
                .memory_id(memory_id)
                .set_records(Some(batch.to_vec()))
                .send()
                .await
                .map_err(|error| failed(error.code().unwrap_or("transport")))?;
            if !deleted.failed_records().is_empty() {
                return Err(failed("records_not_deleted"));
            }
        }
        if next_token.is_some() {
            // The next request goes on where this one stopped.
            return Err(failed("more_records_than_one_request_deletes"));
        }
        info!(
            user = user.subject.as_str(),
            forgotten = records.len(),
            "Forgot preferences"
        );
        Ok(())
    }
}
