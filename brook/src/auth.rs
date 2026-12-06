use jsonwebtoken::{Algorithm, DecodingKey, Validation, decode, errors::Error};
use serde::Deserialize;

pub struct Authorizer {
    key: DecodingKey,
    validation: Validation,
    client_id: String,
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

    pub(crate) fn authorize(
        &self,
        token: &str,
        required_scope: &str,
    ) -> Result<AuthenticatedUser, AuthError> {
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
        Ok(AuthenticatedUser {
            issuer: claims.iss,
            subject: claims.sub,
        })
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) const ISSUER: &str = "https://brook.test";
    pub(crate) const AUDIENCE: &str = "https://brook.test/api";
    pub(crate) const CLIENT_ID: &str = "brook-test";
    // The test tokens were signed with a disposable key.
    pub(crate) const PUBLIC_KEY: &[u8] = br"-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA1GPmJtnERnr5vzrE/oL/
u/GiFGV4MeG91qfQp29F0ItubzfMabCuS8rLznoJB7oePr0YIgGmU6CASVDIblc3
KTtviguT1SyrCOyMEexFvX9hZrfLRccVhv8vnYt9oytKpRPNR0YWmIjnYgC63u6O
v+28dKtz3dU74H+pL5IACBSedNrPgH03sU1xQAJHyKc6nFeUx7potGEN8uu541Qi
0csKaWsc+ZBdONkkJXP0TiVMuNqNOf8JpOqhs6FB4a0tlalFSTb8KLhtN30OJyYG
E9NfWY/ytdeoNOI2K5llW2rOcaecj7mcZxDxtgY6spP5vh7IooUEg1sQLVGpQDRW
DQIDAQAB
-----END PUBLIC KEY-----
";
    pub(crate) const TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJodHRwczovL2Jyb29rLnRlc3QiLCJ",
        "hdWQiOiJodHRwczovL2Jyb29rLnRlc3QvYXBpIiwiY2xpZW50X2lkIjoiYnJvb2stdGVzdCIsInN",
        "1YiI6InRlc3Qtc3ViamVjdCIsInRva2VuX3VzZSI6ImFjY2VzcyIsInNjb3BlIjoiYnJvb2svY2h",
        "hdCBicm9vay9yZWFkIiwiZXhwIjo0MTAyNDQ0ODAwfQ.09_tMPnPKGNl4Jpv_6HY36mgtKHRgesL",
        "89cljigirgf9WNcAvcVHrW_J2JC_hUtcd9fc2JzFqIJZj4Z7FkMMLGvjhienpL5Kx_GBFga60s4W",
        "tjW2tSBk9gRBNpqc7M5gj7F2g_-vS-HiC4m4SKGTCkmfR52p-iLZySRTMNFr-u46r6qnssXSn6zR",
        "d8eTn0ftaqXF-TRUeU22BiWtK_t3Q2pcAJYX5YZ2HyJO6udRbbNED3ck4delaHOyv0XvEEE4q2Az",
        "hdVWoUgn5S7sYTFJCBiHMxatkUJxbHvs9GnkA-X2oqTvUBX5Jd1kYkLbeGwhOdPmLJ0ie6oZhh1D",
        "OA87Fg",
    );
    pub(crate) const REFRESHED_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJodHRwczovL2Jyb29rLnRlc3QiLCJ",
        "hdWQiOiJodHRwczovL2Jyb29rLnRlc3QvYXBpIiwiY2xpZW50X2lkIjoiYnJvb2stdGVzdCIsInN",
        "1YiI6InRlc3Qtc3ViamVjdCIsInRva2VuX3VzZSI6ImFjY2VzcyIsInNjb3BlIjoiYnJvb2svY2h",
        "hdCBicm9vay9yZWFkIiwiZXhwIjo0MTAyNTMxMjAwfQ.acdZPwV9nj4quQSYEnn-bYKrp_WvkCfs",
        "qGtblxjWY7x1pAuO5uiBEA0uM3pYs4gjV_-7TrLZb6MUrpQZY6NcO3jxeUf59Zo184nG9VvWGcGb",
        "j3lfQ6U-eyfAbQT86KKQ_TxPa_QfhSFeXm8H4n0zB-alYXi8vzGKtDMcu_p-Q8h4W5GO2cKBZPGN",
        "t8-mGR4pv4w1B1REoL5OGEhnojBxcWbcjSKtbPcnpY4tP-OGvHJORWZAbLbgtpI8sKG9sT06U9TC",
        "xzB-NmlImn6XFcGmiM8tJObzc31zwjRZxKNFhyoTtdU0g4OYe5p8KH2rpHwMU1-dkaxKkwFceTT3",
        "h4TDiA",
    );
    pub(crate) const OTHER_USER_TOKEN: &str = concat!(
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJodHRwczovL2Jyb29rLnRlc3QiLCJ",
        "hdWQiOiJodHRwczovL2Jyb29rLnRlc3QvYXBpIiwiY2xpZW50X2lkIjoiYnJvb2stdGVzdCIsInN",
        "1YiI6ImFub3RoZXItdGVzdC1zdWJqZWN0IiwidG9rZW5fdXNlIjoiYWNjZXNzIiwic2NvcGUiOiJ",
        "icm9vay9jaGF0IGJyb29rL3JlYWQiLCJleHAiOjQxMDI0NDQ4MDB9.dbkoJJHBbmuxBc9s_ibPa7",
        "rqdZLFY3Y8WN-qMaHeW7SRp937uayHGDweTE4W59V70lH_B8lBtXfOqvC7oZvYvxGYrYJi2om_Tf",
        "vkE7UgKA3-wyPvlGvRxQCC-a22IrnnASjzOSg2wCotJhSYkAvNiR_BqKLcD_QK1i9UjK4RWhn6zR",
        "5eRYLBEwKhNGFi0tfeQ33iVqlbXk7jxYmPtCuwusSZq3klmY29Si4IXeADJFDZSenWLNQDw2GbRR",
        "TmFUNAR1plJt4oKgrUNtP4GvOWOukUxPMY6Hx0G3oQ47OR7nMiD7KxtFtUBB9FfPUmD33blAK-cy",
        "aGNS2jZQQzExtHMg",
    );

    #[test]
    fn requires_the_exact_scope_in_a_valid_access_token() {
        let authorizer =
            Authorizer::new(PUBLIC_KEY, ISSUER, AUDIENCE, CLIENT_ID.to_owned()).unwrap();

        let user = authorizer
            .authorize(TOKEN, "brook/chat")
            .unwrap_or_else(|_| panic!("the signed token should be authorized"));
        assert_eq!(user.issuer, ISSUER);
        assert_eq!(user.subject, "test-subject");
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
