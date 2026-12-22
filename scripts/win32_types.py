"""64-bit-safe Win32 scalar types, constants, ctypes structures, and API prototypes."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Any

_IS_WINDOWS = os.name == "nt" and hasattr(ctypes, "WinDLL")

# Base scalar types
ULONG_PTR = ctypes.c_size_t
HWND, HANDLE, WORD, BOOL = wintypes.HWND, wintypes.HANDLE, wintypes.WORD, wintypes.BOOL
DWORD = wintypes.DWORD if _IS_WINDOWS else ctypes.c_uint32
LONG = wintypes.LONG if _IS_WINDOWS else ctypes.c_int32
UINT = wintypes.UINT if _IS_WINDOWS else ctypes.c_uint32
WPARAM, LPARAM, LRESULT = ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_ssize_t

# Input constants
INPUT_MOUSE, INPUT_KEYBOARD, INPUT_HARDWARE = 0, 1, 2
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
KEYEVENTF_UNICODE, KEYEVENTF_SCANCODE = 0x0004, 0x0008
MAPVK_VK_TO_VSC = 0

# Window & process constants
SW_SHOW, SW_RESTORE, GW_OWNER, GA_ROOT = 5, 9, 4, 2
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, WM_CLOSE, WM_COMMAND = 0x000C, 0x000D, 0x000E, 0x0010, 0x0111
WM_LBUTTONDOWN, WM_LBUTTONUP, BM_CLICK = 0x0201, 0x0202, 0x00F5
PROCESS_QUERY_LIMITED_INFORMATION, TOKEN_QUERY, TOKEN_INTEGRITY_LEVEL = 0x1000, 0x0008, 25
DWMWA_EXTENDED_FRAME_BOUNDS = 9
FILETIME_EPOCH_DIFF_100NS = 116444736000000000

# Cursor / GDI, metrics & clipboard
CURSOR_SHOWING, DI_MASK, DI_NORMAL, BI_RGB, DIB_RGB_COLORS = 0x0001, 0x0001, 0x0003, 0, 0
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002

# Integrity RIDs
SECURITY_MANDATORY_UNTRUSTED_RID = 0x0000
SECURITY_MANDATORY_LOW_RID = 0x1000
SECURITY_MANDATORY_MEDIUM_RID = 0x2000
SECURITY_MANDATORY_MEDIUM_PLUS_RID = 0x2100
SECURITY_MANDATORY_HIGH_RID = 0x3000
SECURITY_MANDATORY_SYSTEM_RID = 0x4000

# Safety rules
BLOCKED_SHORTCUT_BASES: tuple[frozenset[str], ...] = (
    frozenset({"alt", "f4"}), frozenset({"win", "l"}), frozenset({"win", "d"}),
    frozenset({"alt", "tab"}), frozenset({"win", "r"}), frozenset({"win", "x"}),
    frozenset({"win", "e"}), frozenset({"ctrl", "shift", "esc"}),
)
PROTECTED_PROCESSES: frozenset[str] = frozenset({
    "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "smss.exe", "lsaiso.exe", "dwm.exe", "explorer.exe",
})

# Virtual key map
VK_MAP: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "meta": 0x5B, "cmd": 0x5B, "super": 0x5B,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{c: ord(c) for c in "0123456789"},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
}
EXTENDED_VKS: frozenset[int] = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5,
})


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", LONG), ("dy", LONG), ("mouseData", DWORD), ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [("type", DWORD), ("_input", _INPUT_UNION)]


if ctypes.sizeof(ctypes.c_void_p) == 8:
    assert ctypes.sizeof(INPUT) == 40, f"Expected 64-bit INPUT size 40, got {ctypes.sizeof(INPUT)}"


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD), ("flags", DWORD), ("hwndActive", HWND), ("hwndFocus", HWND),
        ("hwndCapture", HWND), ("hwndMenuOwner", HWND), ("hwndMoveSize", HWND),
        ("hwndCaret", HWND), ("rcCaret", RECT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
        ("dwFlags", DWORD), ("szDevice", wintypes.WCHAR * 32),
    ]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", DWORD), ("dwHighDateTime", DWORD)]


class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", DWORD), ("flags", DWORD), ("hCursor", HANDLE), ("ptScreenPos", POINT)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", BOOL), ("xHotspot", DWORD), ("yHotspot", DWORD), ("hbmMask", HANDLE), ("hbmColor", HANDLE)]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", LONG), ("bmWidth", LONG), ("bmHeight", LONG), ("bmWidthBytes", LONG),
        ("bmPlanes", WORD), ("bmBitsPixel", WORD), ("bmBits", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", DWORD), ("biWidth", LONG), ("biHeight", LONG), ("biPlanes", WORD),
        ("biBitCount", WORD), ("biCompression", DWORD), ("biSizeImage", DWORD),
        ("biXPelsPerMeter", LONG), ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD), ("biClrImportant", DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", DWORD * 3)]


def _load_dll(name: str) -> Any | None:
    try:
        return ctypes.WinDLL(name, use_last_error=True)
    except OSError:
        return None


def _bind(dll: Any | None, specs: list[tuple[str, list[Any], Any]]) -> None:
    if dll is None:
        return
    for name, argtypes, restype in specs:
        fn = getattr(dll, name, None)
        if fn is not None:
            fn.argtypes = argtypes
            fn.restype = restype


user32 = kernel32 = advapi32 = shcore = shell32 = dwmapi = gdi32 = None
WNDENUMPROC = MONITORENUMPROC = None

if _IS_WINDOWS:
    _VP, _INT, _P = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    shcore, shell32, dwmapi, gdi32 = (_load_dll(n) for n in ("shcore", "shell32", "dwmapi", "gdi32"))

    WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(BOOL, _VP, _VP, _P(RECT), LPARAM)

    _bind(user32, [
        ("SendInput", [UINT, _P(INPUT), _INT], UINT),
        ("WindowFromPoint", [POINT], HWND),
        ("GetAncestor", [HWND, UINT], HWND),
        ("GetWindowTextLengthW", [HWND], _INT),
        ("GetWindowTextW", [HWND, wintypes.LPWSTR, _INT], _INT),
        ("GetClassNameW", [HWND, wintypes.LPWSTR, _INT], _INT),
        ("GetWindowThreadProcessId", [HWND, _P(DWORD)], DWORD),
        ("GetWindowRect", [HWND, _P(RECT)], BOOL),
        ("IsIconic", [HWND], BOOL),
        ("IsWindowVisible", [HWND], BOOL),
        ("GetForegroundWindow", [], HWND),
        ("SetForegroundWindow", [HWND], BOOL),
        ("BringWindowToTop", [HWND], BOOL),
        ("ShowWindow", [HWND, _INT], BOOL),
        ("AttachThreadInput", [DWORD, DWORD, BOOL], BOOL),
        ("GetGUIThreadInfo", [DWORD, _P(GUITHREADINFO)], BOOL),
        ("GetAsyncKeyState", [_INT], ctypes.c_short),
        ("MapVirtualKeyW", [UINT, UINT], UINT),
        ("GetCursorPos", [_P(POINT)], BOOL),
        ("SetCursorPos", [_INT, _INT], BOOL),
        ("SendMessageW", [HWND, UINT, WPARAM, LPARAM], LRESULT),
        ("PostMessageW", [HWND, UINT, WPARAM, LPARAM], BOOL),
        ("FindWindowExW", [HWND, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], HWND),
        ("GetDlgItem", [HWND, _INT], HWND),
        ("EnumWindows", [WNDENUMPROC, LPARAM], BOOL),
        ("EnumChildWindows", [HWND, WNDENUMPROC, LPARAM], BOOL),
        ("GetSystemMetrics", [_INT], _INT),
        ("EnumDisplayMonitors", [_VP, _VP, MONITORENUMPROC, LPARAM], BOOL),
        ("GetMonitorInfoW", [_VP, _P(MONITORINFOEXW)], BOOL),
        ("GetProcessWindowStation", [], HANDLE),
        ("GetThreadDesktop", [DWORD], HANDLE),
        ("GetUserObjectInformationW", [HANDLE, _INT, _VP, DWORD, _P(DWORD)], BOOL),
        ("GetCursorInfo", [_P(CURSORINFO)], BOOL),
        ("GetIconInfo", [HANDLE, _P(ICONINFO)], BOOL),
        ("DrawIconEx", [HANDLE, _INT, _INT, HANDLE, _INT, _INT, UINT, HANDLE, UINT], BOOL),
        ("GetDC", [HWND], HANDLE),
        ("ReleaseDC", [HWND, HANDLE], _INT),
        ("SetProcessDpiAwarenessContext", [_VP], BOOL),
        ("SetProcessDPIAware", [], BOOL),
        ("OpenClipboard", [HWND], BOOL),
        ("CloseClipboard", [], BOOL),
        ("EmptyClipboard", [], BOOL),
        ("GetClipboardData", [UINT], _VP),
        ("SetClipboardData", [UINT, _VP], _VP),
    ])
    _bind(shcore, [
        ("SetProcessDpiAwareness", [_INT], ctypes.c_long),
        ("GetDpiForMonitor", [_VP, _INT, _P(UINT), _P(UINT)], ctypes.c_long),
    ])
    _bind(shell32, [("IsUserAnAdmin", [], BOOL)])
    _bind(dwmapi, [("DwmGetWindowAttribute", [HWND, DWORD, _VP, DWORD], ctypes.c_long)])
    _bind(gdi32, [
        ("CreateCompatibleDC", [HANDLE], HANDLE),
        ("DeleteDC", [HANDLE], BOOL),
        ("CreateDIBSection", [HANDLE, _P(BITMAPINFO), UINT, _P(_VP), HANDLE, DWORD], HANDLE),
        ("SelectObject", [HANDLE, HANDLE], HANDLE),
        ("DeleteObject", [HANDLE], BOOL),
        ("GetObjectW", [HANDLE, _INT, _VP], _INT),
        ("GdiFlush", [], BOOL),
    ])
    _bind(kernel32, [
        ("OpenProcess", [DWORD, BOOL, DWORD], HANDLE),
        ("CloseHandle", [HANDLE], BOOL),
        ("QueryFullProcessImageNameW", [HANDLE, DWORD, wintypes.LPWSTR, _P(DWORD)], BOOL),
        ("GetProcessTimes", [HANDLE, _P(FILETIME), _P(FILETIME), _P(FILETIME), _P(FILETIME)], BOOL),
        ("GetCurrentThreadId", [], DWORD),
        ("GetCurrentProcessId", [], DWORD),
        ("GlobalAlloc", [UINT, ctypes.c_size_t], _VP),
        ("GlobalLock", [_VP], _VP),
        ("GlobalUnlock", [_VP], BOOL),
        ("GlobalFree", [_VP], _VP),
    ])
    _bind(advapi32, [
        ("OpenProcessToken", [HANDLE, DWORD, _P(HANDLE)], BOOL),
        ("GetTokenInformation", [HANDLE, _INT, _VP, DWORD, _P(DWORD)], BOOL),
        ("GetSidSubAuthorityCount", [_VP], _P(ctypes.c_ubyte)),
        ("GetSidSubAuthority", [_VP, DWORD], _P(DWORD)),
    ])
