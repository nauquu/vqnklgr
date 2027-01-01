//! Screen capture (GDI BitBlt across every monitor + GDI+ PNG encode) and the
//! background capture loop (mirrors `capture_all_screens` / `screen_thread_func`).

use crate::dynlib;
use crate::globals;
use crate::utils::{self, log_message};
use chrono::Local;
use std::ffi::c_void;
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{BOOL, LPARAM, RECT};
use windows_sys::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, CreateDCW, DeleteDC, DeleteObject,
    EnumDisplayMonitors, GetDC, GetDIBits, GetMonitorInfoW, ReleaseDC, SelectObject, BITMAPINFO,
    BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HBITMAP, HDC, HMONITOR, MONITORINFO, SRCCOPY,
};
use windows_sys::Win32::UI::WindowsAndMessaging::SetProcessDPIAware;

#[repr(C)]
struct MonitorInfoExW {
    cb_size: u32,
    rc_monitor: RECT,
    rc_work: RECT,
    dw_flags: u32,
    sz_device: [u16; 32],
}

struct Monitor {
    device: [u16; 32],
    left: i32,
    top: i32,
    width: i32,
    height: i32,
}

unsafe extern "system" fn enum_monitor_proc(
    hmonitor: HMONITOR,
    _hdc: HDC,
    _rect: *mut RECT,
    lparam: LPARAM,
) -> BOOL {
    let list = &mut *(lparam as *mut Vec<Monitor>);
    let mut mi: MonitorInfoExW = std::mem::zeroed();
    mi.cb_size = std::mem::size_of::<MonitorInfoExW>() as u32;
    if GetMonitorInfoW(hmonitor, &mut mi as *mut MonitorInfoExW as *mut MONITORINFO) != 0 {
        list.push(Monitor {
            device: mi.sz_device,
            left: mi.rc_monitor.left,
            top: mi.rc_monitor.top,
            width: mi.rc_monitor.right - mi.rc_monitor.left,
            height: mi.rc_monitor.bottom - mi.rc_monitor.top,
        });
    }
    1
}

#[repr(C)]
struct GdiplusStartupInput {
    gdiplus_version: u32,
    debug_event_callback: *mut c_void,
    suppress_background_thread: i32,
    suppress_external_codecs: i32,
}

#[repr(C)]
struct Guid {
    data1: u32,
    data2: u16,
    data3: u16,
    data4: [u8; 8],
}

type GdiplusStartupFn =
    unsafe extern "system" fn(*mut usize, *const GdiplusStartupInput, *mut c_void) -> i32;
type GdiplusShutdownFn = unsafe extern "system" fn(usize);
type GdipCreateBitmapFromHBITMAPFn =
    unsafe extern "system" fn(*mut c_void, *mut c_void, *mut *mut c_void) -> i32;
type GdipSaveImageToFileFn =
    unsafe extern "system" fn(*mut c_void, *const u16, *const Guid, *const c_void) -> i32;
type GdipDisposeImageFn = unsafe extern "system" fn(*mut c_void) -> i32;

/// Result of a capture attempt.
pub enum CaptureOutcome {
    /// PNG written to this path.
    Saved(String),
    /// Pixels identical to the last saved frame and the heartbeat is not due yet: no
    /// PNG encode, no disk write, nothing to upload.
    Unchanged,
    /// BitBlt / GDI+ failed.
    Failed,
}

/// How long an unchanged screen is skipped before a frame is sent anyway, so the
/// operator still gets a heartbeat picture when nothing moves for a while.
const DEDUPE_HEARTBEAT: Duration = Duration::from_secs(300);

/// Hash of the last saved frame and when it was saved (process lifetime).
fn last_frame() -> &'static Mutex<Option<(u64, Instant)>> {
    static LAST: OnceLock<Mutex<Option<(u64, Instant)>>> = OnceLock::new();
    LAST.get_or_init(|| Mutex::new(None))
}

