const REDACTED: &str = "*******";

const SENSITIVE_NAMES: &[&str] = &["primary_conninfo"];

/// Match sensitive names anywhere in a lowercase setting name. This also masks key file paths.
const SENSITIVE_SUBSTRINGS: &[&str] = &["password", "passwd", "secret", "token", "key"];

fn fully_masked(name: &str) -> bool {
    name.ends_with("_command")
        || SENSITIVE_NAMES.contains(&name)
        || SENSITIVE_SUBSTRINGS.iter().any(|s| name.contains(s))
}

/// Redact one setting value, chosen by its name. Empty stays empty.
pub fn redact_setting(name: &str, value: &str) -> String {
    if value.is_empty() {
        return String::new();
    }
    if fully_masked(name) {
        return REDACTED.to_string();
    }
    mask_url_passwords(value)
}

/// Replace the password run in every `scheme://user:password@host` occurrence
/// with the marker, preserving scheme, user, host, and the rest of the value.
/// A URL with no password (`scheme://host`, `scheme://user@host`) is untouched.
fn mask_url_passwords(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    let mut rest = value;
    while let Some(rel) = rest.find("://") {
        let after = rel + 3;
        out.push_str(&rest[..after]);
        let tail = &rest[after..];
        // The authority ends at the first path/query/fragment/space, or a
        // comma - which separates entries in a URL list. A multi-host URI
        // (user:pass@h1,h2) is unharmed: the password precedes `@` and
        // everything after `@` is copied verbatim wherever the split falls.
        let auth_end = tail
            .find(|c: char| c == '/' || c == '?' || c == '#' || c == ',' || c.is_whitespace())
            .unwrap_or(tail.len());
        let authority = &tail[..auth_end];
        match authority.find('@') {
            Some(at) => {
                let userinfo = &authority[..at];
                match userinfo.find(':') {
                    Some(colon) => {
                        out.push_str(&userinfo[..=colon]); // "user:"
                        out.push_str(REDACTED);
                        out.push('@');
                        out.push_str(&authority[at + 1..]); // host and port
                    }
                    None => out.push_str(authority),
                }
            }
            None => out.push_str(authority),
        }
        rest = &tail[auth_end..];
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::redact_setting;
    /// Treat command strings as secrets even when their arguments look harmless.
    #[test]
    fn command_settings_are_fully_masked() {
        assert_eq!(
            redact_setting(
                "archive_command",
                "AWS_SECRET_ACCESS_KEY=abc wal-g wal-push %p"
            ),
            "*******"
        );
        assert_eq!(redact_setting("restore_command", "cp %f %p"), "*******");
        assert_eq!(
            redact_setting("ssl_passphrase_command", "echo hunter2"),
            "*******"
        );
    }

    #[test]
    fn known_and_name_based_secrets_are_masked() {
        assert_eq!(
            redact_setting("primary_conninfo", "host=p user=rep password=s3cr3t"),
            "*******"
        );
        assert_eq!(redact_setting("some_ext.api_key", "AKIA123"), "*******");
        assert_eq!(redact_setting("vault.token", "hvs.abc"), "*******");
        assert_eq!(redact_setting("app.db_password", "pw"), "*******");
    }

    #[test]
    fn empty_stays_empty_even_when_sensitive() {
        assert_eq!(redact_setting("archive_command", ""), "");
        assert_eq!(redact_setting("primary_conninfo", ""), "");
    }
    /// Check that removing credentials preserves the surrounding URI and setting text.
    #[test]
    fn url_passwords_are_scrubbed_in_place() {
        assert_eq!(
            redact_setting(
                "some_ext.endpoint",
                "s3://ACCESSKEY:SECRETKEY@my-bucket/path"
            ),
            "s3://ACCESSKEY:*******@my-bucket/path"
        );
        assert_eq!(
            redact_setting(
                "some_ext.dsn",
                "postgresql://u:p@host:5432/db?sslmode=require"
            ),
            "postgresql://u:*******@host:5432/db?sslmode=require"
        );
    }
    /// Keep URI components intact when the user information contains no password.
    #[test]
    fn urls_without_a_password_are_untouched() {
        assert_eq!(
            redact_setting("some_ext.endpoint", "https://example.com/hook"),
            "https://example.com/hook"
        );
        assert_eq!(
            redact_setting("some_ext.endpoint", "ftp://anon@host/pub"),
            "ftp://anon@host/pub"
        );
    }

    #[test]
    fn plain_values_pass_through() {
        assert_eq!(redact_setting("shared_buffers", "8192"), "8192");
        assert_eq!(redact_setting("track_io_timing", "on"), "on");
        assert_eq!(
            redact_setting("search_path", "\"$user\", public"),
            "\"$user\", public"
        );
    }

    #[test]
    fn multiple_urls_in_one_value() {
        assert_eq!(
            redact_setting("some_ext.peers", "postgres://a:1@h1,postgres://b:2@h2"),
            "postgres://a:*******@h1,postgres://b:*******@h2"
        );
    }

    #[test]
    fn multibyte_values_do_not_panic() {
        assert_eq!(redact_setting("lc_messages", "français"), "français");
        assert_eq!(
            redact_setting("x.dsn", "proto://u:é@host"),
            "proto://u:*******@host"
        );
    }
}
