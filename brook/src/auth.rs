use std::{
    collections::HashMap,
    time::{Duration, Instant},
};

use anyhow::{Context, ensure};
use jsonwebtoken::{
    Algorithm, DecodingKey, Validation, decode, decode_header,
    errors::Error,
    jwk::{JwkSet, KeyAlgorithm},
};
use serde::Deserialize;
use tokio::sync::{Mutex, RwLock};
use tracing::warn;

const MIN_TIME_BETWEEN_KEY_FETCHES: Duration = Duration::from_secs(60);
const KEY_FETCH_TIMEOUT: Duration = Duration::from_secs(5);

pub struct Authorizer {
    keys: SigningKeys,
    validation: Validation,
    client_id: String,
    scope: String,
}

enum SigningKeys {
    Fixed(DecodingKey),
    Published(PublishedKeys),
}

struct PublishedKeys {
    url: String,
    http: reqwest::Client,
    by_id: RwLock<HashMap<String, DecodingKey>>,
    last_fetch: Mutex<Instant>,
    refetch_after: Duration,
}

#[derive(Clone)]
pub(crate) struct AuthenticatedUser {
    pub(crate) issuer: String,
    pub(crate) subject: String,
}

#[derive(Deserialize)]
struct AccessClaims {
    iss: String,
    sub: String,
    client_id: String,
    token_use: String,
    #[serde(default)]
    scope: String,
}

pub(crate) enum AuthError {
    InvalidToken,
    InvalidClaims,
    InsufficientScope(String),
}

impl Authorizer {
    pub fn with_key(
        public_key: &[u8],
        issuer: &str,
        client_id: String,
        scope: String,
    ) -> Result<Self, Error> {
        let key = DecodingKey::from_rsa_pem(public_key)?;
        Ok(Self::new(SigningKeys::Fixed(key), issuer, client_id, scope))
    }

    pub async fn with_published_keys(
        issuer: &str,
        client_id: String,
        scope: String,
    ) -> anyhow::Result<Self> {
        let url = format!("{}/.well-known/jwks.json", issuer.trim_end_matches('/'));
        Self::with_keys_from(url, issuer, client_id, scope, MIN_TIME_BETWEEN_KEY_FETCHES).await
    }

    async fn with_keys_from(
        url: String,
        issuer: &str,
        client_id: String,
        scope: String,
        refetch_after: Duration,
    ) -> anyhow::Result<Self> {
        let keys = PublishedKeys::fetch_first(url, refetch_after).await?;
        Ok(Self::new(
            SigningKeys::Published(keys),
            issuer,
            client_id,
            scope,
        ))
    }

    fn new(keys: SigningKeys, issuer: &str, client_id: String, scope: String) -> Self {
        let mut validation = Validation::new(Algorithm::RS256);
        validation.set_required_spec_claims(&["exp", "iss", "sub"]);
        validation.set_issuer(&[issuer]);
        let cognito_access_tokens_have_audience = false;
        validation.validate_aud = cognito_access_tokens_have_audience;
        validation.validate_nbf = true;
        validation.leeway = 0;
        Self {
            keys,
            validation,
            client_id,
            scope,
        }
    }

    pub(crate) async fn authorize(&self, token: &str) -> Result<AuthenticatedUser, AuthError> {
        let key = self
            .keys
            .for_token(token)
            .await
            .ok_or(AuthError::InvalidToken)?;
        let claims = decode::<AccessClaims>(token, &key, &self.validation)
            .map_err(|_| AuthError::InvalidToken)?
            .claims;
        if claims.token_use != "access"
            || claims.client_id != self.client_id
            || claims.sub.trim().is_empty()
        {
            return Err(AuthError::InvalidClaims);
        }
        if !claims
            .scope
            .split_ascii_whitespace()
            .any(|scope| scope == self.scope)
        {
            return Err(AuthError::InsufficientScope(self.scope.clone()));
        }
        Ok(AuthenticatedUser {
            issuer: claims.iss,
            subject: claims.sub,
        })
    }
}

impl SigningKeys {
    async fn for_token(&self, token: &str) -> Option<DecodingKey> {
        match self {
            Self::Fixed(key) => Some(key.clone()),
            Self::Published(keys) => keys.get_or_refetch(&decode_header(token).ok()?.kid?).await,
        }
    }
}

