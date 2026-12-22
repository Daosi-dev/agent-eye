"""Shared 64-bit-safe Win32 ctypes bindings, DPI awareness, UIPI checks, and safety guards."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import threading
from typing import Any

_IS_WINDOWS = os.name == "nt" and hasattr(ctypes, "WinDLL")

# Base scalar types
ULONG_PTR = ctypes.c_size_t
HWND = wintypes.HWND
HANDLE = wintypes.HANDLE
DWORD = wintypes.DWORD if _IS_WINDOWS else ctypes.c_uint32
WORD = wintypes.WORD
LONG = wintypes.LONG if _IS_WINDOWS else ctypes.c_int32
BOOL = wintypes.BOOL
UINT = wintypes.UINT if _IS_WINDOWS else ctypes.c_uint32
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

# Input constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VK_TO_VSC = 0

# Window & process constants
SW_RESTORE = 9
SW_SHOW = 5
GW_OWNER = 4
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
BM_CLICK = 0x00F5

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25
GA_ROOT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
FILETIME_EPOCH_DIFF_100NS = 116444736000000000

# Cursor / GDI composition constants
CURSOR_SHOWING = 0x00000001
DI_MASK = 0x0001
DI_NORMAL = 0x0003
BI_RGB = 0
DIB_RGB_COLORS = 0

# Integrity RIDs
SECURITY_MANDATORY_UNTRUSTED_RID = 0x0000
SECURITY_MANDATORY_LOW_RID = 0x1000
SECURITY_MANDATORY_MEDIUM_RID = 0x2000
SECURITY_MANDATORY_MEDIUM_PLUS_RID = 0x2100
SECURITY_MANDATORY_HIGH_RID = 0x3000
SECURITY_MANDATORY_SYSTEM_RID = 0x4000

# System metrics
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# Clipboard
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

# Safety rules
BLOCKED_SHORTCUT_BASES: tuple[frozenset[str], ...] = (
    frozenset({"alt", "f4"}),
    frozenset({"win", "l"}),
    frozenset({"win", "d"}),
    frozenset({"alt", "tab"}),
    frozenset({"win", "r"}),
    frozenset({"win", "x"}),
    frozenset({"win", "e"}),
    frozenset({"ctrl", "shift", "esc"}),
)

PROTECTED_PROCESSES: frozenset[str] = frozenset(
    {
        "csrss.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "smss.exe",
        "lsaiso.exe",
        "dwm.exe",
        "explorer.exe",
    }
)

# Virtual key map
VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "meta": 0x5B,
    "cmd": 0x5B,
    "super": 0x5B,
}
for _i in range(1, 25):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _c in "0123456789":
    VK_MAP[_c] = ord(_c)
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())

EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x21,
        0x22,
        0x23,
        0x24,
        0x25,
        0x26,
        0x27,
        0x28,
        0x2D,
        0x2E,
        0x5B,
        0x5C,
        0xA3,
        0xA5,
    }
)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", DWORD),
        ("wParamL", WORD),
        ("wParamH", WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", DWORD),
        ("_input", _INPUT_UNION),
    ]


if ctypes.sizeof(ctypes.c_void_p) == 8:
    assert ctypes.sizeof(INPUT) == 40, f"Expected 64-bit INPUT size 40, got {ctypes.sizeof(INPUT)}"


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", LONG),
        ("top", LONG),
        ("right", LONG),
        ("bottom", LONG),
    ]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("flags", DWORD),
        ("hwndActive", HWND),
        ("hwndFocus", HWND),
        ("hwndCapture", HWND),
        ("hwndMenuOwner", HWND),
        ("hwndMoveSize", HWND),
        ("hwndCaret", HWND),
        ("rcCaret", RECT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", DWORD), ("dwHighDateTime", DWORD)]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("flags", DWORD),
        ("hCursor", HANDLE),
        ("ptScreenPos", POINT),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", BOOL),
        ("xHotspot", DWORD),
        ("yHotspot", DWORD),
        ("hbmMask", HANDLE),
        ("hbmColor", HANDLE),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", LONG),
        ("bmWidth", LONG),
        ("bmHeight", LONG),
        ("bmWidthBytes", LONG),
        ("bmPlanes", WORD),
        ("bmBitsPixel", WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", DWORD),
        ("biWidth", LONG),
        ("biHeight", LONG),
        ("biPlanes", WORD),
        ("biBitCount", WORD),
        ("biCompression", DWORD),
        ("biSizeImage", DWORD),
        ("biXPelsPerMeter", LONG),
        ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD),
        ("biClrImportant", DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", DWORD * 3),
    ]


user32: Any | None = None
kernel32: Any | None = None
advapi32: Any | None = None
shcore: Any | None = None
shell32: Any | None = None
dwmapi: Any | None = None
gdi32: Any | None = None
WNDENUMPROC: Any | None = None
MONITORENUMPROC: Any | None = None

if _IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:
        shcore = None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    except OSError:
        shell32 = None
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        dwmapi = None
    try:
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    except OSError:
        gdi32 = None

    # Shared callback prototypes (configured once at import time for thread safety)
    WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        BOOL,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(RECT),
        LPARAM,
    )

    # Configure ALL Win32 signatures cleanly at import time for 64-bit pointer & thread safety
    user32.SendInput.argtypes = [UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = UINT
    user32.WindowFromPoint.argtypes = [POINT]
    user32.WindowFromPoint.restype = HWND
    user32.GetAncestor.argtypes = [HWND, UINT]
    user32.GetAncestor.restype = HWND
    user32.GetWindowTextLengthW.argtypes = [HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(DWORD)]
    user32.GetWindowThreadProcessId.restype = DWORD
    user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = BOOL
    user32.IsIconic.argtypes = [HWND]
    user32.IsIconic.restype = BOOL
    user32.IsWindowVisible.argtypes = [HWND]
    user32.IsWindowVisible.restype = BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = HWND
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = BOOL
    user32.BringWindowToTop.argtypes = [HWND]
    user32.BringWindowToTop.restype = BOOL
    user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
    user32.ShowWindow.restype = BOOL
    user32.AttachThreadInput.argtypes = [DWORD, DWORD, BOOL]
    user32.AttachThreadInput.restype = BOOL
    user32.GetGUIThreadInfo.argtypes = [DWORD, ctypes.POINTER(GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.MapVirtualKeyW.argtypes = [UINT, UINT]
    user32.MapVirtualKeyW.restype = UINT
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = BOOL
    user32.SendMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.SendMessageW.restype = LRESULT
    user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = BOOL
    user32.FindWindowExW.argtypes = [HWND, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = HWND
    user32.GetDlgItem.argtypes = [HWND, ctypes.c_int]
    user32.GetDlgItem.restype = HWND
    user32.EnumWindows.argtypes = [WNDENUMPROC, LPARAM]
    user32.EnumWindows.restype = BOOL
    user32.EnumChildWindows.argtypes = [HWND, WNDENUMPROC, LPARAM]
    user32.EnumChildWindows.restype = BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.EnumDisplayMonitors.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        MONITORENUMPROC,
        LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = BOOL
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = BOOL
    user32.GetProcessWindowStation.argtypes = []
    user32.GetProcessWindowStation.restype = HANDLE
    user32.GetThreadDesktop.argtypes = [DWORD]
    user32.GetThreadDesktop.restype = HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        DWORD,
        ctypes.POINTER(DWORD),
    ]
    user32.GetUserObjectInformationW.restype = BOOL
    if hasattr(user32, "GetCursorInfo"):
        user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
        user32.GetCursorInfo.restype = BOOL
    if hasattr(user32, "GetIconInfo"):
        user32.GetIconInfo.argtypes = [HANDLE, ctypes.POINTER(ICONINFO)]
        user32.GetIconInfo.restype = BOOL
    if hasattr(user32, "DrawIconEx"):
        user32.DrawIconEx.argtypes = [
            HANDLE,
            ctypes.c_int,
            ctypes.c_int,
            HANDLE,
            ctypes.c_int,
            ctypes.c_int,
            UINT,
            HANDLE,
            UINT,
        ]
        user32.DrawIconEx.restype = BOOL
    if hasattr(user32, "GetDC"):
        user32.GetDC.argtypes = [HWND]
        user32.GetDC.restype = HANDLE
    if hasattr(user32, "ReleaseDC"):
        user32.ReleaseDC.argtypes = [HWND, HANDLE]
        user32.ReleaseDC.restype = ctypes.c_int
    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = BOOL
    if hasattr(user32, "SetProcessDPIAware"):
        user32.SetProcessDPIAware.argtypes = []
        user32.SetProcessDPIAware.restype = BOOL

    if shcore is not None:
        if hasattr(shcore, "SetProcessDpiAwareness"):
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if hasattr(shcore, "GetDpiForMonitor"):
            shcore.GetDpiForMonitor.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(UINT),
                ctypes.POINTER(UINT),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long

    if shell32 is not None and hasattr(shell32, "IsUserAnAdmin"):
        shell32.IsUserAnAdmin.argtypes = []
        shell32.IsUserAnAdmin.restype = BOOL

    if dwmapi is not None and hasattr(dwmapi, "DwmGetWindowAttribute"):
        dwmapi.DwmGetWindowAttribute.argtypes = [HWND, DWORD, ctypes.c_void_p, DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    if gdi32 is not None:
        if hasattr(gdi32, "CreateCompatibleDC"):
            gdi32.CreateCompatibleDC.argtypes = [HANDLE]
            gdi32.CreateCompatibleDC.restype = HANDLE
        if hasattr(gdi32, "DeleteDC"):
            gdi32.DeleteDC.argtypes = [HANDLE]
            gdi32.DeleteDC.restype = BOOL
        if hasattr(gdi32, "CreateDIBSection"):
            gdi32.CreateDIBSection.argtypes = [
                HANDLE,
                ctypes.POINTER(BITMAPINFO),
                UINT,
                ctypes.POINTER(ctypes.c_void_p),
                HANDLE,
                DWORD,
            ]
            gdi32.CreateDIBSection.restype = HANDLE
        if hasattr(gdi32, "SelectObject"):
            gdi32.SelectObject.argtypes = [HANDLE, HANDLE]
            gdi32.SelectObject.restype = HANDLE
        if hasattr(gdi32, "DeleteObject"):
            gdi32.DeleteObject.argtypes = [HANDLE]
            gdi32.DeleteObject.restype = BOOL
        if hasattr(gdi32, "GetObjectW"):
            gdi32.GetObjectW.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p]
            gdi32.GetObjectW.restype = ctypes.c_int
        if hasattr(gdi32, "GdiFlush"):
            gdi32.GdiFlush.argtypes = []
            gdi32.GdiFlush.restype = BOOL

    kernel32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
    kernel32.OpenProcess.restype = HANDLE
    kernel32.CloseHandle.argtypes = [HANDLE]
    kernel32.CloseHandle.restype = BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [HANDLE, DWORD, wintypes.LPWSTR, ctypes.POINTER(DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = BOOL
    if hasattr(kernel32, "GetProcessTimes"):
        kernel32.GetProcessTimes.argtypes = [
            HANDLE,
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
        ]
        kernel32.GetProcessTimes.restype = BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = DWORD
    kernel32.GetCurrentProcessId.argtypes = []
    kernel32.GetCurrentProcessId.restype = DWORD
    kernel32.GlobalAlloc.argtypes = [UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    user32.OpenClipboard.argtypes = [HWND]
    user32.OpenClipboard.restype = BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = BOOL
    user32.GetClipboardData.argtypes = [UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    advapi32.OpenProcessToken.argtypes = [HANDLE, DWORD, ctypes.POINTER(HANDLE)]
    advapi32.OpenProcessToken.restype = BOOL
    advapi32.GetTokenInformation.argtypes = [
        HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        DWORD,
        ctypes.POINTER(DWORD),
    ]
    advapi32.GetTokenInformation.restype = BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(DWORD)

_DPI_INITIALIZED = False
_SELF_PID: int = int(kernel32.GetCurrentProcessId()) if kernel32 is not None else os.getpid()
_SELF_INTEGRITY_LOCK = threading.Lock()
_SELF_INTEGRITY_CACHE: tuple[int | None, str] | None = None


def enable_dpi_awareness() -> str:
    """Lock Per-Monitor DPI Awareness v2 so coordinates match physical screen pixels."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return "already_initialized"
    try:
        if hasattr(user32, "SetProcessDpiAwarenessContext") and user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(-4)
        ):
            _DPI_INITIALIZED = True
            return "per_monitor_v2"
    except Exception:
        pass
    if shcore is not None:
        try:
            hr = shcore.SetProcessDpiAwareness(2)
            if hr in (0, -2147024891):  # S_OK or E_ACCESSDENIED (already set)
                _DPI_INITIALIZED = True
                return "per_monitor_v1"
        except Exception:
            pass
    try:
        user32.SetProcessDPIAware()
        _DPI_INITIALIZED = True
        return "system_dpi_aware"
    except Exception:
        return "unaware"


