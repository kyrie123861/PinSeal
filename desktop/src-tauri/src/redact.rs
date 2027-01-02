//! Secret and user-path redaction aligned with `src/pinseal/security.py`.
//!
//! Two distinct modes (P0-1):
//! - `redact_secrets_only`: strips API keys, tokens, URL credentials, and non-official
//!   relay domains while **preserving real filesystem paths** so JSON output parsing
//!   for `audit_report`, `ir_path`, `pending_review_path`, `eprj3`, and `doctor` works
//!   even when output lives under `C:\Users\<name>\Documents\PinSealProjects`.
//! - `redact_text`: runs `redact_secrets_only` and additionally masks user home paths
//!   as `[USER_HOME]` for logs, summaries, error text, and UI display.

use regex::Regex;
use std::sync::OnceLock;

struct Patterns {
    sk: Regex,
    bearer: Regex,
    aiza: Regex,
    kv_secret: Regex,
    win_user: Regex,
    nix_home: Regex,
    mac_user: Regex,
    url_cred: Regex,
}

fn patterns() -> &'static Patterns {
    static PATS: OnceLock<Patterns> = OnceLock::new();
    PATS.get_or_init(|| Patterns {
        sk: Regex::new(r"\bsk-[A-Za-z0-9_\-]{6,}\b").unwrap(),
        bearer: Regex::new(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{6,}\b").unwrap(),
        aiza: Regex::new(r"\bAIza[A-Za-z0-9_\-]{10,}\b").unwrap(),
        kv_secret: Regex::new(
            r#"(?i)(api[_-]?key|access[_-]?token|secret[_-]?key|authorization)\s*([:=])\s*["']?[A-Za-z0-9_\-\.]{6,}["']?"#,
        )
        .unwrap(),
        win_user: Regex::new(r#"[A-Za-z]:[/\\]Users[/\\][^/\\\s"'<>|]+"#).unwrap(),
        nix_home: Regex::new(r#"/home/[^/\s"'<>|]+"#).unwrap(),
        mac_user: Regex::new(r#"/Users/[^/\s"'<>|]+"#).unwrap(),
        url_cred: Regex::new(r"(\w+://)[^\s/@/:]+:[^\s/@]+@").unwrap(),
    })
}

pub fn redact_secrets_only(input: &str, extra_secrets: &[String]) -> String {
    let mut out = input.to_string();

    // Exact secret substring / relay-host stripping (longest first to avoid partial leftovers).
    let mut secrets: Vec<&str> = extra_secrets
        .iter()
        .map(|s| s.trim())
        .filter(|s| s.len() >= 6)
        .collect();
    secrets.sort_by(|a, b| b.len().cmp(&a.len()));
    secrets.dedup();
    for s in secrets {
        if out.contains(s) {
            out = out.replace(s, "[REDACTED]");
        }
    }

    let p = patterns();
    out = p.sk.replace_all(&out, "[REDACTED_API_KEY]").into_owned();
    out = p.bearer.replace_all(&out, "Bearer [REDACTED_TOKEN]").into_owned();
    out = p.aiza.replace_all(&out, "[REDACTED_GOOGLE_KEY]").into_owned();
    out = p.kv_secret.replace_all(&out, "$1$2[REDACTED]").into_owned();
    out = p.url_cred.replace_all(&out, "${1}[REDACTED]@").into_owned();
    out
}

pub fn redact_text(input: &str, extra_secrets: &[String]) -> String {
    let mut out = redact_secrets_only(input, extra_secrets);
    let p = patterns();
    out = p.win_user.replace_all(&out, "[USER_HOME]").into_owned();
    out = p.nix_home.replace_all(&out, "[USER_HOME]").into_owned();
    out = p.mac_user.replace_all(&out, "[USER_HOME]").into_owned();
    out
}

pub fn mask_user_home_for_display(path: &str) -> String {
    let p = patterns();
    let norm = path.replace('\\', "/");
    let out = p.win_user.replace_all(&norm, "[USER_HOME]").into_owned();
    let out = p.nix_home.replace_all(&out, "[USER_HOME]").into_owned();
    p.mac_user.replace_all(&out, "[USER_HOME]").into_owned()
}

pub fn mask_key_indicator(has_key: bool, key_len: usize) -> String {
    if !has_key || key_len == 0 {
        String::new()
    } else {
        format!("•••••••• 已加密 ({} 位)", key_len)
    }
}
