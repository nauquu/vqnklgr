//! Photo / album / document uploads (multipart) with outbox fallback.

use crate::globals;
use crate::state;
use crate::telegram::{self, api};
use crate::utils::{self, basename, log_message};
use reqwest::blocking::multipart::{Form, Part};
use serde_json::Value;
use std::time::Duration;

fn parse_ok(status: u16, body: &str) -> bool {
    status == 200
        && serde_json::from_str::<Value>(body)
            .map(|v| v["ok"].as_bool().unwrap_or(false))
            .unwrap_or(false)
}

fn post(form: Form, method: &str, timeout_secs: u64) -> (u16, String) {
    let url = api(method);
    match globals::g()
        .http
        .post(&url)
        .timeout(Duration::from_secs(timeout_secs))
        .multipart(form)
        .send()
    {
        Ok(r) => {
            let status = r.status().as_u16();
            (status, r.text().unwrap_or_default())
        }
        Err(e) => (0, e.to_string()),
    }
}

pub fn move_to_outbox(path: &str) {
    let dest = format!("{}\\{}", utils::outbox_dir(), basename(path));
    if path != dest {
        let _ = std::fs::rename(path, &dest).or_else(|_| {
            std::fs::copy(path, &dest).and_then(|_| std::fs::remove_file(path))
        });
    }
}

/// Upload a single photo, returning true when Telegram accepted it.
pub fn send_photo_single(path: &str, caption: &str) -> bool {
    let cid = globals::chat_id();
    let name = basename(path);
    for attempt in 0..3 {
        let part = match Part::file(path) {
            Ok(p) => p.file_name(name.clone()),
            Err(e) => {
                log_message(&format!("sendPhoto open failed for {}: {}", path, e));
                return false;
            }
        };
        let mut form = Form::new()
            .text("chat_id", cid.clone())
            .text("parse_mode", "HTML")
            .part("photo", part);
        if !caption.trim().is_empty() {
            form = form.text("caption", caption.to_string());
        }
        let (status, body) = post(form, "sendPhoto", 15);
        if parse_ok(status, &body) {
            return true;
        }
        if status == 400 && body.contains("can't parse entities") {
            if let Ok(part) = Part::file(path) {
                // Drop the markup but keep readable text (no raw `<b>` tags in the caption).
                let plain_caption = utils::html_to_plain(caption);
                let mut f2 = Form::new()
                    .text("chat_id", cid.clone())
                    .part("photo", part.file_name(name.clone()));
                if !caption.trim().is_empty() {
                    f2 = f2.text("caption", plain_caption);
                }
                let (s2, b2) = post(f2, "sendPhoto", 15);
                if parse_ok(s2, &b2) {
                    return true;
                }
            }
        }
        log_message(&format!("sendPhoto attempt {} failed: {}", attempt + 1, body));
        std::thread::sleep(Duration::from_secs(1));
    }
    false
}

/// Upload up to 10 photos as one media group.
fn send_media_group_chunk(chunk: &[String], caption: &str) -> bool {
    let cid = globals::chat_id();
    for attempt in 0..3 {
        let mut media: Vec<Value> = Vec::new();
        let mut form = Form::new().text("chat_id", cid.clone());
        let mut all_ok = true;
        for (i, path) in chunk.iter().enumerate() {
            let name = format!("photo_{}", i);
            let mut item = serde_json::json!({
                "type": "photo",
                "media": format!("attach://{}", name),
                "parse_mode": "HTML"
            });
            if i == 0 && !caption.trim().is_empty() {
                item["caption"] = serde_json::json!(caption);
            }
            media.push(item);
            match Part::file(path) {
                Ok(p) => {
                    form = form.part(name.clone(), p.file_name(basename(path)));
                }
                Err(e) => {
                    log_message(&format!("sendMediaGroup open failed {}: {}", path, e));
                    all_ok = false;
                    break;
                }
            }
        }
        if !all_ok {
            return false;
        }
        let form = form.text("media", Value::Array(media.clone()).to_string());
        let (status, body) = post(form, "sendMediaGroup", 20);
        if parse_ok(status, &body) {
            return true;
        }
        if status == 400 && body.contains("can't parse entities") {
            let mut media2 = media.clone();
            let plain_caption = utils::html_to_plain(caption);
            for m in media2.iter_mut() {
                if let Some(o) = m.as_object_mut() {
                    o.remove("parse_mode");
                    // Keep the caption readable instead of showing the raw HTML tags.
                    if o.contains_key("caption") {
                        o.insert(
                            "caption".to_string(),
                            Value::String(plain_caption.clone()),
                        );
                    }
                }
            }
            let mut form2 = Form::new().text("chat_id", cid.clone());
            let mut ok = true;
            for (i, path) in chunk.iter().enumerate() {
                match Part::file(path) {
                    Ok(p) => {
                        form2 = form2.part(format!("photo_{}", i), p.file_name(basename(path)));
                    }
                    Err(_) => {
                        ok = false;
                        break;
                    }
                }
            }
            if ok {
                let form2 = form2.text("media", Value::Array(media2).to_string());
                let (s2, b2) = post(form2, "sendMediaGroup", 20);
                if parse_ok(s2, &b2) {
                    return true;
                }
            }
        }
        log_message(&format!(
            "sendMediaGroup attempt {} failed: {}",
            attempt + 1,
            body
        ));
        std::thread::sleep(Duration::from_secs(1));
    }
    false
}

