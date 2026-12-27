mod answer_recorder;
mod conversations;
mod equity_research;
mod errors;
mod guards;
mod language_model;
mod reply_stream;
mod shared_answers;
mod titles;
mod turns;

use std::{future::Future, io, sync::Arc};

use axum::{Router, extract::DefaultBodyLimit, http::StatusCode, middleware, routing::get};
use tokio::net::TcpListener;

pub(crate) use guards::ConversationAccess;
pub(crate) use shared_answers::Sharing;

use crate::{
    clients::{bedrock::LanguageModel, dynamodb::ConversationStore, tug::EquityResearchAgent},
    config::CONVERSATION_SETTINGS,
};

pub(crate) async fn serve(
    listener: TcpListener,
    language_model: LanguageModel,
    equity_research_agent: Option<EquityResearchAgent>,
    conversations: Option<ConversationStore>,
    sharing: Option<Sharing>,
    access: ConversationAccess,
    shutdown: impl Future<Output = ()> + Send + 'static,
) -> io::Result<()> {
    axum::serve(
        listener,
        router(
            language_model,
            equity_research_agent,
            conversations,
            sharing,
            access,
        ),
    )
    .with_graceful_shutdown(shutdown)
    .await
}

fn router(
    language_model: LanguageModel,
    equity_research_agent: Option<EquityResearchAgent>,
    conversations: Option<ConversationStore>,
    sharing: Option<Sharing>,
    access: ConversationAccess,
) -> Router {
    let api = language_model::router(language_model.clone(), conversations.clone())
        .merge(titles::router(language_model))
        .merge(equity_research::router(
            equity_research_agent,
            conversations.clone(),
        ))
        .merge(conversations::router(conversations))
        .merge(shared_answers::router(sharing))
        .route_layer(middleware::from_fn_with_state(
            Arc::new(access),
            guards::require_conversation_access,
        ));
    api.layer(DefaultBodyLimit::max(
        CONVERSATION_SETTINGS.max_request_bytes(),
    ))
    .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
    .layer(middleware::from_fn(guards::add_security_headers))
}

#[cfg(test)]
pub(crate) mod tests {
    use axum::{
        body::Body,
        http::{Method, Request, header},
        response::Response,
    };
    use serde_json::Value;
    use tower::ServiceExt;

    use crate::{
        api_contract::{assert_reply_fits_api, conversations_api},
        auth::tests::{TOKEN, fixed_key},
        clients::dynamodb::tests::DynamoDbFixture,
        domain::conversation::tests::example,
    };

    use super::{guards::tests::language_model, shared_answers::tests::sharing, *};

    pub(crate) struct Brook(Router);

    impl Brook {
        pub(crate) fn with(conversations: Option<ConversationStore>) -> Self {
            Self::serving(conversations, None)
        }

        pub(crate) fn serving(
            conversations: Option<ConversationStore>,
            sharing: Option<Sharing>,
        ) -> Self {
            Self::of(None, conversations, sharing)
        }

        pub(crate) fn answering(
            agent: EquityResearchAgent,
            conversations: Option<ConversationStore>,
        ) -> Self {
            Self::of(Some(agent), conversations, None)
        }

        pub(crate) fn answering_and_sharing(
            agent: EquityResearchAgent,
            table: &DynamoDbFixture,
        ) -> Self {
            Self::of(Some(agent), Some(table.store()), Some(sharing(table)))
        }

        pub(crate) fn titling(language_model: LanguageModel) -> Self {
            Self::built(language_model, None, None, None)
        }

        fn of(
            agent: Option<EquityResearchAgent>,
            conversations: Option<ConversationStore>,
            sharing: Option<Sharing>,
        ) -> Self {
            Self::built(language_model(), agent, conversations, sharing)
        }

