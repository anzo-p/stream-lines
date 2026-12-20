use std::borrow::Cow;

use crate::{
    auth::AuthError,
    clients::{bedrock::ChatStreamError, dynamodb::StoreError, tug::TugError},
};

#[derive(Clone)]
pub(crate) enum AppError {
    InvalidRequest(&'static str),
    InvalidMessages(&'static str),
    InvalidPrompt(usize),
    ChatTooLong {
        max_messages: usize,
        max_chars: usize,
    },
    InvalidConversation(&'static str),
    ConversationTooLong(usize),
    ConversationNotFound,
    ConversationOutdated,
    ConversationsNotConfigured,
    Unauthorized,
    InsufficientScope(String),
    Busy(&'static str),
    TugNotConfigured,
    TugOffline,
    UnsupportedTugModel,
    TugModelUnavailable,
    EncodeError,
    UpstreamTimeout(&'static str),
    UpstreamError(&'static str),
    UpstreamIncomplete,
    InvalidUpstreamReply(&'static str),
}

impl AppError {
    pub(crate) fn details(self) -> (&'static str, Cow<'static, str>) {
        let (code, message) = match self {
            Self::InvalidRequest(message) => ("invalid_request", message),
            Self::InvalidMessages(message) => ("invalid_messages", message),
            Self::InvalidPrompt(max_chars) => {
                return (
                    "invalid_prompt",
                    format!("Provide a nonempty prompt of at most {max_chars} characters").into(),
                );
            }
            Self::ChatTooLong {
                max_messages,
                max_chars,
            } => {
                return (
                    "chat_too_long",
                    format!(
                        "Send at most {max_messages} messages and {max_chars} characters. Leave out the oldest ones"
                    )
                    .into(),
                );
            }
            Self::InvalidConversation(message) => ("invalid_conversation", message),
            Self::ConversationTooLong(max_bytes) => {
                return (
                    "conversation_too_long",
                    format!("A saved conversation can take at most {max_bytes} bytes").into(),
                );
            }
            Self::ConversationNotFound => (
                "conversation_not_found",
                "There is no such conversation. It may have been deleted or expired",
            ),
            Self::ConversationOutdated => (
                "conversation_outdated",
                "The conversation has changed elsewhere. Load it again",
            ),
            Self::ConversationsNotConfigured => (
                "conversations_not_configured",
                "Conversations are not saved here",
            ),
            Self::Unauthorized => ("unauthorized", "Missing or invalid bearer token"),
            Self::InsufficientScope(scope) => {
                return (
                    "insufficient_scope",
                    format!("The {scope} scope is required").into(),
                );
            }
            Self::Busy(message) => ("busy", message),
            Self::TugNotConfigured => ("tug_not_configured", "Market data is not available here"),
            Self::TugOffline => ("tug_offline", "Tug is not running. Try again later"),
            Self::UnsupportedTugModel => ("unsupported_model", "Choose an enabled Tug model alias"),
            Self::TugModelUnavailable => (
                "model_unavailable",
                "The selected model is unavailable. Choose another model",
            ),
            Self::EncodeError => ("encode_error", "Could not encode the Tug request"),
            Self::UpstreamTimeout(message) => ("upstream_timeout", message),
            Self::UpstreamError(message) => ("upstream_error", message),
            Self::UpstreamIncomplete => (
                "upstream_incomplete",
                "Bedrock closed the stream before completing the response",
            ),
            Self::InvalidUpstreamReply(message) => ("upstream_invalid", message),
        };
        (code, message.into())
    }
}

impl From<ChatStreamError> for AppError {
    fn from(error: ChatStreamError) -> Self {
        match error {
            ChatStreamError::EncodeMessages => {
                Self::InvalidMessages("Could not encode chat messages")
            }
            ChatStreamError::OpenTimeout => {
                Self::UpstreamTimeout("Bedrock took too long to open a stream")
            }
            ChatStreamError::OpenFailed(_) => {
                Self::UpstreamError("Could not open a Bedrock stream")
            }
            ChatStreamError::Timeout => Self::UpstreamTimeout("Bedrock response timed out"),
            ChatStreamError::Interrupted(_) => {
                Self::UpstreamError("Bedrock interrupted the response")
            }
            ChatStreamError::Incomplete => Self::UpstreamIncomplete,
        }
    }
}

impl From<TugError> for AppError {
    fn from(error: TugError) -> Self {
        match error {
            TugError::Offline => Self::TugOffline,
            TugError::Timeout => Self::UpstreamTimeout("Tug took too long to respond"),
            TugError::Encode => Self::EncodeError,
            TugError::UnsupportedModel => Self::UnsupportedTugModel,
            TugError::ModelUnavailable => Self::TugModelUnavailable,
            TugError::Throttled => Self::Busy("Tug is busy"),
            TugError::InvocationFailed(_) => Self::UpstreamError("Could not invoke Tug"),
            TugError::Interrupted => Self::UpstreamError("Tug response was interrupted"),
            TugError::ReplyTooLarge => {
                Self::InvalidUpstreamReply("Tug response exceeded the size limit")
            }
            TugError::InvalidReply => {
                Self::InvalidUpstreamReply("Tug returned an invalid response")
            }
        }
    }
}

impl From<StoreError> for AppError {
    fn from(error: StoreError) -> Self {
        match error {
            StoreError::NotFound => Self::ConversationNotFound,
            StoreError::Outdated => Self::ConversationOutdated,
            StoreError::Failed => Self::UpstreamError("Could not reach the saved conversations"),
        }
    }
}

impl From<AuthError> for AppError {
    fn from(error: AuthError) -> Self {
        match error {
            AuthError::InvalidToken | AuthError::InvalidClaims => Self::Unauthorized,
            AuthError::InsufficientScope(scope) => Self::InsufficientScope(scope),
        }
    }
}
