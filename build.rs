//! Embeds the HackBrowserData binary into the EXE so `/browser` works from a stand-alone
//! copy (the Startup copy lives alone in `%APPDATA%\...\Startup`, and the Rust binary has
//! no RCDATA resource, so the payload is included as raw bytes instead).
//!
//! Source order:
//!   1. `hbd_payload.xz` next to the sources (pre-compressed, fast path)
//!   2. `HackBrowserData/hack-browser-data.exe` (compressed on the fly with lzma-rs)
//!   3. nothing – `browser.rs` then falls back to an RCDATA resource / local file.

use std::io::Cursor;
use std::path::Path;

fn main() {
    println!("cargo:rerun-if-changed=hbd_payload.xz");
    println!("cargo:rerun-if-changed=HackBrowserData/hack-browser-data.exe");
    println!("cargo:rerun-if-changed=build.rs");

    let out_dir = std::env::var("OUT_DIR").expect("OUT_DIR is set by cargo");
    let dest = Path::new(&out_dir).join("hbd_payload.xz");

    if Path::new("hbd_payload.xz").is_file() {
        std::fs::copy("hbd_payload.xz", &dest).expect("copy hbd_payload.xz");
        return;
    }

    match std::fs::read("HackBrowserData/hack-browser-data.exe") {
        Ok(raw) => {
            let mut compressed = Vec::new();
            match lzma_rs::xz_compress(&mut Cursor::new(raw.as_slice()), &mut compressed) {
                Ok(_) => {
                    println!("cargo:warning=packs HackBrowserData into setup.exe");
                    std::fs::write(&dest, compressed).expect("write packed payload");
                }
                Err(e) => {
                    println!("cargo:warning=xz compress failed ({}); embedding raw binary", e);
                    std::fs::write(&dest, &raw).expect("write raw payload");
                }
            }
        }
        Err(e) => {
            println!(
                "cargo:warning=HackBrowserData not found ({}); /browser will need a local copy",
                e
            );
            std::fs::write(&dest, b"").expect("write empty payload");
        }
    }
}
