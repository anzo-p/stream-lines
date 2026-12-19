use aws_lc_rs::hmac;

use crate::auth::AuthenticatedUser;

pub(super) fn session_id(key: &hmac::Key, user: &AuthenticatedUser) -> String {
    let mut tag = hmac::Context::with_key(key);
    tag.update(b"brook-tug-session-v1");
    // Length-prefix the issuer so each issuer and subject pair has a unique encoding.
    tag.update(&(user.issuer.len() as u64).to_be_bytes());
    tag.update(user.issuer.as_bytes());
    tag.update(user.subject.as_bytes());
    hex::encode(tag.sign())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_ids_scope_subjects_to_their_issuer_and_session_key() {
        let key = hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]);
        let same_key = hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]);
        let different_key = hmac::Key::new(hmac::HMAC_SHA256, &[2; 32]);
        let mut user = AuthenticatedUser {
            issuer: "https://first.test".into(),
            subject: "user-1".into(),
        };
        let session = session_id(&key, &user);
        assert_eq!(session, session_id(&same_key, &user));
        assert_ne!(session, session_id(&different_key, &user));
        user.issuer = "https://second.test".into();
        assert_ne!(session, session_id(&key, &user));
    }
}