/// Cheap FNV-1a hash over the captured pixels. Reading the DIB costs a few milliseconds
/// while encoding a 1080p PNG and uploading it costs hundreds, so an unchanged screen is
/// detected before any of that happens.
unsafe fn hash_bitmap(hdc: HDC, hbm: HBITMAP, width: i32, height: i32) -> Option<u64> {
    if width <= 0 || height <= 0 {
        return None;
    }
    const FNV_OFFSET: u64 = 0xcbf2_9ce4_8422_2325;
    const FNV_PRIME: u64 = 0x0000_0100_0000_01b3;
    let mut bi: BITMAPINFO = std::mem::zeroed();
    bi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
    bi.bmiHeader.biWidth = width;
    bi.bmiHeader.biHeight = -height; // negative → top-down rows
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 32;
    bi.bmiHeader.biCompression = BI_RGB;
    let mut pixels: Vec<u32> = vec![0u32; width as usize * height as usize];
    let lines = GetDIBits(
        hdc,
        hbm,
        0,
        height as u32,
        pixels.as_mut_ptr() as *mut c_void,
        &mut bi,
        DIB_RGB_COLORS,
    );
    if lines == 0 {
        return None;
    }
    let mut hash = FNV_OFFSET;
    let mut words = pixels.chunks_exact(2);
    for pair in &mut words {
        hash ^= (pair[0] as u64) | ((pair[1] as u64) << 32);
        hash = hash.wrapping_mul(FNV_PRIME);
    }
    if let [last] = words.remainder() {
        hash ^= *last as u64;
        hash = hash.wrapping_mul(FNV_PRIME);
    }
    Some(hash)
}

/// Capture every monitor into one PNG under `screenshots/`; `None` on failure.
pub fn capture_all_screens() -> Option<String> {
    match unsafe { capture_inner(false) } {
        CaptureOutcome::Saved(path) => Some(path),
        _ => {
            log_message("Error in capture_all_screens");
            None
        }
    }
}

/// Periodic capture for the background loop: a screen that did not change since the last
/// saved frame is skipped (no PNG encode / file / upload) unless the heartbeat elapsed.
pub fn capture_if_changed() -> CaptureOutcome {
    let outcome = unsafe { capture_inner(true) };
    if matches!(outcome, CaptureOutcome::Failed) {
        log_message("Error in capture_all_screens");
    }
    outcome
}

unsafe fn capture_inner(dedupe: bool) -> CaptureOutcome {
    let _ = SetProcessDPIAware();

    let mut monitors: Vec<Monitor> = Vec::new();
    EnumDisplayMonitors(
        std::ptr::null_mut(),
        std::ptr::null(),
        Some(enum_monitor_proc),
        &mut monitors as *mut Vec<Monitor> as LPARAM,
    );
    if monitors.is_empty() {
        return CaptureOutcome::Failed;
    }

    let min_left = monitors.iter().map(|m| m.left).min().unwrap_or(0);
    let min_top = monitors.iter().map(|m| m.top).min().unwrap_or(0);
    let max_right = monitors.iter().map(|m| m.left + m.width).max().unwrap_or(0);
    let max_bottom = monitors.iter().map(|m| m.top + m.height).max().unwrap_or(0);
    let total_width = max_right - min_left;
    let total_height = max_bottom - min_top;
    if total_width <= 0 || total_height <= 0 {
        return CaptureOutcome::Failed;
    }

    let hdc_screen = GetDC(std::ptr::null_mut());
    if hdc_screen.is_null() {
        return CaptureOutcome::Failed;
    }
    let hdc_mem = CreateCompatibleDC(hdc_screen);
    let hbm = CreateCompatibleBitmap(hdc_screen, total_width, total_height);
    if hdc_mem.is_null() || hbm.is_null() {
        DeleteDC(hdc_mem);
        ReleaseDC(std::ptr::null_mut(), hdc_screen);
        return CaptureOutcome::Failed;
    }
    let hold = SelectObject(hdc_mem, hbm as *mut c_void);

    for m in monitors.iter() {
        let dest_x = m.left - min_left;
        let dest_y = m.top - min_top;
        let hdc_mon = CreateDCW(
            m.device.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
        );
        if !hdc_mon.is_null() {
            BitBlt(hdc_mem, dest_x, dest_y, m.width, m.height, hdc_mon, 0, 0, SRCCOPY);
            DeleteDC(hdc_mon);
        }
    }
    SelectObject(hdc_mem, hold);

    // Screen-unchanged detection *before* the expensive part (PNG encode + disk write):
    // an idle desktop then costs one pixel hash instead of a ~MB file per interval.
    let mut skip = false;
    if let Some(hash) = hash_bitmap(hdc_screen, hbm, total_width, total_height) {
        let mut last = last_frame().lock().unwrap();
        let unchanged =
            matches!(&*last, Some((prev, at)) if *prev == hash && at.elapsed() < DEDUPE_HEARTBEAT);
        if unchanged && dedupe {
            skip = true;
        } else {
            // New frame, or an explicit /screen capture: remember it as the last sent.
            *last = Some((hash, Instant::now()));
        }
    }
    if skip {
        DeleteObject(hbm as *mut c_void);
        DeleteDC(hdc_mem);
        ReleaseDC(std::ptr::null_mut(), hdc_screen);
        return CaptureOutcome::Unchanged;
    }

    let path = format!(
        "{}\\screenshot_{}.png",
        utils::screenshot_dir(),
        Local::now().format("%Y%m%d_%H%M%S")
    );

    let saved = save_png_via_gdiplus(hbm, &path);

    DeleteObject(hbm as *mut c_void);
    DeleteDC(hdc_mem);
    ReleaseDC(std::ptr::null_mut(), hdc_screen);

    if saved {
        CaptureOutcome::Saved(path)
    } else {
        CaptureOutcome::Failed
    }
}

