use crate::{
    app_error::AppError,
    config::{CONVERSATION_SETTINGS, TurnLimits},
    conversation::{Role, Turn},
};

/// Checks a question, the last of the messages, and the turns before it against the limits of
/// its mode.
pub(super) fn check_turns(messages: &[Turn], limits: &TurnLimits) -> Result<(), AppError> {
    let turns_alternate_from_user = messages.iter().enumerate().all(|(index, message)| {
        matches!(
            (index % 2, &message.role),
            (0, Role::User) | (1, Role::Assistant)
        )
    });
    let ends_with_user = messages.len() % 2 == 1;
    if !turns_alternate_from_user
        || !ends_with_user
        || messages
            .iter()
            .any(|message| message.content.trim().is_empty())
    {
        return Err(AppError::InvalidMessages(
            "Provide nonempty messages that alternate between user and assistant, starting and ending with a user message",
        ));
    }
    let max_question_chars = CONVERSATION_SETTINGS.max_prompt_chars;
    if messages.iter().any(|message| {
        matches!(message.role, Role::User) && message.content.chars().count() > max_question_chars
    }) {
        return Err(AppError::InvalidPrompt(max_question_chars));
    }
    let chars: usize = messages
        .iter()
        .map(|message| message.content.chars().count())
        .sum();
    if messages.len() > limits.max_messages || chars > limits.max_chars {
        return Err(AppError::QuestionTooLong {
            max_messages: limits.max_messages,
            max_chars: limits.max_chars,
        });
    }
    Ok(())
}
