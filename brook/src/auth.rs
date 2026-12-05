use jsonwebtoken::{Algorithm, DecodingKey, Validation, decode, errors::Error};
use serde::Deserialize;

pub struct Authorizer {
    key: DecodingKey,
    validation: Validation,
    client_id: String,
}

#[derive(Deserialize)]
struct AccessClaims {
    sub: String,
    client_id: String,
    token_use: String,
    #[serde(default)]
    scope: String,
}

pub(crate) enum AuthError {
    InvalidToken,
    InvalidClaims,
    InsufficientScope,
}

impl Authorizer {
    pub fn new(
        public_key: &[u8],
        issuer: &str,
        audience: &str,
        client_id: String,
    ) -> Result<Self, Error> {
        let key = DecodingKey::from_rsa_pem(public_key)?;
        let mut validation = Validation::new(Algorithm::RS256);
        validation.set_required_spec_claims(&["exp", "iss", "aud", "sub"]);
        validation.set_issuer(&[issuer]);
        validation.set_audience(&[audience]);
        validation.validate_nbf = true;
        validation.leeway = 0;

        Ok(Self {
            key,
            validation,
            client_id,
        })
    }

    pub(crate) fn authorize(&self, token: &str, required_scope: &str) -> Result<(), AuthError> {
        let claims = decode::<AccessClaims>(token, &self.key, &self.validation)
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
            .any(|scope| scope == required_scope)
        {
            return Err(AuthError::InsufficientScope);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ISSUER: &str = "https://brook.test";
    const AUDIENCE: &str = "https://brook.test/api";
    const CLIENT_ID: &str = "brook-test";
    // The token was signed with a disposable test key.
    const PUBLIC_KEY: &[u8] = br"-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAwNT7CfqUYd4WqwFKf7QR
S/XvXXJTmU07zP6yjV979LF70Euf5FYsnH2uyY7xyyMGT0CWcyfMRSwUYj7jTtlj
2hrOBqa8j4SXWvfTUykkwzTi36lP+BAGB1g6ef3PPdjXLjhB52Z2fU3fmefa0VgT
B5xyCtCw0cnZAPyuIEU/d/jDuVDyKcBsQ40K4w8dPmb0eLg2jTzW2AunrYTmLITf
VNSRs7ShH2m0xqyS7ItJg9sGdaTX7Ak7xUzXGCeIQgg+eaPBO221wvDNR2sDxbSy
YnfQ4gkIL6AfesvFp4dVF5cyQuNJs6okeguz3j1tDR996dJRrLmYrHLlm9ncQdbM
lwIDAQAB
-----END PUBLIC KEY-----
";
    const TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJodHRwczovL2Jyb29rLnRlc3QiLCJ",
        "hdWQiOiJodHRwczovL2Jyb29rLnRlc3QvYXBpIiwiY2xpZW50X2lkIjoiYnJvb2stdGVzdCIsInN",
        "1YiI6InRlc3Qtc3ViamVjdCIsInRva2VuX3VzZSI6ImFjY2VzcyIsInNjb3BlIjoiYnJvb2svY2h",
        "hdCBicm9vay9yZWFkIiwiZXhwIjo0MTAyNDQ0ODAwfQ.G9cIragr5mUSdssTixj4Wtvl6eXgLsG2",
        "aF6Qru15P0wEifLzd2HdhBjr-dYvxNa9ad0k8gEf8JtsXRu7qyAXVoWKJO07RU-OpthYHUzlwm2g",
        "dclJZ1GiLbJ6Hczvyvei4k8O1kq3pX6eZSpTi1OBs7F5-gK7GbaPUOEKjcbP3Z3eGp5n2ynBYer1",
        "m4e6WWzb7LF91tpwyYL7SlF884tmtjr1HM9mv6Po85h0_hKa6KRme7GN12StQ5uxad5CwMubg2IL",
        "quSux8_MSWlO7EGp2hgXJo2Aq4tIMRce9qmcrsWl_RQj8g0SwrHfkFX0UumZVopglK5l99FnfzJs",
        "UVY-MQ",
    );

    #[test]
    fn requires_the_exact_scope_in_a_valid_access_token() {
        let authorizer =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, CLIENT_ID.to_owned()).unwrap();

        assert!(authorizer.authorize(TOKEN, "brook/chat").is_ok());
        assert!(matches!(
            authorizer.authorize(TOKEN, "brook/cha"),
            Err(AuthError::InsufficientScope)
        ));
    }

    #[test]
    fn rejects_invalid_signatures_and_claims() {
        let authorizer =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, CLIENT_ID.to_owned()).unwrap();
        let (payload, signature) = TOKEN.rsplit_once('.').unwrap();
        let replacement = if signature.starts_with('A') { 'B' } else { 'A' };
        let altered = format!("{payload}.{replacement}{}", &signature[1..]);

        assert!(matches!(
            authorizer.authorize(&altered, "brook/chat"),
            Err(AuthError::InvalidToken)
        ));

        let wrong_issuer = Authorizer::new(
            PUBLIC_KEY,
            "https://other.test",
            AUDIENCE,
            CLIENT_ID.to_owned(),
        )
        .unwrap();
        assert!(matches!(
            wrong_issuer.authorize(TOKEN, "brook/chat"),
            Err(AuthError::InvalidToken)
        ));

        let wrong_audience = Authorizer::new(
            PUBLIC_KEY,
            ISSUER,
            "https://other.test/api",
            CLIENT_ID.to_owned(),
        )
        .unwrap();
        assert!(matches!(
            wrong_audience.authorize(TOKEN, "brook/chat"),
            Err(AuthError::InvalidToken)
        ));

        let wrong_client =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, "different-client".to_owned()).unwrap();
        assert!(matches!(
            wrong_client.authorize(TOKEN, "brook/chat"),
            Err(AuthError::InvalidClaims)
        ));
    }
}