unsafe fn save_png_via_gdiplus(hbm: *mut c_void, path: &str) -> bool {
    let module = dynlib::load_library("gdiplus.dll");
    if module.is_null() {
        return false;
    }
    let startup: GdiplusStartupFn = match dynlib::sym(module, "GdiplusStartup") {
        Some(f) => f,
        None => return false,
    };
    let shutdown: GdiplusShutdownFn = match dynlib::sym(module, "GdiplusShutdown") {
        Some(f) => f,
        None => return false,
    };
    let create_bitmap: GdipCreateBitmapFromHBITMAPFn =
        match dynlib::sym(module, "GdipCreateBitmapFromHBITMAP") {
            Some(f) => f,
            None => return false,
        };
    let save_image: GdipSaveImageToFileFn = match dynlib::sym(module, "GdipSaveImageToFile") {
        Some(f) => f,
        None => return false,
    };
    let dispose_image: GdipDisposeImageFn = match dynlib::sym(module, "GdipDisposeImage") {
        Some(f) => f,
        None => return false,
    };

    let mut token: usize = 0;
    let input = GdiplusStartupInput {
        gdiplus_version: 1,
        debug_event_callback: std::ptr::null_mut(),
        suppress_background_thread: 0,
        suppress_external_codecs: 0,
    };
    if startup(&mut token, &input, std::ptr::null_mut()) != 0 {
        return false;
    }

    const CLSID_PNG: Guid = Guid {
        data1: 0x557cf406,
        data2: 0x1a04,
        data3: 0x11d3,
        data4: [0x9a, 0x73, 0x00, 0x00, 0xf8, 0x1e, 0xf3, 0x2e],
    };

    let mut bitmap: *mut c_void = std::ptr::null_mut();
    let mut ok = false;
    if create_bitmap(hbm, std::ptr::null_mut(), &mut bitmap) == 0 && !bitmap.is_null() {
        let wide: Vec<u16> = path.encode_utf16().chain(std::iter::once(0)).collect();
        if save_image(bitmap, wide.as_ptr(), &CLSID_PNG, std::ptr::null()) == 0 {
            ok = true;
        }
        dispose_image(bitmap);
    }
    shutdown(token);
    ok
}

/// Background capture loop – runs until the process exits (supervisor restarts it).
pub fn screen_thread_func() {
    log_message("Screen capture thread started");
    // Monotonic clock: a system-clock change must not stall or burst captures.
    let mut last_capture = Instant::now() - Duration::from_secs(globals::screenshot_interval());
    loop {
        if !globals::is_paused() {
            let interval = Duration::from_secs(globals::screenshot_interval());
            if Instant::now().duration_since(last_capture) >= interval {
                match capture_if_changed() {
                    CaptureOutcome::Saved(path) => log_message(&format!(
                        "Captured screenshot: {}",
                        utils::basename(&path)
                    )),
                    // Screen frozen: nothing was encoded, written or uploaded.
                    CaptureOutcome::Unchanged => {}
                    CaptureOutcome::Failed => log_message("Screenshot capture failed"),
                }
                last_capture = Instant::now();
            }
        }
        std::thread::sleep(Duration::from_secs(5));
    }
}