        fn built(
            language_model: LanguageModel,
            agent: Option<EquityResearchAgent>,
            conversations: Option<ConversationStore>,
            sharing: Option<Sharing>,
        ) -> Self {
            let access = ConversationAccess {
                authorizer: fixed_key(),
                token_header: header::AUTHORIZATION,
            };
            Self(router(
                language_model,
                agent,
                conversations,
                sharing,
                access,
            ))
        }

        pub(crate) async fn send_unchecked(
            &self,
            token: &str,
            method: Method,
            path: &str,
            body: impl Into<Body>,
        ) -> Response {
            let request = Request::builder()
                .method(&method)
                .uri(path)
                .header(header::AUTHORIZATION, format!("Bearer {token}"))
                .header(header::CONTENT_TYPE, "application/json")
                .body(body.into())
                .unwrap();
            self.0.clone().oneshot(request).await.unwrap()
        }

        pub(crate) async fn call_for_text(
            &self,
            token: &str,
            method: Method,
            path: &str,
            body: impl Into<Body>,
        ) -> (u16, String) {
            let response = self.send_unchecked(token, method.clone(), path, body).await;
            checked_against_api(method, path, response).await
        }

        pub(crate) async fn call(
            &self,
            token: &str,
            method: Method,
            path: &str,
            body: impl Into<Body>,
        ) -> (u16, Value) {
            let (status, body) = self.call_for_text(token, method, path, body).await;
            (status, serde_json::from_str(&body).unwrap_or(Value::Null))
        }

        pub(crate) async fn call_without_token(&self, method: Method, path: &str) -> (u16, Value) {
            let request = Request::builder()
                .method(&method)
                .uri(path)
                .body(Body::empty())
                .unwrap();
            let response = self.0.clone().oneshot(request).await.unwrap();
            let (status, body) = checked_against_api(method, path, response).await;
            (status, serde_json::from_str(&body).unwrap_or(Value::Null))
        }

        pub(crate) async fn get(&self, token: &str, path: &str) -> (u16, Value) {
            self.call(token, Method::GET, path, "").await
        }

        pub(crate) async fn put(&self, token: &str, conversation: &Value) -> (u16, Value) {
            let body = conversation.to_string();
            self.call(token, Method::PUT, &address(conversation), body)
                .await
        }

        pub(crate) async fn post(&self, token: &str, path: &str, body: &Value) -> (u16, Value) {
            self.call(token, Method::POST, path, body.to_string()).await
        }
    }

    async fn checked_against_api(method: Method, path: &str, response: Response) -> (u16, String) {
        let status = response.status().as_u16();
        let body = axum::body::to_bytes(response.into_body(), 1 << 20)
            .await
            .unwrap();
        let body = String::from_utf8(body.to_vec()).unwrap();
        assert_reply_fits_api(method.as_str(), path, status, &body);
        (status, body)
    }

    pub(crate) fn address(conversation: &Value) -> String {
        format!("/v1/conversations/{}", conversation["id"].as_str().unwrap())
    }

    #[tokio::test]
    async fn serves_every_call_that_the_protocol_describes_and_only_with_a_token() {
        let table = DynamoDbFixture::default();
        let brook = Brook::serving(Some(table.store()), Some(sharing(&table)));
        let api = conversations_api();
        let mut calls = 0;
        for (path, operations) in api["paths"].as_object().unwrap() {
            let path = path.replace("{id}", example()["id"].as_str().unwrap());
            for name in operations.as_object().unwrap().keys() {
                if name == "parameters" {
                    continue;
                }
                let method = Method::from_bytes(name.to_uppercase().as_bytes()).unwrap();
                let (status, reply) = brook.call(TOKEN, method.clone(), &path, "{}").await;
                let answered_by_brook = status < 300 || reply["code"].is_string();
                assert!(answered_by_brook, "{name} {path}: {status}");
                let (status, _) = brook.call_without_token(method, &path).await;
                assert_eq!(status, 401, "{name} {path}");
                calls += 1;
            }
        }
        assert_eq!(calls, 14);
    }
}
