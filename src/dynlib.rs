//! Runtime DLL/function lookup for libraries that have no windows-sys bindings
//! (`gdiplus.dll`, `avicap32.dll`) – the Rust equivalent of `ctypes.windll.*`.

use windows_sys::Win32::Foundation::HMODULE;
use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};

/// Load a DLL by name; returns null when it is not present on this machine.
pub fn load_library(name: &str) -> HMODULE {
    let wide: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe { LoadLibraryW(wide.as_ptr()) }
}

/// Resolve an exported symbol to a raw function pointer.
pub unsafe fn proc_addr(module: HMODULE, name: &str) -> Option<*const ()> {
    if module.is_null() {
        return None;
    }
    let mut bytes = name.as_bytes().to_vec();
    bytes.push(0);
    let p = match GetProcAddress(module, bytes.as_ptr()) {
        Some(p) => p,
        None => return None,
    };
    if (p as usize) == 0 {
        None
    } else {
        Some(p as *const ())
    }
}

/// Resolve an exported symbol and reinterpret it as the given `extern "system"` fn type.
pub unsafe fn sym<T: Copy>(module: HMODULE, name: &str) -> Option<T> {
    let p = proc_addr(module, name)?;
    Some(std::mem::transmute_copy::<*const (), T>(&p))
}