/// Send photos plus optional caption/text (mirrors `send_telegram_bundled`).
pub fn send_bundled(photo_paths: &[String], text: &str) -> bool {
    if photo_paths.is_empty() && text.trim().is_empty() {
        return true;
    }
    let machine = state::machine_name();
    // Machine names come from `/name`, so escape them before putting them in HTML.
    let machine_html = utils::html_escape(&machine);
    let prefix_plain = format!("[{}]", machine);
    let prefix_html = format!("<b>[{}]</b>", machine_html);
    let mut text = text.to_string();
    if !text.trim().is_empty() && !text.contains(&prefix_plain) && !text.contains(&prefix_html) {
        text = format!("{} {}", prefix_html, text);
    }
    if photo_paths.is_empty() {
        return telegram::send_telegram_message(&text, true, None, None);
    }

    let use_caption = text.chars().count() <= 1024;
    let caption_text = if use_caption {
        text.clone()
    } else {
        String::new()
    };
    let mut success;

    if photo_paths.len() == 1 {
        let path = &photo_paths[0];
        success = send_photo_single(path, &caption_text);
        if success {
            log_message(&format!(
                "Successfully sent single photo: {}",
                basename(path)
            ));
            let _ = std::fs::remove_file(path);
        } else {
            move_to_outbox(path);
        }
    } else {
        success = true;
        for (chunk_idx, chunk) in photo_paths.chunks(10).enumerate() {
            let cap = if chunk_idx == 0 {
                caption_text.as_str()
            } else {
                ""
            };
            if send_media_group_chunk(chunk, cap) {
                log_message(&format!(
                    "Successfully sent media group chunk {}",
                    chunk_idx + 1
                ));
                for path in chunk {
                    let _ = std::fs::remove_file(path);
                }
            } else {
                success = false;
                for path in chunk {
                    move_to_outbox(path);
                }
            }
        }
    }

    if !use_caption && !text.trim().is_empty() {
        let text_success = telegram::send_telegram_message(&text, true, None, None);
        success = success && text_success;
    } else if !success && !caption_text.trim().is_empty() {
        // Photo upload failed – send the caption text on its own so it is not lost.
        let text_success = telegram::send_telegram_message(&text, true, None, None);
        success = success && text_success;
    }
    success
}

/// Upload a file as a document. Falls back to the outbox after 3 failed attempts.
pub fn send_document(path: &str) -> bool {
    if !std::path::Path::new(path).exists() {
        return false;
    }
    let cid = globals::chat_id();
    for attempt in 0..3 {
        let part = match Part::file(path) {
            Ok(p) => p.file_name(basename(path)),
            Err(e) => {
                log_message(&format!("sendDocument open failed {}: {}", path, e));
                return false;
            }
        };
        let form = Form::new()
            .text("chat_id", cid.clone())
            .part("document", part);
        let (status, body) = post(form, "sendDocument", 15);
        if parse_ok(status, &body) {
            log_message(&format!("Successfully sent document: {}", basename(path)));
            let _ = std::fs::remove_file(path);
            return true;
        }
        log_message(&format!(
            "Telegram API error on document attempt {}: {}",
            attempt + 1,
            body
        ));
        std::thread::sleep(Duration::from_secs(1));
    }
    move_to_outbox(path);
    log_message(&format!(
        "Moved document {} to outbox after failing 3 times",
        basename(path)
    ));
    false
}