def get_state_dir() -> Path:
    """Return runtime state directory (%LOCALAPPDATA%\\AntigravityControl or AGY_CONTROL_HOME)."""
    override = os.environ.get("AGY_CONTROL_HOME")
    if override:
        path = Path(override)
    else:
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(local_app_data) / "AntigravityControl"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def set_cursor_pos(x: int, y: int) -> bool:
    return bool(user32.SetCursorPos(int(x), int(y)))


def get_foreground_window() -> int:
    if user32 is None:
        return 0
    return int(user32.GetForegroundWindow() or 0)


def window_from_point(x: int, y: int) -> int:
    if user32 is None:
        return 0
    hwnd = user32.WindowFromPoint(POINT(int(x), int(y)))
    if not hwnd:
        return 0
    root = user32.GetAncestor(hwnd, GA_ROOT)
    return int(root or hwnd)


def _get_window_title(hwnd: int) -> str:
    if user32 is None or not hwnd:
        return ""
    title_len = user32.GetWindowTextLengthW(hwnd)
    if title_len <= 0:
        return ""
    title_buf = ctypes.create_unicode_buffer(title_len + 2)
    user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
    return title_buf.value


def _get_window_class(hwnd: int) -> str:
    if user32 is None or not hwnd:
        return ""
    cls_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
    return cls_buf.value