impl PublishedKeys {
    async fn fetch_first(url: String, refetch_after: Duration) -> anyhow::Result<Self> {
        let http = reqwest::Client::builder()
            .timeout(KEY_FETCH_TIMEOUT)
            .build()
            .context("build the HTTP client for the token issuer's keys")?;
        let by_id = fetch_rs256_keys_by_id(&http, &url)
            .await
            .with_context(|| format!("fetch the token issuer's keys from {url}"))?;
        Ok(Self {
            url,
            http,
            by_id: RwLock::new(by_id),
            last_fetch: Mutex::new(Instant::now()),
            refetch_after,
        })
    }

    async fn get_or_refetch(&self, key_id: &str) -> Option<DecodingKey> {
        let known = self.known(key_id).await;
        if known.is_some() {
            return known;
        }
        let mut last_fetch = self.last_fetch.lock().await;
        let fetched_while_waiting = self.known(key_id).await;
        if fetched_while_waiting.is_some() {
            return fetched_while_waiting;
        }
        if last_fetch.elapsed() < self.refetch_after {
            return None;
        }
        *last_fetch = Instant::now();
        match fetch_rs256_keys_by_id(&self.http, &self.url).await {
            Ok(keys) => *self.by_id.write().await = keys,
            Err(error) => warn!(
                error = format!("{error:#}"),
                "could not fetch the token issuer's keys"
            ),
        }
        self.known(key_id).await
    }

    async fn known(&self, key_id: &str) -> Option<DecodingKey> {
        self.by_id.read().await.get(key_id).cloned()
    }
}

async fn fetch_rs256_keys_by_id(
    http: &reqwest::Client,
    url: &str,
) -> anyhow::Result<HashMap<String, DecodingKey>> {
    let set: JwkSet = http
        .get(url)
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;
    let keys: HashMap<_, _> = set
        .keys
        .iter()
        .filter(|jwk| matches!(jwk.common.key_algorithm, None | Some(KeyAlgorithm::RS256)))
        .filter_map(|jwk| Some((jwk.common.key_id.clone()?, DecodingKey::from_jwk(jwk).ok()?)))
        .collect();
    ensure!(!keys.is_empty(), "the issuer publishes no RS256 keys");
    Ok(keys)
}

#[cfg(test)]
pub(crate) mod tests {
    use std::sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    };

    use axum::{Router, routing::get};
    use tokio::net::TcpListener;

    use super::*;

    pub(crate) const ISSUER: &str = "https://brook.test";
    pub(crate) const CLIENT_ID: &str = "brook-test";
    const SCOPE: &str = "brook/conversations";
    // The test tokens were signed with a disposable key.
    pub(crate) const PUBLIC_KEY: &[u8] = br"-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA29reA4yXA1oA4EltY5Fs
