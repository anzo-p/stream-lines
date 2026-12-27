use axum::{
    Json,
    extract::rejection::JsonRejection,
    http::{HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};

use crate::{
    auth::AuthError,
    clients::{
        bedrock::{ConverseStreamError, TitleError},
        cognito::DirectoryError,
        dynamodb::StoreError,
        tug::{PreferencesError, TugError},
    },
    config::{CONVERSATION_SETTINGS, failure_codes},
    domain::{reply_stream::Failure, shared_answer::NotShareable},
};

#[derive(Clone)]
pub(super) enum AppError {
    InvalidRequest(&'static str),
    InvalidMessages(&'static str),
    InvalidPrompt(usize),
    QuestionTooLong {
        max_messages: usize,
        max_chars: usize,
    },
    InvalidConversation(&'static str),
    ConversationTooLong(usize),
    ConversationNotFound,
    ConversationOutdated,
    ConversationsNotConfigured,
    NotShareable,
    NotRecorded,
    EmailNotVerified,
    SharedAnswerNotFound,
    NotSharedByYou,
    SharingNotConfigured,
    Unauthorized,
    InsufficientScope(String),
    Busy(&'static str),
    EquityResearchNotConfigured,
    EquityResearchOffline,
    UnsupportedEquityResearchModel,
    EquityResearchModelUnavailable,
    AnswerStopped,
    PreferencesNotConfigured,
    EncodeError,
    UpstreamTimeout(&'static str),
    UpstreamError(&'static str),
    UpstreamIncomplete,
    InvalidUpstreamReply(&'static str),
}

impl From<AppError> for Failure {
    fn from(error: AppError) -> Self {
        let codes = failure_codes();
        let (code, message) = match error {
            AppError::InvalidRequest(message) => ("invalid_request", message),
            AppError::InvalidMessages(message) => ("invalid_messages", message),
            AppError::InvalidPrompt(max_chars) => {
                return Self {
                    code: "invalid_prompt".into(),
                    message: format!("Provide a nonempty prompt of at most {max_chars} characters")
                        .into(),
                };
            }
            AppError::QuestionTooLong {
                max_messages,
                max_chars,
            } => {
                return Self {
                    code: "question_too_long".into(),
                    message:
                    format!(
                        "Send at most {max_messages} messages and {max_chars} characters. Leave out the oldest ones"
                    )
                    .into(),
                };
            }
            AppError::InvalidConversation(message) => ("invalid_conversation", message),
            AppError::ConversationTooLong(max_bytes) => {
                return Self {
                    code: codes.conversation_too_long.as_str().into(),
                    message: format!("A saved conversation can take at most {max_bytes} bytes")
                        .into(),
                };
            }
            AppError::ConversationNotFound => (
                codes.conversation_not_found.as_str(),
                "There is no such conversation. It may have been deleted or expired",
            ),
            AppError::ConversationOutdated => (
                codes.conversation_outdated.as_str(),
                "The conversation has changed elsewhere. Load it again",
            ),
            AppError::ConversationsNotConfigured => (
                "conversations_not_configured",
                "Conversations are not saved here",
            ),
            AppError::NotShareable => (
                "not_shareable",
                "Only a finished answer of equity research can be shared",
            ),
            AppError::NotRecorded => (
                "not_recorded",
                "Only an answer recorded as the agent gave it can be shared, after questions and answers recorded the same way",
            ),
            AppError::EmailNotVerified => (
                "email_not_verified",
                "Only a user with a verified email address can share an answer",
            ),
            AppError::SharedAnswerNotFound => (
                codes.shared_answer_not_found.as_str(),
                "This answer is not shared now. Sharing may have stopped, or expired",
            ),
            AppError::NotSharedByYou => (
                "not_shared_by_you",
                "Only the user who shared the answer can stop sharing it",
            ),
            AppError::SharingNotConfigured => {
                ("sharing_not_configured", "Answers are not shared here")
            }
            AppError::Unauthorized => (
                codes.unauthorized.as_str(),
                "Missing or invalid bearer token",
            ),
            AppError::InsufficientScope(scope) => {
                return Self {
                    code: "insufficient_scope".into(),
                    message: format!("The {scope} scope is required").into(),
                };
            }
            AppError::Busy(message) => ("busy", message),
            AppError::EquityResearchNotConfigured => (
                "equity_research_not_configured",
                "Equity research is not available here",
            ),
            AppError::EquityResearchOffline => (
                "equity_research_offline",
                "The equity research agent is not running. Try again later",
            ),
            AppError::UnsupportedEquityResearchModel => (
                codes.unsupported_model.as_str(),
                "Choose an equity research model in use",
            ),
            AppError::EquityResearchModelUnavailable => (
                codes.model_unavailable.as_str(),
                "The selected model is unavailable. Choose another model",
            ),
            AppError::AnswerStopped => (codes.stopped.as_str(), "Stopped"),
            AppError::PreferencesNotConfigured => (
                "preferences_not_configured",
                "Preferences are not kept here",
            ),
            AppError::EncodeError => ("encode_error", "Could not encode the Tug request"),
            AppError::UpstreamTimeout(message) => ("upstream_timeout", message),
            AppError::UpstreamError(message) => ("upstream_error", message),
            AppError::UpstreamIncomplete => (
                "upstream_incomplete",
                "Bedrock closed the stream before completing the response",
            ),
            AppError::InvalidUpstreamReply(message) => ("upstream_invalid", message),
        };
        Self {
            code: code.into(),
            message: message.into(),
        }
    }
}

impl From<ConverseStreamError> for AppError {
    fn from(error: ConverseStreamError) -> Self {
        match error {
            ConverseStreamError::EncodeMessages => {
                Self::InvalidMessages("Could not encode the turns")
            }
            ConverseStreamError::OpenTimeout => {
                Self::UpstreamTimeout("Bedrock took too long to open a stream")
            }
            ConverseStreamError::OpenFailed(_) => {
                Self::UpstreamError("Could not open a Bedrock stream")
            }
            ConverseStreamError::Timeout => Self::UpstreamTimeout("Bedrock response timed out"),
            ConverseStreamError::Interrupted(_) => {
                Self::UpstreamError("Bedrock interrupted the response")
            }
            ConverseStreamError::Incomplete => Self::UpstreamIncomplete,
        }
    }
}

impl From<TitleError> for AppError {
    fn from(error: TitleError) -> Self {
        match error {
            TitleError::EncodeQuestion => Self::InvalidRequest("Could not encode the question"),
            TitleError::Timeout => Self::UpstreamTimeout("Bedrock took too long to give a title"),
            TitleError::Failed(_) => Self::UpstreamError("Could not get a title from Bedrock"),
            TitleError::Empty => Self::InvalidUpstreamReply("Bedrock gave no title"),
        }
    }
}

impl From<TugError> for AppError {
    fn from(error: TugError) -> Self {
        match error {
            TugError::Offline => Self::EquityResearchOffline,
            TugError::Timeout => Self::UpstreamTimeout("Tug took too long to respond"),
            TugError::Encode => Self::EncodeError,
            TugError::UnsupportedModel => Self::UnsupportedEquityResearchModel,
            TugError::ModelUnavailable => Self::EquityResearchModelUnavailable,
            TugError::Throttled => Self::Busy("Tug is busy"),
            TugError::Stopped => Self::AnswerStopped,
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

impl From<PreferencesError> for AppError {
    fn from(error: PreferencesError) -> Self {
        match error {
            PreferencesError::NotConfigured => Self::PreferencesNotConfigured,
            PreferencesError::Failed => Self::UpstreamError("Could not forget the preferences"),
        }
    }
}

impl From<StoreError> for AppError {
    fn from(error: StoreError) -> Self {
        match error {
            StoreError::NotFound => Self::ConversationNotFound,
            StoreError::Outdated => Self::ConversationOutdated,
            StoreError::NotYours => Self::NotSharedByYou,
            StoreError::TooLong => {
                Self::ConversationTooLong(CONVERSATION_SETTINGS.saved_conversation.max_bytes)
            }
            StoreError::Failed => Self::UpstreamError("Could not reach the saved conversations"),
        }
    }
}

impl From<NotShareable> for AppError {
    fn from(refusal: NotShareable) -> Self {
        match refusal {
            NotShareable::NotAFinishedAnswerOfEquityResearch => Self::NotShareable,
            NotShareable::NotRecordedByBrook => Self::NotRecorded,
        }
    }
}

impl From<DirectoryError> for AppError {
    fn from(error: DirectoryError) -> Self {
        match error {
            DirectoryError::LookupFailed => {
                Self::UpstreamError("Could not look up the user who shares the answer")
            }
            DirectoryError::EmailNotVerified => Self::EmailNotVerified,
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

pub(super) struct HttpError {
    status: StatusCode,
    error: AppError,
}

impl HttpError {
    pub(super) fn invalid_request(rejection: JsonRejection, message: &'static str) -> Self {
        Self {
            status: rejection.status(),
            error: AppError::InvalidRequest(message),
        }
    }
}

impl From<AppError> for HttpError {
    fn from(error: AppError) -> Self {
        let status = match error {
            AppError::InvalidRequest(_)
            | AppError::InvalidMessages(_)
            | AppError::InvalidPrompt(_)
            | AppError::QuestionTooLong { .. }
            | AppError::InvalidConversation(_)
            | AppError::NotShareable
            | AppError::NotRecorded
            | AppError::UnsupportedEquityResearchModel => StatusCode::BAD_REQUEST,
            AppError::ConversationTooLong(_) => StatusCode::PAYLOAD_TOO_LARGE,
            AppError::ConversationNotFound | AppError::SharedAnswerNotFound => {
                StatusCode::NOT_FOUND
            }
            AppError::ConversationOutdated | AppError::AnswerStopped => StatusCode::CONFLICT,
            AppError::Unauthorized => StatusCode::UNAUTHORIZED,
            AppError::InsufficientScope(_)
            | AppError::EmailNotVerified
            | AppError::NotSharedByYou => StatusCode::FORBIDDEN,
            AppError::Busy(_)
            | AppError::EquityResearchNotConfigured
            | AppError::ConversationsNotConfigured
            | AppError::SharingNotConfigured
            | AppError::EquityResearchOffline
            | AppError::EquityResearchModelUnavailable
            | AppError::PreferencesNotConfigured => StatusCode::SERVICE_UNAVAILABLE,
            AppError::EncodeError => StatusCode::INTERNAL_SERVER_ERROR,
            AppError::UpstreamTimeout(_) => StatusCode::GATEWAY_TIMEOUT,
            AppError::UpstreamError(_)
            | AppError::UpstreamIncomplete
            | AppError::InvalidUpstreamReply(_) => StatusCode::BAD_GATEWAY,
        };
        Self { status, error }
    }
}

impl IntoResponse for HttpError {
    fn into_response(self) -> Response {
        let status = self.status;
        let mut response = (status, Json(Failure::from(self.error))).into_response();
        if status == StatusCode::UNAUTHORIZED {
            response
                .headers_mut()
                .insert(header::WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
        }
        response
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reports_the_prompt_limit_from_validation() {
        let error = HttpError::from(AppError::InvalidPrompt(123));
        assert_eq!(error.status, StatusCode::BAD_REQUEST);
        assert_eq!(
            serde_json::to_value(Failure::from(error.error)).unwrap(),
            json!({"code": "invalid_prompt", "message": "Provide a nonempty prompt of at most 123 characters"}),
        );
    }
}
