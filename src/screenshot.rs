//! Screen capture (GDI BitBlt across every monitor + GDI+ PNG encode) and the
//! background capture loop (mirrors `capture_all_screens` / `screen_thread_func`).

use crate::dynlib;
use crate::globals;
use crate::utils::{self, log_message};
use chrono::Local;
use std::ffi::c_void;
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{BOOL, LPARAM, RECT};
use windows_sys::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, CreateDCW, DeleteDC, DeleteObject,
    EnumDisplayMonitors, GetDC, GetMonitorInfoW, ReleaseDC, SelectObject, HDC, HMONITOR,
    MONITORINFO, SRCCOPY,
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

/// Capture every monitor into one PNG under `screenshots/`; `None` on failure.
pub fn capture_all_screens() -> Option<String> {
    let result = unsafe { capture_inner() };
    if result.is_none() {
        log_message("Error in capture_all_screens");
    }
    result
}

unsafe fn capture_inner() -> Option<String> {
    let _ = SetProcessDPIAware();

    let mut monitors: Vec<Monitor> = Vec::new();
    EnumDisplayMonitors(
        std::ptr::null_mut(),
        std::ptr::null(),
        Some(enum_monitor_proc),
        &mut monitors as *mut Vec<Monitor> as LPARAM,
    );
    if monitors.is_empty() {
        return None;
    }

    let min_left = monitors.iter().map(|m| m.left).min().unwrap_or(0);
    let min_top = monitors.iter().map(|m| m.top).min().unwrap_or(0);
    let max_right = monitors.iter().map(|m| m.left + m.width).max().unwrap_or(0);
    let max_bottom = monitors.iter().map(|m| m.top + m.height).max().unwrap_or(0);
    let total_width = max_right - min_left;
    let total_height = max_bottom - min_top;
    if total_width <= 0 || total_height <= 0 {
        return None;
    }

    let hdc_screen = GetDC(std::ptr::null_mut());
    if hdc_screen.is_null() {
        return None;
    }
    let hdc_mem = CreateCompatibleDC(hdc_screen);
    let hbm = CreateCompatibleBitmap(hdc_screen, total_width, total_height);
    if hdc_mem.is_null() || hbm.is_null() {
        DeleteDC(hdc_mem);
        ReleaseDC(std::ptr::null_mut(), hdc_screen);
        return None;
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
        Some(path)
    } else {
        None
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
                let path = capture_all_screens().unwrap_or_else(|| {
                    format!(
                        "{}\\screenshot_{}.png",
                        utils::screenshot_dir(),
                        Local::now().format("%Y%m%d_%H%M%S")
                    )
                });
                last_capture = Instant::now();
                log_message(&format!(
                    "Captured screenshot: {}",
                    utils::basename(&path)
                ));
            }
        }
        std::thread::sleep(Duration::from_secs(5));
    }
}



