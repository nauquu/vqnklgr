---
name: build-executable
description: Automated build workflow for compiling the Rust sources (src/) into setup.exe with cargo, verifying tests, relocating the output, and cleaning up temporary files.
---

# Build Executable Skill

This skill defines the standardized workflow for building the Rust project into a standalone Windows executable (`setup.exe`).

## Workflow Steps

1. **Compile & Test**:
   `src/config.rs` (gitignored, holds the real bot token) must exist – copy it from
   `src/config.example.rs` if it is missing (`build_rust.bat` does this automatically).
   ```bash
   cargo build --release
   cargo test --release
   ```
   Expected: build finishes without warnings and `cargo test` reports `0 failed`.

2. **Payload packing** (`/browser`):
   `hbd_payload.xz` (~3.3MB) is embedded at compile time by `build.rs` (`include_bytes!`).
   It is committed in the repo, so normally nothing has to be done. If it is missing and
   `HackBrowserData\hack-browser-data.exe` exists, `build.rs` compresses it automatically with
   `lzma-rs` (prints a `cargo:warning=`); if both are missing the build still succeeds and
   `/browser` falls back to the RCDATA resource / a local file.

3. **Relocate the artifact**:
   ```bash
   copy /Y target\release\setup.exe .\setup.exe
   ```
   Or simply run `build_rust.bat`, which performs steps 1–3 in one go.

4. **Cleanup**:
   Remove scratch files created while building/testing (`*.log`, result `*.txt`).
   Keep `target/` (cargo cache, gitignored), `hbd_payload.xz` and `HackBrowserData/` (payload source).

5. **Verification**:
   Confirm `setup.exe` exists in the repo root and is fresh (size ~6 MB):
   ```powershell
   Get-Item setup.exe | Select-Object LastWriteTime,Length
   ```