i/cmPNohCiblkOAAVvhf1u1xw1Tf0j3HOXRtfrj/m72CB+qZhEbZ/9rrQZ7J/732
rUbt9YnSx40YvUfW99MzdOzpGyjPoM7Ikil+WBqfz1PCSUcjGFKo9yVD6Qqp1cFu
zK22r4tjm5mXmQQWVOsEbUO+Ohw1AdVnNCXHDDFG9iT934zQ7xpKHWut8xRlmyWu
1TGWCBCN3XYxIjjVjRRNMJ+EcyJJEN74LKSlY0uPl8D3gKJDTyZIr6olpTtetWKs
7HICkorAKCwj3PErM5V3WyW/7EClR77VTWEHwpv6IEpX264dctp3a7RN3FyZz9Cw
ewIDAQAB
-----END PUBLIC KEY-----
";
    pub(crate) const PUBLIC_KEY_AS_JWKS: &str = r#"{"keys":[{"kty":"RSA","alg":"RS256","use":"sig","kid":"test-key","e":"AQAB","n":"29reA4yXA1oA4EltY5Fsi_cmPNohCiblkOAAVvhf1u1xw1Tf0j3HOXRtfrj_m72CB-qZhEbZ_9rrQZ7J_732rUbt9YnSx40YvUfW99MzdOzpGyjPoM7Ikil-WBqfz1PCSUcjGFKo9yVD6Qqp1cFuzK22r4tjm5mXmQQWVOsEbUO-Ohw1AdVnNCXHDDFG9iT934zQ7xpKHWut8xRlmyWu1TGWCBCN3XYxIjjVjRRNMJ-EcyJJEN74LKSlY0uPl8D3gKJDTyZIr6olpTtetWKs7HICkorAKCwj3PErM5V3WyW_7EClR77VTWEHwpv6IEpX264dctp3a7RN3FyZz9Cwew"}]}"#;
    pub(crate) const TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJq",
        "ZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jb252ZXJzYXRpb25zIGJy",
        "b29rL3JlYWQiLCJleHAiOjQxMDI0NDQ4MDB9.n90rdk4dyh5D6-x46u5PFSNANegQyM_wi_m9qjZ",
        "gixP16SD6Zz6_b4hxBiCosPhejoZGCKFkGH78XDUAxYH1pOnPgvo_4adNH_SOgkbUKBmrcV_a0VQ",
        "pvyD7_nrJedMLF5dzbT2klm5m6U7rOwomHOHpMnHk2cfZdQBA7xr-NNrCj0HE57OKNCLwDQUPYE_",
        "J7B5lJakcWzzP5YVSzCy2Dwy7pvztsnRIgflbTcEiHrQZoX0APif_MjcWAv63L6ukhE8gj6m3vkA",
        "DkuXfjpy1Exjpe5fOHAa8N9OFFB_OCz9lXj9Q5wyjh1x6xFVDhDHsyzqHPtowl4_THrT5fk5vQw",
    );
    pub(crate) const REFRESHED_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJq",
        "ZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jb252ZXJzYXRpb25zIGJy",
        "b29rL3JlYWQiLCJleHAiOjQxMDI1MzEyMDB9.ZUeRIaHMA2yDbVa1w-_5xpQTTtcUdZ7zHGM6JSE",
        "2dJVY_meOuch7V6CevRErQ0Yy-HuXnyTtvcP7FW8cZtGwMP-zOQzJZbDBsA-NJfzKV511ErtH9h8",
        "kQPbjh_3a4VPpw3-tggWE50In3YlgUBXwlauHpls8270h5Kv0Am9oDgU5Q4AcZRBUNuj9huQoFd2",
        "4h94dfjtM0DErmnklYa7JhIot4i8pMRGTpzjBtZMSCdcGXeZoZdl7b87Tu53GpObpbOp53gG61hu",
        "tw_KRowfEYiMRRGrDnWtXIoAVWsCNQAEiSj9g-1vn7ugXIDntSI0JTrbV0hNnc7xcVtYbQT8upw",
    );
    pub(crate) const OTHER_USER_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoiYW5vdGhlci10",
        "ZXN0LXN1YmplY3QiLCJ0b2tlbl91c2UiOiJhY2Nlc3MiLCJzY29wZSI6ImJyb29rL2NvbnZlcnNh",
        "dGlvbnMgYnJvb2svcmVhZCIsImV4cCI6NDEwMjQ0NDgwMH0.CXTcD7r9ws7dUI53f-aXmFJt8ewa",
        "oeipVCnWvKJ4LIGCAQrzUy1MlKnI3i1RC5Ak_wJ8fe8CNZqp-S6GDZoGi3BlsFN_NGnlbE1YshQN",
        "9N5k4HLf5TXuJyo9HOvXH8wNmzYw9DrbudvX8R0c_ycOHJBT1og-Qv3AVGRx225bPdcByPCXyDPf",
        "Lqjcqjjtm7Y-K0zpnUmp1GlZKtxcG-0R9wrCbU85Fc6QKHTO1QvrRiPA1pVUO1SUX6Idb-ImdGjN",
        "FOoCODccbiNYKQqFq0nHnIkaSj5m35oGq2Oq-2dtjxZ1u4E66gns0EtTFh49ZW1uVS5o5sdP0lr-",
        "InTvCqVUPA",
    );
    pub(crate) const UNKNOWN_KEY_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6Im90aGVyLWtleSJ9.eyJpc3MiOiJodHR",
        "wczovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJ",
        "qZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jb252ZXJzYXRpb25zIGJ",
        "yb29rL3JlYWQiLCJleHAiOjQxMDI0NDQ4MDB9.GmIcjzHlkDWgnQmvoh4vZbADfp154JF0HylRjR",
        "4dmcTdvtb2xdHbGB8Dbr1NB0wgI27mrqBWy1V8A8u2N-ieoZf1QGJkAq-BaL8J0RJNZ6hACQUDkU",
        "8LKob-0sp2cq3LfKRiAcndhlDjsT37JDGx_fBg_2eH9sQRFAzSYPgCf-pc-74r9BqSdpltEcqvkm",
        "1OH1C1lnjBIPzgPRDn8_5zmUB7aYdYs3Z9LfM9t6dETwoK2rVpJR16e-R5sXhHdn7HUt6S7jtmMf",
        "7j7nNDMkyTu4X7V2jpgPgpNxqOlvQaUcQOj1RD7h7x6SAddRnhHI6LJ8WLyNg-oskBLyRXXmiIgA",
    );

    pub(crate) fn fixed_key() -> Authorizer {
        with_key(ISSUER, CLIENT_ID, SCOPE)
    }

    pub(crate) fn user(subject: &str) -> AuthenticatedUser {
        AuthenticatedUser {
            issuer: ISSUER.into(),
            subject: subject.into(),
        }
    }

    fn with_key(issuer: &str, client_id: &str, scope: &str) -> Authorizer {
        Authorizer::with_key(PUBLIC_KEY, issuer, client_id.to_owned(), scope.to_owned()).unwrap()
    }

    async fn published_keys(url: String, refetch_after: Duration) -> anyhow::Result<Authorizer> {
        Authorizer::with_keys_from(
            url,
            ISSUER,
            CLIENT_ID.to_owned(),
            SCOPE.to_owned(),
            refetch_after,
        )
        .await
    }

    async fn issuer_counting_key_fetches() -> (String, Arc<AtomicUsize>) {
        let fetches = Arc::new(AtomicUsize::new(0));
        let counter = fetches.clone();
        let app = Router::new().route(
            "/.well-known/jwks.json",
            get(move || {
                counter.fetch_add(1, Ordering::SeqCst);
                async { PUBLIC_KEY_AS_JWKS }
            }),
        );
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!(
            "http://{}/.well-known/jwks.json",
            listener.local_addr().unwrap()
        );
        tokio::spawn(async move { axum::serve(listener, app).await });
        (url, fetches)
    }

    #[tokio::test]
    async fn requires_the_exact_scope_in_a_valid_access_token() {
        let authorizer = fixed_key();

        let user = authorizer
            .authorize(TOKEN)
            .await
            .unwrap_or_else(|_| panic!("the signed token should be authorized"));
        assert_eq!(user.issuer, ISSUER);
        assert_eq!(user.subject, "test-subject");
        assert!(matches!(
            with_key(ISSUER, CLIENT_ID, "brook/cha").authorize(TOKEN).await,
            Err(AuthError::InsufficientScope(scope)) if scope == "brook/cha"
        ));
    }

    #[tokio::test]
    async fn rejects_invalid_signatures_and_claims() {
        let authorizer = fixed_key();
        let (payload, signature) = TOKEN.rsplit_once('.').unwrap();
        let replacement = if signature.starts_with('A') { 'B' } else { 'A' };
        let altered = format!("{payload}.{replacement}{}", &signature[1..]);

        assert!(matches!(
            authorizer.authorize(&altered).await,
            Err(AuthError::InvalidToken)
        ));
        assert!(matches!(
            with_key("https://other.test", CLIENT_ID, SCOPE)
                .authorize(TOKEN)
                .await,
            Err(AuthError::InvalidToken)
        ));
        assert!(matches!(
            with_key(ISSUER, "different-client", SCOPE)
                .authorize(TOKEN)
                .await,
            Err(AuthError::InvalidClaims)
        ));
    }

    #[tokio::test]
    async fn checks_tokens_against_the_keys_that_the_issuer_publishes() {
        let (url, fetches) = issuer_counting_key_fetches().await;
        let authorizer = published_keys(url, MIN_TIME_BETWEEN_KEY_FETCHES)
            .await
            .unwrap();

        let user = authorizer
            .authorize(TOKEN)
            .await
            .unwrap_or_else(|_| panic!("a token signed with a published key should be authorized"));
        assert_eq!(user.subject, "test-subject");
        assert_eq!(fetches.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn fetches_the_keys_again_for_an_unknown_key_at_most_once_a_while() {
        let (url, fetches) = issuer_counting_key_fetches().await;
        let waits = published_keys(url.clone(), MIN_TIME_BETWEEN_KEY_FETCHES)
            .await
            .unwrap();
        for _ in 0..3 {
            assert!(matches!(
                waits.authorize(UNKNOWN_KEY_TOKEN).await,
                Err(AuthError::InvalidToken)
            ));
        }
        assert_eq!(fetches.load(Ordering::SeqCst), 1, "fetched only at start");

        let refetches = published_keys(url, Duration::ZERO).await.unwrap();
        assert!(matches!(
            refetches.authorize(UNKNOWN_KEY_TOKEN).await,
            Err(AuthError::InvalidToken)
        ));
        assert_eq!(
            fetches.load(Ordering::SeqCst),
            3,
            "fetched at start, and again for the unknown key"
        );
    }

    #[tokio::test]
    async fn refuses_to_start_without_the_issuer_keys() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!(
            "http://{}/.well-known/jwks.json",
            listener.local_addr().unwrap()
        );
        drop(listener);

        assert!(
            published_keys(url, MIN_TIME_BETWEEN_KEY_FETCHES)
                .await
                .is_err()
        );
    }
}
