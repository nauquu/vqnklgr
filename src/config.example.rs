//! Static configuration – compiled straight into the binary.
//!
//! Copy this file to `src/config.rs` (which is **gitignored**) and fill in your own
//! values before building:
//!
//! ```cmd
//! copy src\config.example.rs src\config.rs
//! ```
//!
//! `build_rust.bat` performs that copy automatically when `src\config.rs` is missing.
//!
//! The bot token and the secret are stored **reversed** (so a `strings` scan of the
//! EXE does not show a `1234567890:AA...` token). Reverse your own value with:
//!
//! ```cmd
//! powershell -c "$s='<your value>'; -join ($s[($s.Length-1)..0])"
//! ```

/// Telegram account id that receives the notifications.
pub const CHAT_ID: &str = "YOUR_CHAT_ID_HERE";

/// Your bot token, reversed.
const BOT_TOKEN_REV: &str = "YOUR_BOT_TOKEN_REVERSED_HERE";
/// Secret key used for `/auth <key>` re-authorization (long random value), reversed.
const SECRET_KEY_REV: &str = "YOUR_SECRET_KEY_REVERSED_HERE";

use std::sync::OnceLock;

/// Bot token, decoded once at first use.
pub fn bot_token() -> &'static str {
    static TOKEN: OnceLock<String> = OnceLock::new();
    TOKEN.get_or_init(|| BOT_TOKEN_REV.chars().rev().collect())
}

/// Secret key used for `/auth <key>` re-authorization, decoded once at first use.
pub fn secret_key() -> &'static str {
    static KEY: OnceLock<String> = OnceLock::new();
    KEY.get_or_init(|| SECRET_KEY_REV.chars().rev().collect())
}