def get_process_name(pid: int) -> str:
    if not pid or kernel32 is None:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def get_process_creation_time(pid: int) -> int:
    """Return process creation time as Unix-epoch microseconds (0 on failure or non-Windows)."""
    if not pid or int(pid) <= 0 or kernel32 is None or not hasattr(kernel32, "GetProcessTimes"):
        return 0
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return 0
    try:
        ft_create = FILETIME()
        ft_exit = FILETIME()
        ft_kernel = FILETIME()
        ft_user = FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(ft_create),
            ctypes.byref(ft_exit),
            ctypes.byref(ft_kernel),
            ctypes.byref(ft_user),
        ):
            return 0
        ft_100ns = (int(ft_create.dwHighDateTime) << 32) | int(ft_create.dwLowDateTime)
        if ft_100ns <= FILETIME_EPOCH_DIFF_100NS:
            return 0
        return (ft_100ns - FILETIME_EPOCH_DIFF_100NS) // 10
    except Exception:
        return 0
    finally:
        kernel32.CloseHandle(handle)


def _format_runtime_id(runtime_id: str | tuple[int, ...] | list[int] | None) -> str:
    if runtime_id is None:
        return ""
    if isinstance(runtime_id, (tuple, list)):
        return ".".join(str(x) for x in runtime_id)
    return str(runtime_id)


