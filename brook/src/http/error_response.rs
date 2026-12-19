use std::borrow::Cow;

use axum::{
    Json,
    extract::rejection::JsonRejection,
    http::{HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde::Serialize;

use crate::app_error::AppError;

pub(super) struct HttpError {
    status: StatusCode,
    error: AppError,
}

#[derive(Serialize)]
pub(super) struct ErrorBody {
    code: &'static str,
    message: Cow<'static, str>,
}

impl HttpError {
    pub(super) fn invalid_request(rejection: JsonRejection, message: &'static str) -> Self {
        Self {
            status: rejection.status(),
            error: AppError::InvalidRequest(message),
        }
    }

    pub(super) fn into_payload(self) -> ErrorBody {
        let (code, message) = self.error.details();
        ErrorBody { code, message }
    }
}

impl From<AppError> for HttpError {
    fn from(error: AppError) -> Self {
        let status = match error {
            AppError::InvalidRequest(_)
            | AppError::InvalidMessages(_)
            | AppError::InvalidPrompt(_)
            | AppError::ChatTooLong { .. }
            | AppError::UnsupportedTugModel => StatusCode::BAD_REQUEST,
            AppError::Unauthorized => StatusCode::UNAUTHORIZED,
            AppError::InsufficientScope(_) | AppError::Forbidden => StatusCode::FORBIDDEN,
            AppError::Busy(_)
            | AppError::TugNotConfigured
            | AppError::TugOffline
            | AppError::TugModelUnavailable => StatusCode::SERVICE_UNAVAILABLE,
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
        let mut response = (status, Json(self.into_payload())).into_response();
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
            serde_json::to_value(error.into_payload()).unwrap(),
            json!({"code": "invalid_prompt", "message": "Provide a nonempty prompt of at most 123 characters"}),
        );
    }
}
