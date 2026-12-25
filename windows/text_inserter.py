"""Safe active-application text insertion with clipboard preservation for Windows."""

import ctypes
from ctypes import wintypes
import time

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1
VK_CONTROL = 0x11
VK_V = 0x56


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def get_foreground_window() -> int:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def get_window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    try:
        user32 = ctypes.windll.user32
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


class Win32ClipboardBackend:
    """Thread-safe Win32 clipboard & SendInput backend."""

    def get_text(self) -> tuple[bool, str | None]:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(0):
            return False, None
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return True, None
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return True, None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return True, None
            try:
                return True, ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def set_text(self, text: str) -> bool:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        data = (text or "").encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(0):
            return False
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                return False
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                kernel32.GlobalFree(hmem)
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(hmem)
            if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                kernel32.GlobalFree(hmem)
                return False
            return True
        finally:
            user32.CloseClipboard()

    def clear(self) -> bool:
        user32 = ctypes.windll.user32
        if not user32.OpenClipboard(0):
            return False
        try:
            return bool(user32.EmptyClipboard())
        finally:
            user32.CloseClipboard()

    def send_ctrl_v(self) -> bool:
        user32 = ctypes.windll.user32
        inputs = (_INPUT * 4)()
        seq = [
            (VK_CONTROL, 0),
            (VK_V, 0),
            (VK_V, KEYEVENTF_KEYUP),
            (VK_CONTROL, KEYEVENTF_KEYUP),
        ]
        for idx, (vk, flags) in enumerate(seq):
            inputs[idx].type = INPUT_KEYBOARD
            inputs[idx].union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        sent = user32.SendInput(4, ctypes.byref(inputs), ctypes.sizeof(_INPUT))
        return sent == 4

    def send_unicode_text(self, text: str, delay_s: float = 0.002) -> bool:
        user32 = ctypes.windll.user32
        for ch in text:
            code = ord(ch)
            inputs = (_INPUT * 2)()
            inputs[0].type = INPUT_KEYBOARD
            inputs[0].union.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
            inputs[1].type = INPUT_KEYBOARD
            inputs[1].union.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
            if user32.SendInput(2, ctypes.byref(inputs), ctypes.sizeof(_INPUT)) != 2:
                return False
            if delay_s > 0:
                time.sleep(delay_s)
        return True


class TextInserter:
    """Inserts dictated text into the target Windows application safely."""

    def __init__(self, backend=None, get_fg_hwnd=None):
        self.backend = backend or Win32ClipboardBackend()
        self.get_fg_hwnd = get_fg_hwnd or get_foreground_window

    def insert_text(
        self,
        text: str,
        target_hwnd: int = 0,
        method: str = "clipboard",
        preserve_clipboard: bool = True,
        abort_on_focus_change: bool = True,
        restore_delay_s: float = 0.2,
    ) -> dict:
        if not text:
            return {"ok": False, "error": "Nothing to insert."}

        current_hwnd = self.get_fg_hwnd()
        if abort_on_focus_change and target_hwnd and current_hwnd and current_hwnd != target_hwnd:
            return {
                "ok": False,
                "error": "Active window changed before insertion; aborted to avoid typing into the wrong app.",
            }

        if not current_hwnd:
            return {"ok": False, "error": "No focused target window found."}

        if (method or "clipboard").lower() == "typewriter":
            ok = self.backend.send_unicode_text(text)
            return {"ok": ok, "method": "typewriter"} if ok else {
                "ok": False,
                "error": "Simulated typing failed (target window may be elevated/protected).",
            }

        # Clipboard insertion with guaranteed restoration
        had_prev = False
        prev_text: str | None = None
        if preserve_clipboard:
            had_prev, prev_text = self.backend.get_text()

        try:
            if not self.backend.set_text(text):
                return {"ok": False, "error": "Could not access Windows clipboard."}
            if not self.backend.send_ctrl_v():
                return {
                    "ok": False,
                    "error": "Paste simulation failed (target app may require administrator privileges).",
                }
            if restore_delay_s > 0:
                time.sleep(restore_delay_s)
            return {"ok": True, "method": "clipboard"}
        finally:
            if preserve_clipboard and had_prev:
                try:
                    if prev_text is not None:
                        self.backend.set_text(prev_text)
                    else:
                        self.backend.clear()
                except Exception:
                    pass
