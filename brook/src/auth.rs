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
    const SCOPE: &str = "brook/chat";
    // The test tokens were signed with a disposable key.
    pub(crate) const PUBLIC_KEY: &[u8] = br"-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtPVACaK1MwVGlpdCif1c
9dttewkLNH+djcgSADH30Ssmk8H6AgH1ZNA/YQKIPosQHhKAvKkL5V2Cxmah1as3
TWhzHqcbzVbUfIu3uURTsWtQ1ZQwhLxaB+945Ki0YBngVGHKQwWrB8R1h6lRsPq1
7N1yEpciwr+Y4UjJ43iDyQddPk+uNmbv7+I6c6CvPFJjp5hwUEpOWGJKaCB29Xqt
YLF8I/Aw/lULTF2ErCSw43JaxPq9Eu3OYEPX98HVYj1gZ8Rd+VE/i5UlOacoRO38
p5pig8hRO6s7dzijx9fjya3CS4zgvnoIRnY8J61s2jnpIO+njfUpey+w9IiYB3wI
zwIDAQAB
-----END PUBLIC KEY-----
";
    pub(crate) const PUBLIC_KEY_AS_JWKS: &str = r#"{"keys":[{"kty":"RSA","alg":"RS256","use":"sig","kid":"test-key","e":"AQAB","n":"tPVACaK1MwVGlpdCif1c9dttewkLNH-djcgSADH30Ssmk8H6AgH1ZNA_YQKIPosQHhKAvKkL5V2Cxmah1as3TWhzHqcbzVbUfIu3uURTsWtQ1ZQwhLxaB-945Ki0YBngVGHKQwWrB8R1h6lRsPq17N1yEpciwr-Y4UjJ43iDyQddPk-uNmbv7-I6c6CvPFJjp5hwUEpOWGJKaCB29XqtYLF8I_Aw_lULTF2ErCSw43JaxPq9Eu3OYEPX98HVYj1gZ8Rd-VE_i5UlOacoRO38p5pig8hRO6s7dzijx9fjya3CS4zgvnoIRnY8J61s2jnpIO-njfUpey-w9IiYB3wIzw"}]}"#;
    pub(crate) const TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJq",
        "ZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jaGF0IGJyb29rL3JlYWQi",
        "LCJleHAiOjQxMDI0NDQ4MDB9.dbn5ZG9-J7wiEV3CGn2WqwIMWxhapj-190cPqdRbytBc4SuEIRY",
        "IZG-42vb3xTpHP5YHDqNcKISKFlE-NVmGlK2F9PsTgSRlJWqkJBlUl_lQwAPTvIstpGn04Fm5Zq8",
        "OSXUsM2PGXwqapfdkfrkJwKEYwGPZIMZBUMIKiO2v2zGFKED8ph-cBNKGmdzSFnI64vZVYg7LTeS",
        "5ilQIiXLBgch3w4n9xRKALwBFdRX2-ZMiV8uRZp7mXJBcChX-cffzi1ll7KGrkenYAZcO8TStvmX",
        "mXbGz1D-DsPUx_oYsUGhg9w0InRs6Lh0Kyef2cT_2YOAX7p-q5VpbcxErLg5GSw",
    );
    pub(crate) const REFRESHED_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJq",
        "ZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jaGF0IGJyb29rL3JlYWQi",
        "LCJleHAiOjQxMDI1MzEyMDB9.GrxJSfYTj1ydDbLxTQYVt6x6PXRkCVxDYzA4_4ccfRA_JKkHx4k",
        "SD_OjhvV69LY9uif88o9qg_F2I0KKWEZ2IaK0Ou4YV71ByHZnxbH2pRF2N8fwDKsecHQOSKC71LG",
        "VdIOlQIICb-WE6QfM0yoRZu5Dajt_hmudXafUolV55sr8SHPRSzmjDqX6DUm7uGNFQC68w0Qtgo4",
        "JnEvFJLstq6oEP7GU50fZQBA-fS5kI4nIs2KgFDjW40AJ68FbSGo3uhdpeb8U7ytmdykEBH4QcZC",
        "xoAWxa3ubXVVKnQjAWvmQJjhdVoT4OU7dZ5q5BtsHc2ZgIYmgIdJupa-mfvS1mA",
    );
    pub(crate) const OTHER_USER_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6InRlc3Qta2V5In0.eyJpc3MiOiJodHRw",
        "czovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoiYW5vdGhlci10",
        "ZXN0LXN1YmplY3QiLCJ0b2tlbl91c2UiOiJhY2Nlc3MiLCJzY29wZSI6ImJyb29rL2NoYXQgYnJv",
        "b2svcmVhZCIsImV4cCI6NDEwMjQ0NDgwMH0.WHLGenJZW6zPBiCjegKtNw5SySCrCnsdDAyMttUJ",
        "OMywUV2zC6FmxGhHdmynRu4bD33Zj1cwUWjaIdDcKe_yHOTWRHqv0_bOJ-rp7UnY5nl7-eU5gbvb",
        "HB6KDDT5bV-bJcc8F_TVu6ZjMw4EUgSHw-Wzahhi2y47HwnbaYWIBtOjE4wnawePGLqAuQTQbs7_",
        "YB4lzHj1rKCBVgnvC4tXTW0O0jMaqLBIOr_ZgJ-_z6j5YBPoH3kvQLybqyRywl7wTbEsAc8ZBmEo",
        "p2-OYdHYszASkMXP4FsmFxQVNHSFoNfREsdXifFh6KYMi0de8zCfqTGy4-83Dbjw4blpThMqRA",
    );
    pub(crate) const UNKNOWN_KEY_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6Im90aGVyLWtleSJ9.eyJpc3MiOiJodHR",
        "wczovL2Jyb29rLnRlc3QiLCJjbGllbnRfaWQiOiJicm9vay10ZXN0Iiwic3ViIjoidGVzdC1zdWJ",
        "qZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJicm9vay9jaGF0IGJyb29rL3JlYWQ",
        "iLCJleHAiOjQxMDI0NDQ4MDB9.YyPUD_4Wxl0n1S_twRfQ9Hai1qPyx9KL737DIvjOBmPdaN1hrq",
        "LxfiYkYfYYjNBHCIMP72ueUnp-opTbZFWcpk0A1hTZ9oV6QkJ_7IRfVZmu2aJM0mEGL7jCEsKeVC",
        "u0X_nTIfRGTtF7fPvFL1VcJ63o0zX43-O0cFm5Zl2hqvc7YdOTbC8tvti2VZKTvebXVuUSZfHkxw",
        "8HLmux7sFejc3iy2PpKrae56O1FwuOpOiZkcgk0_UT_NV1S8oFoqp7qqlOfVwoBkQPIqiCXlgFDN",
        "I7M5JQq5S4ar-AdyFCCdezKiNk13wD0Xsd5FpXrqWqIjhQWIQsQZwdLt4JkC03eg",
    );

    pub(crate) fn fixed_key() -> Authorizer {
        with_key(ISSUER, CLIENT_ID, SCOPE)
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
