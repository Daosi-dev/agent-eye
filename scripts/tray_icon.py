"""Lightweight native Windows System Tray companion for Agent-Eye (pure Win32 ctypes, ~0% idle CPU)."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time
from typing import Any
import webbrowser

from scripts import cli as _cli

APP_NAME = "Agent-Eye"
APP_VERSION = "2.2"
GITHUB_REPO_URL = "https://github.com/Daosi-dev/agent-eye"
TRAY_WINDOW_CLASS = "AgentEyeTrayHostWindow"
TRAY_ICON_UID = 0xAE01

# 64-bit-safe Win32 scalar aliases
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t
UINT_PTR = ctypes.c_size_t
HMENU = wintypes.HANDLE
HICON = wintypes.HANDLE
HBRUSH = wintypes.HANDLE
HINSTANCE = wintypes.HANDLE
HWND = wintypes.HWND

# Win32 window / message constants
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY_CALLBACK = WM_APP + 101
WM_TRAY_UI_SYNC = WM_APP + 102

# Shell_NotifyIcon constants
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_NONE = 0x00000000
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002
NIIF_ERROR = 0x00000003
NIIF_NOSOUND = 0x00000010

# Menu constants
MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_DISABLED = 0x00000002
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100

# Icon loading constants
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512
SM_CXSMICON = 49
SM_CYSMICON = 50
SW_SHOWNORMAL = 1

# Process lifecycle constants
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
STILL_ACTIVE = 259
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

# Popup menu command IDs
ID_STATUS_HEADER = 1001
ID_TOGGLE_HUD = 1002
ID_RUN_DOCTOR = 1003
ID_RESTART_DAEMON = 1004
ID_STOP_DAEMON = 1005
ID_OPEN_GITHUB = 1006
ID_EXIT_TRAY = 1007

# Lazy hover refresh interval (seconds) — zero polling loops!
HOVER_REFRESH_MIN_INTERVAL_S = 3.0


# ---------------------------------------------------------------------------
# Win32 Structures (64-bit safe)
# ---------------------------------------------------------------------------
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _NOTIFYICONDATAW_TIMEOUT_VERSION(ctypes.Union):
    _fields_ = [
        ("uTimeout", wintypes.UINT),
        ("uVersion", wintypes.UINT),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _anonymous_ = ("_tv",)
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("_tv", _NOTIFYICONDATAW_TIMEOUT_VERSION),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", HICON),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


def _bind_win32() -> tuple[Any, Any, Any]:
    """Load and bind 64-bit-safe signatures on user32, shell32, and kernel32."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = HINSTANCE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        HWND,
        HMENU,
        HINSTANCE,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = HWND
    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.IsWindow.argtypes = [HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = HMENU
    user32.AppendMenuW.argtypes = [HMENU, wintypes.UINT, UINT_PTR, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        HWND,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.UINT
    user32.DestroyMenu.argtypes = [HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.LoadImageW.argtypes = [
        HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = HICON
    user32.DestroyIcon.argtypes = [HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    shell32.ShellExecuteW.argtypes = [
        HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = HINSTANCE

    return user32, shell32, kernel32


# ---------------------------------------------------------------------------
# Integrity, Paths & Single-Instance State Management
# ---------------------------------------------------------------------------
def get_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def get_icon_path() -> Path:
    return get_repo_root() / "media" / "agent-eye-icon.ico"


def get_integrity_tag() -> str:
    return _cli._integrity_tag()


def get_state_dir() -> Path:
    return _cli._state_dir()


def get_tray_state_path(integrity: str | None = None) -> Path:
    tag = (integrity or get_integrity_tag()).lower()
    return get_state_dir() / f"tray_{tag}.json"


def read_tray_state(integrity: str | None = None) -> dict[str, Any] | None:
    p = get_tray_state_path(integrity)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_tray_state(
    pid: int,
    *,
    hwnd: int = 0,
    integrity: str | None = None,
    started_at: float | None = None,
) -> Path:
    tag = (integrity or get_integrity_tag()).lower()
    p = get_tray_state_path(tag)
    payload = {
        "pid": int(pid),
        "hwnd": int(hwnd),
        "started_at": float(started_at if started_at is not None else time.time()),
        "integrity": tag,
    }
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


def clear_tray_state(integrity: str | None = None, expected_pid: int | None = None) -> bool:
    p = get_tray_state_path(integrity)
    if not p.exists():
        return False
    if expected_pid is not None:
        cur = read_tray_state(integrity)
        if cur is not None and int(cur.get("pid", 0)) != int(expected_pid):
            return False
    try:
        p.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def is_process_alive(pid: int) -> bool:
    """Return True if a Windows process with `pid` exists and has not exited."""
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        _, _, kernel32 = _bind_win32()
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            # Access denied means the process exists at a higher privilege boundary
            return err == 5
        try:
            code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _send_wm_close_to_tray(hwnd: int, expected_pid: int) -> bool:
    """Post WM_CLOSE to the tray window only if it still belongs to expected_pid."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        user32, _, _ = _bind_win32()
        if not user32.IsWindow(hwnd):
            return False
        owner_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if expected_pid and int(owner_pid.value) != int(expected_pid):
            return False
        return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
    except Exception:
        return False


def _terminate_pid(pid: int) -> bool:
    """Fallback termination when WM_CLOSE does not exit within timeout."""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            _, _, kernel32 = _bind_win32()
            handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if handle:
                try:
                    return bool(kernel32.TerminateProcess(handle, 0))
                finally:
                    kernel32.CloseHandle(handle)
        except Exception:
            pass
    try:
        os.kill(int(pid), signal.SIGTERM)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Lazy Warm Daemon IPC Helpers & UI Formatters
# ---------------------------------------------------------------------------
def query_daemon_status(integrity: str | None = None, timeout: float = 0.45) -> dict[str, Any]:
    """Lazily ping the Warm Daemon using the authenticated IPC protocol."""
    tag = (integrity or get_integrity_tag()).lower()
    info = _cli._read_daemon_info(tag)
    port = int(info["port"]) if info and info.get("port") else None
    try:
        t0 = time.perf_counter()
        resp = _cli._send_rpc("ping", {}, timeout=timeout)
        ipc_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.get("ok"):
            return {
                "online": True,
                "integrity": str(resp.get("integrity") or tag).lower(),
                "port": port,
                "pid": resp.get("pid"),
                "uptime_s": resp.get("uptime_s"),
                "ipc_ms": ipc_ms,
            }
    except Exception:
        pass
    return {
        "online": False,
        "integrity": tag,
        "port": None,
        "pid": None,
        "uptime_s": None,
        "ipc_ms": None,
    }


def query_hud_running(timeout: float = 0.45) -> bool:
    """Lazily determine whether the Win32 Debug HUD is active."""
    try:
        resp = _cli._send_rpc("hud", {"action": "status"}, timeout=timeout)
        if resp.get("ok"):
            return bool(resp.get("running", False))
    except Exception:
        pass
    hud_path = get_state_dir() / "hud.json"
    return hud_path.exists()


def send_daemon_rpc(cmd: str, args: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    """Send an authenticated command to the Warm Daemon (starting it if needed)."""
    if not _cli._ensure_daemon_running():
        return {"ok": False, "code": "DAEMON_UNAVAILABLE", "error": "Could not start or reach bridge_daemon."}
    try:
        return _cli._send_rpc(cmd, args or {}, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "code": "RPC_ERROR", "error": str(exc)}


def manage_daemon(action: str) -> dict[str, Any]:
    """Start, stop, restart, or check the Warm Daemon via cli helpers."""
    return _cli._handle_daemon_cmd(action)


def _integrity_title(integrity: str | None) -> str:
    raw = str(integrity or "medium").strip().lower()
    if raw == "high":
        return "High"
    if raw == "medium":
        return "Medium"
    return raw.capitalize() if raw else "Medium"


def format_tooltip(status: dict[str, Any]) -> str:
    """Format the Windows tray hover tooltip (strictly <= 127 chars)."""
    integ = _integrity_title(status.get("integrity"))
    if status.get("online"):
        port = status.get("port")
        if port:
            tip = f"{APP_NAME} (Warm Daemon: Online · {integ} · Port {port})"
        else:
            tip = f"{APP_NAME} (Warm Daemon: Online · {integ})"
    else:
        tip = f"{APP_NAME} (Warm Daemon: Offline · {integ})"
    return tip[:127]


def format_status_header(status: dict[str, Any]) -> str:
    """Format the disabled status header shown at the top of the right-click menu."""
    integ = _integrity_title(status.get("integrity"))
    state = "Online" if status.get("online") else "Offline"
    return f"{APP_NAME} v{APP_VERSION} · Daemon: {state} ({integ})"


def format_doctor_notification(doctor_res: dict[str, Any]) -> tuple[str, str, int]:
    """Summarize a `doctor` RPC response into (title, body, dwInfoFlags) for NIF_INFO."""
    title = f"{APP_NAME} Health Check"
    if not doctor_res.get("ok"):
        err = str(doctor_res.get("error") or doctor_res.get("code") or "Daemon unreachable")
        return title[:63], f"Health check failed: {err}"[:255], NIIF_WARNING

    warnings: list[str] = []
    ok_parts: list[str] = []

    cdp_active = bool(doctor_res.get("cdp_active"))
    cdp_port = doctor_res.get("cdp_port")
    if cdp_active and cdp_port:
        ok_parts.append(f"CDP :{cdp_port}")
    else:
        browsers = doctor_res.get("browsers_installed") or {}
        if isinstance(browsers, dict) and browsers:
            ok_parts.append(f"CDP standby ({len(browsers)} browsers)")
        else:
            ok_parts.append("CDP standby")

    if doctor_res.get("uia_available"):
        ok_parts.append("UIA OK")
    else:
        warnings.append("UIA unavailable")

    ocr = doctor_res.get("winrt_ocr") or {}
    if isinstance(ocr, dict) and ocr.get("ok"):
        lang = ocr.get("language") or "ready"
        ok_parts.append(f"OCR OK ({lang})")
    else:
        warnings.append("WinRT OCR warn")

    monitors = doctor_res.get("monitors") or []
    mon_count = len(monitors) if isinstance(monitors, list) else 0
    if mon_count > 0:
        ok_parts.append(f"{mon_count} display(s)")
    else:
        warnings.append("No displays")

    dpi = str(doctor_res.get("dpi_awareness") or "unknown")
    elapsed = doctor_res.get("elapsed_ms")
    timing = f" · {elapsed}ms" if elapsed is not None else ""

    if warnings:
        body = f"Warnings: {', '.join(warnings)} | OK: {', '.join(ok_parts)} ({dpi}{timing})"
        flags = NIIF_WARNING
    else:
        body = f"All tiers ready — {', '.join(ok_parts)} ({dpi}{timing})"
        flags = NIIF_INFO
    return title[:63], body[:255], flags


def build_menu_spec(status: dict[str, Any], hud_running: bool = False) -> list[dict[str, Any]]:
    """Build declarative right-click menu entries (consumed by Win32 and unit tests)."""
    return [
        {
            "id": ID_STATUS_HEADER,
            "label": format_status_header(status),
            "enabled": False,
            "separator": False,
            "checked": False,
        },
        {"id": 0, "label": "", "enabled": False, "separator": True, "checked": False},
        {
            "id": ID_TOGGLE_HUD,
            "label": "Toggle Debug HUD (Ctrl+Alt+H)",
            "enabled": True,
            "separator": False,
            "checked": bool(hud_running),
        },
        {
            "id": ID_RUN_DOCTOR,
            "label": "Run Health Check (Doctor)",
            "enabled": True,
            "separator": False,
            "checked": False,
        },
        {"id": 0, "label": "", "enabled": False, "separator": True, "checked": False},
        {
            "id": ID_RESTART_DAEMON,
            "label": "Restart Warm Daemon",
            "enabled": True,
            "separator": False,
            "checked": False,
        },
        {
            "id": ID_STOP_DAEMON,
            "label": "Stop Warm Daemon",
            "enabled": True,
            "separator": False,
            "checked": False,
        },
        {"id": 0, "label": "", "enabled": False, "separator": True, "checked": False},
        {
            "id": ID_OPEN_GITHUB,
            "label": "Open GitHub Repository",
            "enabled": True,
            "separator": False,
            "checked": False,
        },
        {
            "id": ID_EXIT_TRAY,
            "label": "Exit Tray",
            "enabled": True,
            "separator": False,
            "checked": False,
        },
    ]


# ---------------------------------------------------------------------------
# Native Win32 System Tray Host Application
# ---------------------------------------------------------------------------
class AgentEyeTrayApp:
    """Zero-idle-CPU Win32 Shell_NotifyIconW System Tray companion."""

    def __init__(self) -> None:
        self.user32, self.shell32, self.kernel32 = _bind_win32()
        self.integrity = get_integrity_tag()
        self.hwnd: int = 0
        self.hinst: int = 0
        self.hicon: int = 0
        self._owns_icon: bool = False
        self._icon_added: bool = False
        self._last_hover_refresh: float = 0.0
        self._status: dict[str, Any] = {
            "online": False,
            "integrity": self.integrity,
            "port": None,
            "pid": None,
            "uptime_s": None,
            "ipc_ms": None,
        }
        self._hud_running: bool = False
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._wm_taskbar_created: int = int(self.user32.RegisterWindowMessageW("TaskbarCreated"))
        self._wndproc_ref = WNDPROC(self._wndproc)

    def _load_icon(self) -> tuple[int, bool]:
        icon_path = get_icon_path()
        if icon_path.exists():
            cx = int(self.user32.GetSystemMetrics(SM_CXSMICON)) or 16
            cy = int(self.user32.GetSystemMetrics(SM_CYSMICON)) or 16
            handle = self.user32.LoadImageW(
                None,
                str(icon_path),
                IMAGE_ICON,
                cx,
                cy,
                LR_LOADFROMFILE,
            )
            if handle:
                return int(handle), True
        # Graceful Win32 default icon fallback
        fallback = self.user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        return int(fallback or 0), False

    def _make_nid(self, flags: int) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = TRAY_ICON_UID
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = self.hicon
        nid.szTip = format_tooltip(self._status)
        return nid

    def _add_tray_icon(self) -> bool:
        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        ok = bool(self.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        return ok

    def _update_tooltip(self) -> bool:
        if not self._icon_added:
            return False
        nid = self._make_nid(NIF_TIP)
        return bool(self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))

    def _show_balloon(self, title: str, message: str, info_flags: int = NIIF_INFO) -> bool:
        if not self._icon_added:
            return False
        nid = self._make_nid(NIF_INFO | NIF_TIP)
        nid.szInfoTitle = str(title)[:63]
        nid.szInfo = str(message)[:255]
        nid.dwInfoFlags = int(info_flags)
        nid.uTimeout = 4500
        return bool(self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))

    def _remove_tray_icon(self) -> None:
        if self._icon_added and self.hwnd:
            nid = self._make_nid(0)
            self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._icon_added = False

    def _enqueue_ui(self, kind: str, payload: Any = None) -> None:
        self._ui_queue.put((kind, payload))
        if self.hwnd:
            self.user32.PostMessageW(self.hwnd, WM_TRAY_UI_SYNC, 0, 0)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "tooltip":
                self._update_tooltip()
            elif kind == "balloon":
                title, body, flags = payload
                self._show_balloon(title, body, flags)

    def _refresh_status(self, *, check_hud: bool = False) -> None:
        self._status = query_daemon_status(self.integrity, timeout=0.4)
        if check_hud:
            self._hud_running = query_hud_running(timeout=0.4)

    def _show_context_menu(self) -> None:
        # Lazy refresh right as the user opens the menu
        self._refresh_status(check_hud=True)
        self._update_tooltip()

        hmenu = self.user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            for item in build_menu_spec(self._status, hud_running=self._hud_running):
                if item["separator"]:
                    self.user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING
                if not item["enabled"]:
                    flags |= MF_GRAYED | MF_DISABLED
                if item.get("checked"):
                    flags |= MF_CHECKED
                self.user32.AppendMenuW(hmenu, flags, int(item["id"]), str(item["label"]))

            pt = POINT()
            self.user32.GetCursorPos(ctypes.byref(pt))
            self.user32.SetForegroundWindow(self.hwnd)
            cmd_id = int(
                self.user32.TrackPopupMenu(
                    hmenu,
                    TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    self.hwnd,
                    None,
                )
            )
            # Required Win32 idiom so menu closes cleanly when clicking outside
            self.user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            self.user32.DestroyMenu(hmenu)

        if cmd_id:
            self._dispatch_menu_command(cmd_id)

    def _dispatch_menu_command(self, cmd_id: int) -> None:
        if cmd_id == ID_EXIT_TRAY:
            self.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            return
        if cmd_id == ID_OPEN_GITHUB:
            res = self.shell32.ShellExecuteW(None, "open", GITHUB_REPO_URL, None, None, SW_SHOWNORMAL)
            if not res or int(res) <= 32:
                webbrowser.open(GITHUB_REPO_URL)
            return
        if cmd_id == ID_TOGGLE_HUD:
            threading.Thread(target=self._worker_toggle_hud, daemon=True).start()
            return
        if cmd_id == ID_RUN_DOCTOR:
            threading.Thread(target=self._worker_run_doctor, daemon=True).start()
            return
        if cmd_id == ID_RESTART_DAEMON:
            threading.Thread(target=self._worker_restart_daemon, daemon=True).start()
            return
        if cmd_id == ID_STOP_DAEMON:
            threading.Thread(target=self._worker_stop_daemon, daemon=True).start()
            return

    def _worker_toggle_hud(self) -> None:
        hud_on = query_hud_running(timeout=0.5)
        action = "off" if hud_on else "on"
        res = send_daemon_rpc("hud", {"action": action}, timeout=5.0)
        self._refresh_status(check_hud=True)
        if res.get("ok"):
            state_str = "OFF" if action == "off" else "ON"
            self._enqueue_ui(
                "balloon",
                (f"{APP_NAME} Debug HUD", f"Debug HUD turned {state_str} (Ctrl+Alt+H to toggle).", NIIF_INFO),
            )
        else:
            err = str(res.get("error") or res.get("code") or "Unknown error")
            self._enqueue_ui("balloon", (f"{APP_NAME} Debug HUD", f"Could not toggle HUD: {err}", NIIF_WARNING))

    def _worker_run_doctor(self) -> None:
        res = send_daemon_rpc("doctor", {}, timeout=15.0)
        self._refresh_status(check_hud=True)
        self._enqueue_ui("balloon", format_doctor_notification(res))

    def _worker_restart_daemon(self) -> None:
        res = manage_daemon("restart")
        self._refresh_status(check_hud=True)
        if res.get("ok"):
            port = self._status.get("port")
            integ = _integrity_title(self._status.get("integrity"))
            port_part = f" · Port {port}" if port else ""
            self._enqueue_ui(
                "balloon",
                (f"{APP_NAME} Warm Daemon", f"Warm Daemon restarted ({integ}{port_part}).", NIIF_INFO),
            )
        else:
            err = str(res.get("error") or res.get("code") or "Restart failed")
            self._enqueue_ui("balloon", (f"{APP_NAME} Warm Daemon", f"Restart failed: {err}", NIIF_ERROR))

    def _worker_stop_daemon(self) -> None:
        was_online = bool(self._status.get("online"))
        res = manage_daemon("stop")
        self._refresh_status(check_hud=True)
        if res.get("ok"):
            msg = "Warm Daemon stopped cleanly." if was_online else "Warm Daemon is already offline."
            self._enqueue_ui("balloon", (f"{APP_NAME} Warm Daemon", msg, NIIF_INFO))
        else:
            err = str(res.get("error") or res.get("code") or "Stop failed")
            self._enqueue_ui("balloon", (f"{APP_NAME} Warm Daemon", f"Stop failed: {err}", NIIF_WARNING))

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == self._wm_taskbar_created and self._wm_taskbar_created != 0:
            # Automatically restore icon if Windows Explorer restarts
            self._add_tray_icon()
            return 0
        if msg == WM_TRAY_UI_SYNC:
            self._drain_ui_queue()
            return 0
        if msg == WM_TRAY_CALLBACK:
            event = int(lparam) & 0xFFFF
            if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_context_menu()
                return 0
            if event == WM_LBUTTONDBLCLK:
                threading.Thread(target=self._worker_run_doctor, daemon=True).start()
                return 0
            if event == WM_MOUSEMOVE:
                now = time.monotonic()
                if now - self._last_hover_refresh >= HOVER_REFRESH_MIN_INTERVAL_S:
                    self._last_hover_refresh = now
                    threading.Thread(target=self._lazy_hover_refresh, daemon=True).start()
                return 0
            return 0
        if msg == WM_COMMAND:
            self._dispatch_menu_command(int(wparam) & 0xFFFF)
            return 0
        if msg == WM_CLOSE:
            self._remove_tray_icon()
            self.user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            self._remove_tray_icon()
            self.user32.PostQuitMessage(0)
            return 0
        return int(self.user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _lazy_hover_refresh(self) -> None:
        self._refresh_status(check_hud=False)
        self._enqueue_ui("tooltip")

    def run(self) -> int:
        # Enforce single-instance per integrity level
        existing = read_tray_state(self.integrity)
        if existing and is_process_alive(int(existing.get("pid", 0))) and int(existing.get("pid", 0)) != os.getpid():
            return 0

        self.hinst = int(self.kernel32.GetModuleHandleW(None) or 0)
        self.hicon, self._owns_icon = self._load_icon()
        cls_name = f"{TRAY_WINDOW_CLASS}_{self.integrity}_{os.getpid()}"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self.hinst
        wc.hIcon = self.hicon
        wc.lpszClassName = cls_name
        atom = self.user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            return 1

        try:
            self.hwnd = int(
                self.user32.CreateWindowExW(
                    0,
                    cls_name,
                    f"{APP_NAME} Tray ({self.integrity})",
                    0,
                    0,
                    0,
                    0,
                    0,
                    None,
                    None,
                    self.hinst,
                    None,
                )
                or 0
            )
            if not self.hwnd:
                return 1

            # Initial lazy status check before adding icon
            self._refresh_status(check_hud=False)
            self._add_tray_icon()
            write_tray_state(os.getpid(), hwnd=self.hwnd, integrity=self.integrity)

            msg = MSG()
            while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self.user32.TranslateMessage(ctypes.byref(msg))
                self.user32.DispatchMessageW(ctypes.byref(msg))
            return 0
        finally:
            self._remove_tray_icon()
            clear_tray_state(self.integrity, expected_pid=os.getpid())
            if self._owns_icon and self.hicon:
                self.user32.DestroyIcon(self.hicon)
                self.hicon = 0
                self._owns_icon = False
            self.user32.UnregisterClassW(cls_name, self.hinst)


# ---------------------------------------------------------------------------
# Exported Lifecycle API (for CLI wiring & programmatic control)
# ---------------------------------------------------------------------------
def _python_for_tray() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return str(exe)


def tray_status(integrity: str | None = None) -> dict[str, Any]:
    """Return live status of the integrity-matched tray companion and Warm Daemon."""
    tag = (integrity or get_integrity_tag()).lower()
    state = read_tray_state(tag)
    running = False
    pid: int | None = None
    started_at: float | None = None

    if state:
        cand_pid = int(state.get("pid") or 0)
        if cand_pid and is_process_alive(cand_pid):
            running = True
            pid = cand_pid
            started_at = state.get("started_at")
        else:
            clear_tray_state(tag, expected_pid=cand_pid or None)

    daemon = query_daemon_status(tag, timeout=0.45)
    return {
        "ok": True,
        "running": running,
        "pid": pid,
        "integrity": tag,
        "daemon_online": bool(daemon.get("online", False)),
        "daemon_port": daemon.get("port"),
        "started_at": started_at,
    }


def tray_start(integrity: str | None = None, wait_timeout: float = 2.5) -> dict[str, Any]:
    """Start detached System Tray companion if not already running."""
    tag = (integrity or get_integrity_tag()).lower()
    existing = read_tray_state(tag)
    if existing:
        existing_pid = int(existing.get("pid") or 0)
        if existing_pid and is_process_alive(existing_pid):
            return {
                "ok": True,
                "action": "start",
                "pid": existing_pid,
                "running": True,
                "already_running": True,
                "integrity": tag,
            }
        clear_tray_state(tag, expected_pid=existing_pid or None)

    repo = str(get_repo_root())
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo}{os.pathsep}{existing_pp}" if existing_pp else repo

    py_exe = _python_for_tray()
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    if Path(py_exe).name.lower() != "pythonw.exe":
        flags |= DETACHED_PROCESS

    proc = subprocess.Popen(
        [py_exe, "-m", "scripts.tray_icon", "run"],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags if sys.platform == "win32" else 0,
    )

    deadline = time.perf_counter() + max(0.1, float(wait_timeout))
    pid = int(proc.pid)
    while time.perf_counter() < deadline:
        st = read_tray_state(tag)
        if st and int(st.get("pid") or 0) and is_process_alive(int(st["pid"])):
            pid = int(st["pid"])
            return {
                "ok": True,
                "action": "start",
                "pid": pid,
                "running": True,
                "already_running": False,
                "integrity": tag,
            }
        if proc.poll() is not None:
            break
        time.sleep(0.05)

    alive = is_process_alive(pid)
    return {
        "ok": alive,
        "action": "start",
        "pid": pid if alive else None,
        "running": alive,
        "already_running": False,
        "integrity": tag,
    }


def tray_stop(integrity: str | None = None, timeout: float = 3.0) -> dict[str, Any]:
    """Stop running System Tray companion cleanly via WM_CLOSE (with PID fallback)."""
    tag = (integrity or get_integrity_tag()).lower()
    state = read_tray_state(tag)
    if not state:
        return {
            "ok": True,
            "action": "stop",
            "stopped": False,
            "running": False,
            "pid": None,
            "integrity": tag,
        }

    pid = int(state.get("pid") or 0)
    hwnd = int(state.get("hwnd") or 0)
    if not pid or not is_process_alive(pid):
        clear_tray_state(tag, expected_pid=pid or None)
        return {
            "ok": True,
            "action": "stop",
            "stopped": False,
            "running": False,
            "pid": None,
            "integrity": tag,
        }

    if hwnd:
        _send_wm_close_to_tray(hwnd, pid)

    deadline = time.perf_counter() + max(0.1, float(timeout))
    while time.perf_counter() < deadline:
        if not is_process_alive(pid):
            clear_tray_state(tag, expected_pid=pid)
            return {
                "ok": True,
                "action": "stop",
                "stopped": True,
                "running": False,
                "pid": pid,
                "integrity": tag,
            }
        time.sleep(0.05)

    # Graceful fallback if window did not close in time
    _terminate_pid(pid)
    time.sleep(0.1)
    still_alive = is_process_alive(pid)
    if not still_alive:
        clear_tray_state(tag, expected_pid=pid)
    return {
        "ok": not still_alive,
        "action": "stop",
        "stopped": not still_alive,
        "running": still_alive,
        "pid": pid,
        "integrity": tag,
    }


def tray_run() -> int:
    """Run the native Win32 System Tray message loop in the foreground."""
    return AgentEyeTrayApp().run()


# ---------------------------------------------------------------------------
# CLI Entrypoint (`python -m scripts.tray_icon start|stop|status|run`)
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-eye-tray",
        description="Lightweight native Windows System Tray companion for Agent-Eye.",
    )
    parser.add_argument("action", nargs="?", default="run", choices=["start", "stop", "status", "run"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "run":
        return tray_run()
    if args.action == "start":
        out = tray_start()
    elif args.action == "stop":
        out = tray_stop()
    else:
        out = tray_status()
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
