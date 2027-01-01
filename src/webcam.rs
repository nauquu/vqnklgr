//! Webcam snapshot through the legacy Video for Windows capture window (avicap32),
//! loaded at runtime because windows-sys has no bindings for it (mirrors `take_webcam`).

use crate::dynlib;
use crate::utils::{self, log_message};
use chrono::Local;
use std::ffi::c_void;
use std::time::Duration;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    DestroyWindow, GetDesktopWindow, SendMessageW,
};

type CapCreateCaptureWindowWFn = unsafe extern "system" fn(
    *const u16,
    u32,
    i32,
    i32,
    i32,
    i32,
    *mut c_void,
    i32,
) -> *mut c_void;

const WS_CHILD: u32 = 0x4000_0000;
const WM_CAP_START: u32 = 0x0400;
const WM_CAP_DRIVER_CONNECT: u32 = WM_CAP_START + 10;
const WM_CAP_DISCONNECT: u32 = WM_CAP_START + 11;
const WM_CAP_FILE_SAVEDIB: u32 = WM_CAP_START + 25;

/// Grab one frame from the first capture driver and store it as BMP.
pub fn take_webcam() -> Option<String> {
    unsafe { take_webcam_inner() }
}

unsafe fn take_webcam_inner() -> Option<String> {
    let module = dynlib::load_library("avicap32.dll");
    if module.is_null() {
        log_message("avicap32.dll not available");
        return None;
    }
    let create_window: CapCreateCaptureWindowWFn =
        match dynlib::sym(module, "capCreateCaptureWindowW") {
            Some(f) => f,
            None => {
                log_message("capCreateCaptureWindowW not found in avicap32.dll");
                return None;
            }
        };

    let title: Vec<u16> = "CaptureWindow".encode_utf16().chain(std::iter::once(0)).collect();
    let hcam = create_window(
        title.as_ptr(),
        WS_CHILD,
        0,
        0,
        0,
        0,
        GetDesktopWindow(),
        0,
    );
    if hcam.is_null() {
        log_message("capture window could not be created");
        return None;
    }

    let connected = SendMessageW(hcam, WM_CAP_DRIVER_CONNECT, 0, 0);
    if connected == 0 {
        DestroyWindow(hcam);
        log_message("webcam driver connect failed");
        return None;
    }

    std::thread::sleep(Duration::from_secs(1)); // let the camera warm up

    let filepath = format!(
        "{}\\webcam_{}.bmp",
        utils::screenshot_dir(),
        Local::now().format("%Y%m%d_%H%M%S")
    );
    let wide: Vec<u16> = filepath.encode_utf16().chain(std::iter::once(0)).collect();
    let saved = SendMessageW(hcam, WM_CAP_FILE_SAVEDIB, 0, wide.as_ptr() as isize);

    SendMessageW(hcam, WM_CAP_DISCONNECT, 0, 0);
    DestroyWindow(hcam);

    if saved != 0 && std::path::Path::new(&filepath).exists() {
        Some(filepath)
    } else {
        None
    }
}