def _hash_process_generation(
    hwnd: int,
    pid: int,
    creation_time: int,
    runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> str:
    rid_str = _format_runtime_id(runtime_id)
    raw = f"{int(hwnd or 0)}|{int(pid or 0)}|{int(creation_time or 0)}|{rid_str}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def get_process_generation(
    hwnd: int,
    pid: int | None = None,
    runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> str:
    """Return deterministic 24-char SHA-256 digest of hwnd|pid|creation_time|runtime_id."""
    hwnd_val = int(hwnd or 0)
    if pid is None:
        pid_val = 0
        if hwnd_val and user32 is not None:
            try:
                pid_buf = DWORD(0)
                user32.GetWindowThreadProcessId(hwnd_val, ctypes.byref(pid_buf))
                pid_val = int(pid_buf.value)
            except Exception:
                pid_val = 0
    else:
        pid_val = int(pid or 0)
    creation_time = get_process_creation_time(pid_val) if pid_val > 0 else 0
    return _hash_process_generation(hwnd_val, pid_val, creation_time, runtime_id)


def get_dwm_extended_frame_bounds(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return DWMWA_EXTENDED_FRAME_BOUNDS (left, top, right, bottom) with fallback to GetWindowRect."""
    if not hwnd:
        return None
    hwnd_val = int(hwnd)
    if dwmapi is not None and hasattr(dwmapi, "DwmGetWindowAttribute"):
        try:
            rect = RECT()
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd_val,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
                return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:
            pass
    if user32 is not None:
        try:
            rect = RECT()
            if user32.GetWindowRect(hwnd_val, ctypes.byref(rect)):
                return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:
            pass
    return None


def hit_test_point(x: int, y: int) -> dict[str, Any]:
    """Hit-test screen coordinates via WindowFromPoint + GA_ROOT for pointer preflight diagnostics."""
    px, py = int(x), int(y)
    if user32 is None:
        return {
            "ok": False,
            "point": [px, py],
            "hwnd": 0,
            "root_hwnd": 0,
            "reason": "non_windows",
        }
    hwnd = int(user32.WindowFromPoint(POINT(px, py)) or 0)
    if not hwnd:
        return {
            "ok": False,
            "point": [px, py],
            "hwnd": 0,
            "root_hwnd": 0,
            "class_name": "",
            "root_title": "",
            "pid": 0,
            "process_name": "",
            "creation_time": 0,
            "process_generation": "",
        }
    root = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    pid_buf = DWORD(0)
    user32.GetWindowThreadProcessId(root, ctypes.byref(pid_buf))
    pid_val = int(pid_buf.value)
    creation_time = get_process_creation_time(pid_val)
    return {
        "ok": True,
        "point": [px, py],
        "hwnd": hwnd,
        "root_hwnd": root,
        "class_name": _get_window_class(hwnd),
        "root_title": _get_window_title(root),
        "pid": pid_val,
        "process_name": get_process_name(pid_val),
        "creation_time": creation_time,
        "process_generation": _hash_process_generation(root, pid_val, creation_time),
    }


def _cursor_bitmap_size(icon_info: ICONINFO) -> tuple[int, int]:
    default_size = 64
    if gdi32 is None or not hasattr(gdi32, "GetObjectW"):
        return default_size, default_size
    try:
        bm = BITMAP()
        if icon_info.hbmColor:
            if gdi32.GetObjectW(icon_info.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm)):
                w = max(16, min(256, abs(int(bm.bmWidth))))
                h = max(16, min(256, abs(int(bm.bmHeight))))
                return w, h
        elif icon_info.hbmMask:
            if gdi32.GetObjectW(icon_info.hbmMask, ctypes.sizeof(bm), ctypes.byref(bm)):
                w = max(16, min(256, abs(int(bm.bmWidth))))
                # Monochrome cursor masks stack AND and XOR planes vertically.
                raw_h = abs(int(bm.bmHeight))
                h = max(16, min(256, raw_h // 2 if raw_h >= 2 else raw_h))
                return w, h
    except Exception:
        pass
    return default_size, default_size


def compose_cursor_on_image(
    pil_img: Any,
    origin_x: int = 0,
    origin_y: int = 0,
) -> tuple[Any, dict[str, Any]]:
    """Composite the live Windows cursor onto pil_img using GetCursorInfo/GetIconInfo/DrawIconEx."""
    if pil_img is None:
        return pil_img, {"composed": False, "reason": "no_image"}
    if not _IS_WINDOWS or user32 is None or gdi32 is None:
        return pil_img, {"composed": False, "reason": "unavailable_non_windows"}
    required_user = ("GetCursorInfo", "GetIconInfo", "DrawIconEx", "GetDC", "ReleaseDC")
    required_gdi = ("CreateCompatibleDC", "DeleteDC", "CreateDIBSection", "SelectObject", "DeleteObject")
    if not all(hasattr(user32, fn) for fn in required_user) or not all(
        hasattr(gdi32, fn) for fn in required_gdi
    ):
        return pil_img, {"composed": False, "reason": "gdi_unavailable"}

    try:
        from PIL import Image
    except ImportError:
        return pil_img, {"composed": False, "reason": "pillow_unavailable"}

    screen_dc = None
    mem_dc = None
    hbm = None
    old_obj = None
    icon_info = ICONINFO()
    have_icon_info = False

    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(ci)):
            return pil_img, {"composed": False, "reason": "get_cursor_info_failed"}

        cursor_x = int(ci.ptScreenPos.x)
        cursor_y = int(ci.ptScreenPos.y)
        image_x = cursor_x - int(origin_x)
        image_y = cursor_y - int(origin_y)
        if not (int(ci.flags) & CURSOR_SHOWING) or not ci.hCursor:
            return pil_img, {
                "composed": False,
                "reason": "cursor_hidden",
                "screen_xy": [cursor_x, cursor_y],
                "image_xy": [image_x, image_y],
            }

        if not user32.GetIconInfo(ci.hCursor, ctypes.byref(icon_info)):
            return pil_img, {
                "composed": False,
                "reason": "get_icon_info_failed",
                "screen_xy": [cursor_x, cursor_y],
                "image_xy": [image_x, image_y],
            }
        have_icon_info = True

        hotspot_x = int(icon_info.xHotspot)
        hotspot_y = int(icon_info.yHotspot)
        cur_w, cur_h = _cursor_bitmap_size(icon_info)
        draw_x = image_x - hotspot_x
        draw_y = image_y - hotspot_y

        if (
            draw_x >= pil_img.width
            or draw_y >= pil_img.height
            or draw_x + cur_w <= 0
            or draw_y + cur_h <= 0
        ):
            return pil_img, {
                "composed": False,
                "reason": "cursor_out_of_bounds",
                "screen_xy": [cursor_x, cursor_y],
                "image_xy": [image_x, image_y],
                "hotspot": [hotspot_x, hotspot_y],
            }

        screen_dc = user32.GetDC(None)
        if not screen_dc:
            return pil_img, {"composed": False, "reason": "get_dc_failed"}
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return pil_img, {"composed": False, "reason": "create_dc_failed"}

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = cur_w
        bmi.bmiHeader.biHeight = -cur_h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(
            mem_dc,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbm or not bits_ptr:
            return pil_img, {"composed": False, "reason": "create_dib_failed"}

        old_obj = gdi32.SelectObject(mem_dc, hbm)
        buf_len = cur_w * cur_h * 4
        ctypes.memset(bits_ptr, 0, buf_len)
        if not user32.DrawIconEx(mem_dc, 0, 0, ci.hCursor, cur_w, cur_h, 0, None, DI_NORMAL):
            return pil_img, {"composed": False, "reason": "draw_icon_failed"}
        if hasattr(gdi32, "GdiFlush"):
            gdi32.GdiFlush()

        raw_black = ctypes.string_at(bits_ptr, buf_len)
        overlay = Image.frombytes("RGBA", (cur_w, cur_h), raw_black, "raw", "BGRA")

        # Legacy non-alpha / monochrome cursors (e.g. I-beam) leave alpha=0 across the DIB.
        if overlay.getchannel("A").getextrema() == (0, 0):
            ctypes.memset(bits_ptr, 0xFF, buf_len)
            user32.DrawIconEx(mem_dc, 0, 0, ci.hCursor, cur_w, cur_h, 0, None, DI_NORMAL)
            if hasattr(gdi32, "GdiFlush"):
                gdi32.GdiFlush()
            raw_white = ctypes.string_at(bits_ptr, buf_len)
            repaired = bytearray(buf_len)
            for idx in range(0, buf_len, 4):
                bb, bg, br = raw_black[idx], raw_black[idx + 1], raw_black[idx + 2]
                wb, wg, wr = raw_white[idx], raw_white[idx + 1], raw_white[idx + 2]
                if bb == 0 and bg == 0 and br == 0 and wb == 255 and wg == 255 and wr == 255:
                    continue  # transparent
                if bb == 255 and bg == 255 and br == 255 and wb == 0 and wg == 0 and wr == 0:
                    repaired[idx + 3] = 255  # XOR inverted pixel rendered dark
                else:
                    repaired[idx] = bb
                    repaired[idx + 1] = bg
                    repaired[idx + 2] = br
                    repaired[idx + 3] = 255
            overlay = Image.frombytes("RGBA", (cur_w, cur_h), bytes(repaired), "raw", "BGRA")

        # Crop overlay if cursor partially crosses the top/left/right/bottom border.
        src_x0 = max(0, -draw_x)
        src_y0 = max(0, -draw_y)
        dst_x = max(0, draw_x)
        dst_y = max(0, draw_y)
        src_x1 = min(cur_w, pil_img.width - draw_x)
        src_y1 = min(cur_h, pil_img.height - draw_y)
        if src_x1 <= src_x0 or src_y1 <= src_y0:
            return pil_img, {
                "composed": False,
                "reason": "cursor_out_of_bounds",
                "screen_xy": [cursor_x, cursor_y],
                "image_xy": [image_x, image_y],
                "hotspot": [hotspot_x, hotspot_y],
            }
        cropped = overlay.crop((src_x0, src_y0, src_x1, src_y1))
        base = pil_img.convert("RGBA") if pil_img.mode != "RGBA" else pil_img.copy()
        base.alpha_composite(cropped, dest=(dst_x, dst_y))
        out_img = base.convert(pil_img.mode) if pil_img.mode != "RGBA" else base
        return out_img, {
            "composed": True,
            "screen_xy": [cursor_x, cursor_y],
            "image_xy": [image_x, image_y],
            "hotspot": [hotspot_x, hotspot_y],
            "size": [cur_w, cur_h],
        }
    except Exception as exc:
        return pil_img, {"composed": False, "reason": f"error: {exc}"}
    finally:
        if mem_dc and old_obj:
            try:
                gdi32.SelectObject(mem_dc, old_obj)
            except Exception:
                pass
        if hbm:
            try:
                gdi32.DeleteObject(hbm)
            except Exception:
                pass
        if mem_dc:
            try:
                gdi32.DeleteDC(mem_dc)
            except Exception:
                pass
        if screen_dc:
            try:
                user32.ReleaseDC(None, screen_dc)
            except Exception:
                pass
        if have_icon_info:
            if icon_info.hbmMask:
                try:
                    gdi32.DeleteObject(icon_info.hbmMask)
                except Exception:
                    pass
            if icon_info.hbmColor:
                try:
                    gdi32.DeleteObject(icon_info.hbmColor)
                except Exception:
                    pass


def get_window_info(hwnd: int) -> dict[str, Any]:
    if not hwnd or user32 is None:
        return {
            "hwnd": 0,
            "title": "",
            "class_name": "",
            "pid": 0,
            "process_name": "",
            "creation_time": 0,
            "process_generation": "",
            "rect": (0, 0, 0, 0),
            "is_iconic": False,
            "is_visible": False,
        }
    title = _get_window_title(hwnd)
    cls_name = _get_window_class(hwnd)

    pid = DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    pid_val = int(pid.value)
    creation_time = get_process_creation_time(pid_val)

    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))

    return {
        "hwnd": int(hwnd),
        "title": title,
        "class_name": cls_name,
        "pid": pid_val,
        "process_name": get_process_name(pid_val),
        "creation_time": creation_time,
        "process_generation": _hash_process_generation(int(hwnd), pid_val, creation_time),
        "rect": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
        "is_iconic": bool(user32.IsIconic(hwnd)),
        "is_visible": bool(user32.IsWindowVisible(hwnd)),
    }


def find_windows(
    title_query: str | None = None,
    process_query: str | None = None,
    class_query: str | None = None,
    visible_only: bool = True,
) -> list[dict[str, Any]]:
    if user32 is None or WNDENUMPROC is None:
        return []
    results: list[dict[str, Any]] = []

    title_l = title_query.lower() if title_query else None
    proc_l = process_query.lower() if process_query else None
    cls_l = class_query.lower() if class_query else None

    def _cb(hwnd: int, _lparam: int) -> bool:
        is_visible = bool(user32.IsWindowVisible(hwnd))
        if visible_only and not is_visible:
            return True

        # Filter by title and class BEFORE OpenProcess / QueryFullProcessImageNameW
        title: str | None = None
        if title_l is not None:
            title = _get_window_title(hwnd)
            if title_l not in title.lower():
                return True

        cls_name: str | None = None
        if cls_l is not None:
            cls_name = _get_window_class(hwnd)
            if cls_l not in cls_name.lower():
                return True

        pid = DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)
        proc_name = get_process_name(pid_val)
        if proc_l is not None and proc_l not in proc_name.lower():
            return True

        if title is None:
            title = _get_window_title(hwnd)
        if cls_name is None:
            cls_name = _get_window_class(hwnd)

        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        creation_time = get_process_creation_time(pid_val)

        results.append(
            {
                "hwnd": int(hwnd),
                "title": title,
                "class_name": cls_name,
                "pid": pid_val,
                "process_name": proc_name,
                "creation_time": creation_time,
                "process_generation": _hash_process_generation(int(hwnd), pid_val, creation_time),
                "rect": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                "is_iconic": bool(user32.IsIconic(hwnd)),
                "is_visible": is_visible,
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def get_gui_thread_info(hwnd: int = 0) -> dict[str, Any]:
    tid = 0
    if hwnd:
        pid = DWORD(0)
        tid = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(GUITHREADINFO)
    ok = user32.GetGUIThreadInfo(tid, ctypes.byref(info))
    if not ok:
        return {
            "ok": False,
            "hwnd_active": 0,
            "hwnd_focus": 0,
            "hwnd_caret": 0,
            "caret_rect": (0, 0, 0, 0),
        }
    return {
        "ok": True,
        "hwnd_active": int(info.hwndActive or 0),
        "hwnd_focus": int(info.hwndFocus or 0),
        "hwnd_caret": int(info.hwndCaret or 0),
        "caret_rect": (
            int(info.rcCaret.left),
            int(info.rcCaret.top),
            int(info.rcCaret.right),
            int(info.rcCaret.bottom),
        ),
    }


def integrity_label(rid: int | None) -> str:
    if rid is None:
        return "unknown"
    if rid < SECURITY_MANDATORY_LOW_RID:
        return "untrusted"
    if rid < SECURITY_MANDATORY_MEDIUM_RID:
        return "low"
    if rid < SECURITY_MANDATORY_HIGH_RID:
        return "medium"
    if rid < SECURITY_MANDATORY_SYSTEM_RID:
        return "high"
    return "system"


def _query_process_integrity_level(target_pid: int) -> tuple[int | None, str]:
    if kernel32 is None or advapi32 is None:
        return None, "unknown"
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
    if not h_proc:
        # Access denied when opening higher-integrity or protected process token
        err = ctypes.get_last_error()
        if err == 5:  # ERROR_ACCESS_DENIED
            return SECURITY_MANDATORY_HIGH_RID, "high_or_protected"
        return None, "unknown"
    h_tok = HANDLE()
    try:
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            err = ctypes.get_last_error()
            if err == 5:
                return SECURITY_MANDATORY_HIGH_RID, "high_or_protected"
            return None, "unknown"
        needed = DWORD(0)
        advapi32.GetTokenInformation(h_tok, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            return None, "unknown"
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
            h_tok, TOKEN_INTEGRITY_LEVEL, buf, needed.value, ctypes.byref(needed)
        ):
            return None, "unknown"
        tml = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
        count_ptr = advapi32.GetSidSubAuthorityCount(tml.Label.Sid)
        if not count_ptr:
            return None, "unknown"
        sub_count = count_ptr.contents.value
        if sub_count == 0:
            return None, "unknown"
        rid_ptr = advapi32.GetSidSubAuthority(tml.Label.Sid, sub_count - 1)
        rid = int(rid_ptr.contents.value)
        return rid, integrity_label(rid)
    finally:
        if h_tok:
            kernel32.CloseHandle(h_tok)
        kernel32.CloseHandle(h_proc)


def get_current_integrity_level(refresh: bool = False) -> tuple[int | None, str]:
    """Return cached (rid, label) for the current process, queried once per process."""
    global _SELF_INTEGRITY_CACHE
    if not refresh and _SELF_INTEGRITY_CACHE is not None:
        return _SELF_INTEGRITY_CACHE
    with _SELF_INTEGRITY_LOCK:
        if not refresh and _SELF_INTEGRITY_CACHE is not None:
            return _SELF_INTEGRITY_CACHE
        res = _query_process_integrity_level(_SELF_PID)
        _SELF_INTEGRITY_CACHE = res
        return res


def get_process_integrity_level(pid: int | None = None) -> tuple[int | None, str]:
    if pid is None or int(pid) == _SELF_PID:
        return get_current_integrity_level()
    return _query_process_integrity_level(int(pid))


def check_uipi_access(target_hwnd: int) -> dict[str, Any]:
    """Check in <1ms whether the current daemon can send UI input to target_hwnd."""
    cur_rid, cur_label = get_current_integrity_level()
    if not target_hwnd or user32 is None:
        return {
            "allowed": True,
            "current_rid": cur_rid,
            "current_label": cur_label,
            "target_rid": None,
            "target_label": "unknown",
        }
    pid = DWORD(0)
    user32.GetWindowThreadProcessId(target_hwnd, ctypes.byref(pid))
    tgt_rid, tgt_label = get_process_integrity_level(int(pid.value))
    if cur_rid is not None and tgt_rid is not None and tgt_rid > cur_rid:
        return {
            "allowed": False,
            "current_rid": cur_rid,
            "current_label": cur_label,
            "target_rid": tgt_rid,
            "target_label": tgt_label,
            "target_pid": int(pid.value),
        }
    return {
        "allowed": True,
        "current_rid": cur_rid,
        "current_label": cur_label,
        "target_rid": tgt_rid,
        "target_label": tgt_label,
        "target_pid": int(pid.value),
    }


def normalize_shortcut(combo: str) -> list[str]:
    aliases = {
        "control": "ctrl",
        "lctrl": "ctrl",
        "rctrl": "ctrl",
        "lshift": "shift",
        "rshift": "shift",
        "lalt": "alt",
        "ralt": "alt",
        "menu": "alt",
        "meta": "win",
        "cmd": "win",
        "super": "win",
        "lwin": "win",
        "rwin": "win",
        "return": "enter",
        "escape": "esc",
        "del": "delete",
    }
    tokens: list[str] = []
    for raw in combo.lower().replace("-", "+").split("+"):
        part = raw.strip()
        if not part:
            continue
        tokens.append(aliases.get(part, part))
    return tokens


def is_blocked_shortcut(combo: str, force: bool = False) -> tuple[bool, str | None]:
    if force:
        return False, None
    tokens = set(normalize_shortcut(combo))
    for blocked in BLOCKED_SHORTCUT_BASES:
        if blocked.issubset(tokens):
            return True, "+".join(sorted(blocked))
    return False, None


def is_process_elevated() -> bool:
    """Return True if the current process has Administrator elevation."""
    try:
        if shell32 is not None and hasattr(shell32, "IsUserAnAdmin"):
            return bool(shell32.IsUserAnAdmin() != 0)
        return bool(ctypes.windll.shell32.IsUserAnAdmin() != 0)
    except Exception:
        rid, _ = get_current_integrity_level()
        return rid is not None and rid >= SECURITY_MANDATORY_HIGH_RID


def get_integrity_tag() -> str:
    """Return 'high' for elevated Admin sessions and 'medium' for standard sessions."""
    return "high" if is_process_elevated() else "medium"


def close_window_safe(hwnd: int) -> dict[str, Any]:
    """Close a window safely after verifying protected-process and UIPI boundaries."""
    if not hwnd:
        return {"ok": False, "code": "WINDOW_NOT_FOUND", "error": "No target window handle."}
    info = get_window_info(hwnd)
    proc_name = str(info.get("process_name", ""))
    if is_protected_process(proc_name):
        return {
            "ok": False,
            "code": "PROTECTED_PROCESS",
            "process_name": proc_name,
            "error": f"Refusing to close protected OS/shell process '{proc_name}'.",
        }
    uipi = check_uipi_access(hwnd)
    if not uipi["allowed"]:
        return {
            "ok": False,
            "code": "ELEVATION_REQUIRED",
            "error": f"Window '{info.get('title', '')}' requires '{uipi['target_label']}' integrity.",
            "uipi": uipi,
        }
    posted = bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
    return {
        "ok": posted,
        "tier": "tier2_uia",
        "hwnd": int(hwnd),
        "title": info.get("title", ""),
        "process_name": proc_name,
    }


def is_protected_process(process_name: str) -> bool:
    return process_name.strip().lower() in PROTECTED_PROCESSES


def is_panic_pressed() -> bool:
    """Detect physical emergency stop hotkey Ctrl+Alt+Esc."""
    ctrl = (user32.GetAsyncKeyState(0x11) & 0x8000) != 0
    alt = (user32.GetAsyncKeyState(0x12) & 0x8000) != 0
    esc = (user32.GetAsyncKeyState(0x1B) & 0x8000) != 0
    return ctrl and alt and esc


def get_desktop_environment() -> dict[str, Any]:
    """Return WindowStation and ThreadDesktop names without crossing desktop boundaries."""
    winsta_name = ""
    desktop_name = ""
    try:
        hwinsta = user32.GetProcessWindowStation()
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        needed = DWORD(0)
        if hwinsta:
            buf = ctypes.create_unicode_buffer(128)
            if user32.GetUserObjectInformationW(hwinsta, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                winsta_name = buf.value
        if hdesk:
            buf = ctypes.create_unicode_buffer(128)
            if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                desktop_name = buf.value
    except Exception:
        pass
    return {
        "window_station": winsta_name,
        "thread_desktop": desktop_name,
        "is_interactive_default": desktop_name.lower() == "default",
    }


def send_inputs(inputs: list[INPUT]) -> int:
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))
