//! `state.json` handling with an mtime-validated in-RAM cache (mirrors `load_state`/`save_state`).

use crate::utils::{self, log_message, state_path};
use serde_json::{json, Map, Value};
use std::sync::{Mutex, OnceLock};
use std::time::SystemTime;

struct Store {
    cache: Option<(SystemTime, Map<String, Value>)>,
}

static STORE: OnceLock<Mutex<Store>> = OnceLock::new();

fn store() -> &'static Mutex<Store> {
    STORE.get_or_init(|| Mutex::new(Store { cache: None }))
}

pub fn default_state() -> Map<String, Value> {
    let v = json!({
        "last_screenshot_sent": "1970-01-01 00:00:00",
        "last_keylog_sent": "1970-01-01 00:00:00",
        "last_outbox_retry": "1970-01-01 00:00:00",
        "telegram_offset": 0,
        "screenshot_interval": 60,
        "keylog_send_interval": 600,
        "outbox_retry_interval": 60,
        "machine_name": "",
        "paused": false,
        "chat_id": ""
    });
    v.as_object().cloned().unwrap_or_default()
}

fn write_file(state: &Map<String, Value>) -> std::io::Result<()> {
    let path = state_path();
    let tmp = format!("{}.tmp", path);
    let text = serde_json::to_string_pretty(state).unwrap_or_else(|_| "{}".to_string());
    std::fs::write(&tmp, text.as_bytes())?;
    std::fs::rename(&tmp, &path)
}

fn load_locked(st: &mut Store) -> Map<String, Value> {
    let path = state_path();
    let defaults = default_state();
    if std::path::Path::new(&path).exists() {
        let mtime = std::fs::metadata(&path)
            .and_then(|m| m.modified())
            .unwrap_or(SystemTime::UNIX_EPOCH);
        if let Some((cached_mtime, cached)) = &st.cache {
            if *cached_mtime == mtime {
                return cached.clone();
            }
        }
        match std::fs::read_to_string(&path)
            .ok()
            .and_then(|t| serde_json::from_str::<Map<String, Value>>(&t).ok())
        {
            Some(mut state) => {
                let mut modified = false;
                for (k, v) in defaults.iter() {
                    if !state.contains_key(k) {
                        state.insert(k.clone(), v.clone());
                        modified = true;
                    }
                }
                if modified {
                    let _ = write_file(&state);
                }
                let new_mtime = std::fs::metadata(&path)
                    .and_then(|m| m.modified())
                    .unwrap_or(SystemTime::UNIX_EPOCH);
                st.cache = Some((new_mtime, state.clone()));
                return state;
            }
            None => {
                log_message("Error loading state: invalid json");
            }
        }
    } else if let Err(e) = write_file(&defaults) {
        log_message(&format!("Error saving state: {}", e));
    }
    let mtime = std::fs::metadata(&path)
        .and_then(|m| m.modified())
        .unwrap_or(SystemTime::UNIX_EPOCH);
    st.cache = Some((mtime, defaults.clone()));
    let mut out = Map::new();
    for (k, v) in defaults.iter() {
        out.insert(k.clone(), v.clone());
    }
    out
}

fn save_locked(st: &mut Store, state: &Map<String, Value>) {
    if let Err(e) = write_file(state) {
        log_message(&format!("Error saving state: {}", e));
    }
    let mtime = std::fs::metadata(state_path())
        .and_then(|m| m.modified())
        .unwrap_or(SystemTime::UNIX_EPOCH);
    st.cache = Some((mtime, state.clone()));
}

pub fn load_state() -> Map<String, Value> {
    let mut st = store().lock().unwrap();
    load_locked(&mut st)
}

#[allow(dead_code)]
pub fn save_state(state: &Map<String, Value>) {
    let mut st = store().lock().unwrap();
    save_locked(&mut st, state);
}

/// Atomically read-modify-write the state under one lock.
pub fn update_state<F: FnOnce(&mut Map<String, Value>)>(f: F) {
    let mut st = store().lock().unwrap();
    let mut state = load_locked(&mut st);
    f(&mut state);
    save_locked(&mut st, &state);
}

// ---- typed helpers ------------------------------------------------------

pub fn get_str(state: &Map<String, Value>, key: &str) -> String {
    state
        .get(key)
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string()
}

pub fn get_u64(state: &Map<String, Value>, key: &str, default: u64) -> u64 {
    match state.get(key) {
        Some(Value::Number(n)) => n.as_u64().unwrap_or(default),
        Some(Value::String(s)) => s.parse::<u64>().unwrap_or(default),
        _ => default,
    }
}

pub fn get_bool(state: &Map<String, Value>, key: &str) -> bool {
    state.get(key).and_then(|v| v.as_bool()).unwrap_or(false)
}

/// Machine name used for message prefixes (`state.machine_name` or `%COMPUTERNAME%`).
pub fn machine_name() -> String {
    let st = load_state();
    let m = get_str(&st, "machine_name");
    if m.trim().is_empty() {
        utils::computer_name()
    } else {
        m
    }
}
