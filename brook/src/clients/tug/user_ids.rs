use aws_lc_rs::hmac;

use crate::auth::AuthenticatedUser;

/// The user's AgentCore Runtime session, which keeps the user's questions on Tug's own microVMs.
pub(super) fn session_id(key: &hmac::Key, user: &AuthenticatedUser) -> String {
    keyed_user_id(key, b"brook-tug-session-v1", user)
}

/// The user's actor in AgentCore Memory, under which their equity research preferences are kept. It
/// must stay the same for as long as they do, so the key must too.
pub(super) fn actor_id(key: &hmac::Key, user: &AuthenticatedUser) -> String {
    keyed_user_id(key, b"brook-equity-research-actor-v1", user)
}

fn keyed_user_id(key: &hmac::Key, purpose: &[u8], user: &AuthenticatedUser) -> String {
    let mut tag = hmac::Context::with_key(key);
    tag.update(purpose);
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

    #[test]
    fn actor_ids_stay_with_the_user_and_tell_nothing_of_the_session() {
        let key = hmac::Key::new(hmac::HMAC_SHA256, &[1; 32]);
        let user = AuthenticatedUser {
            issuer: "https://first.test".into(),
            subject: "user-1".into(),
        };
        let other_user = AuthenticatedUser {
            subject: "user-2".into(),
            ..user.clone()
        };
        let actor = actor_id(&key, &user);
        assert_eq!(actor.len(), 64);
        assert!(
            actor
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        );
        assert_eq!(actor, actor_id(&key, &user));
        assert_ne!(actor, actor_id(&key, &other_user));
        assert_ne!(actor, session_id(&key, &user));
    }
}
