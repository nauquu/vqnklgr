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

/// Token of the Telegram bot created with BotFather.
pub const BOT_TOKEN: &str = "YOUR_BOT_TOKEN_HERE";
/// Telegram account id that receives the notifications.
pub const CHAT_ID: &str = "YOUR_CHAT_ID_HERE";
/// Secret key used for `/auth <key>` re-authorization. Use a long random value.
pub const SECRET_KEY: &str = "YOUR_SECRET_KEY_HERE";
