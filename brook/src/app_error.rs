use std::borrow::Cow;

use crate::{
    auth::AuthError,
    clients::{bedrock::ChatStreamError, tug::TugError},
};

pub(crate) enum AppError {
    InvalidRequest(&'static str),
    InvalidMessages(&'static str),
    InvalidPrompt(usize),
    ChatTooLong {
        max_messages: usize,
        max_chars: usize,
    },
    Unauthorized,
    InsufficientScope,
    Busy(&'static str),
    Forbidden,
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
            Self::Unauthorized => ("unauthorized", "Missing or invalid bearer token"),
            Self::InsufficientScope => ("insufficient_scope", "The brook/chat scope is required"),
            Self::Busy(message) => ("busy", message),
            Self::Forbidden => ("forbidden", "Forbidden"),
            Self::TugNotConfigured => (
                "tug_not_configured",
                "Set TUG_RUNTIME_ARN or TUG_RUNTIME_ARN_PARAMETER and restart Brook",
            ),
            Self::TugOffline => ("tug_offline", "Tug is not running. Try again later"),
            Self::UnsupportedTugModel => ("unsupported_model", "Choose an enabled Tug model alias"),
            Self::TugModelUnavailable => (
                "model_unavailable",
                "The selected Tug model is unavailable. Check Bedrock model access or choose another model",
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
            ChatStreamError::Busy => Self::Busy("Too many active chat streams"),
            ChatStreamError::OpenTimeout => {
                Self::UpstreamTimeout("Bedrock took too long to open a stream")
            }
            ChatStreamError::OpenFailed => Self::UpstreamError("Could not open a Bedrock stream"),
            ChatStreamError::Timeout => Self::UpstreamTimeout("Bedrock response timed out"),
            ChatStreamError::Interrupted => Self::UpstreamError("Bedrock interrupted the response"),
            ChatStreamError::Incomplete => Self::UpstreamIncomplete,
        }
    }
}

impl From<TugError> for AppError {
    fn from(error: TugError) -> Self {
        match error {
            TugError::Busy => Self::Busy("Too many active market-data requests"),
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

impl From<AuthError> for AppError {
    fn from(error: AuthError) -> Self {
        match error {
            AuthError::InvalidToken | AuthError::InvalidClaims => Self::Unauthorized,
            AuthError::InsufficientScope => Self::InsufficientScope,
        }
    }
}
