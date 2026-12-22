"""Shared 64-bit-safe Win32 helpers: DPI, windows, process gen, cursor compose, UIPI, safety guards."""

from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import threading
from typing import Any

from scripts.win32_types import (  # noqa: F401 - re-exported public ABI
    BI_RGB, BITMAP, BITMAPINFO, BITMAPINFOHEADER, BLOCKED_SHORTCUT_BASES, BM_CLICK, BOOL,
    CF_UNICODETEXT, CURSORINFO, CURSOR_SHOWING, DIB_RGB_COLORS, DI_MASK, DI_NORMAL,
    DWMWA_EXTENDED_FRAME_BOUNDS, DWORD, EXTENDED_VKS, FILETIME, FILETIME_EPOCH_DIFF_100NS,
    GA_ROOT, GMEM_MOVEABLE, GUITHREADINFO, GW_OWNER, HANDLE, HARDWAREINPUT, HWND, ICONINFO,
    INPUT, INPUT_HARDWARE, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE, KEYEVENTF_UNICODE, LONG, LPARAM, LRESULT,
    MAPVK_VK_TO_VSC, MONITORENUMPROC, MONITORINFOEXW, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL, MOUSEINPUT, POINT, PROCESS_QUERY_LIMITED_INFORMATION, PROTECTED_PROCESSES,
    RECT, SECURITY_MANDATORY_HIGH_RID, SECURITY_MANDATORY_LOW_RID,
    SECURITY_MANDATORY_MEDIUM_PLUS_RID, SECURITY_MANDATORY_MEDIUM_RID,
    SECURITY_MANDATORY_SYSTEM_RID, SECURITY_MANDATORY_UNTRUSTED_RID, SID_AND_ATTRIBUTES,
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SW_RESTORE,
    SW_SHOW, TOKEN_INTEGRITY_LEVEL, TOKEN_MANDATORY_LABEL, TOKEN_QUERY, UINT, ULONG_PTR, VK_MAP,
    WM_CLOSE, WM_COMMAND, WM_GETTEXT, WM_GETTEXTLENGTH, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_SETTEXT,
    WNDENUMPROC, WORD, WPARAM, _INPUT_UNION, _IS_WINDOWS, advapi32, dwmapi, gdi32, kernel32,
    shcore, shell32, user32,
)

_DPI_INITIALIZED = False
_SELF_PID: int = int(kernel32.GetCurrentProcessId()) if kernel32 is not None else os.getpid()
_SELF_INTEGRITY_LOCK = threading.Lock()
_SELF_INTEGRITY_CACHE: tuple[int | None, str] | None = None

_SHORTCUT_ALIASES = {
    "control": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl", "lshift": "shift", "rshift": "shift",
    "lalt": "alt", "ralt": "alt", "menu": "alt", "meta": "win", "cmd": "win", "super": "win",
    "lwin": "win", "rwin": "win", "return": "enter", "escape": "esc", "del": "delete",
}


def enable_dpi_awareness() -> str:
    """Lock Per-Monitor DPI Awareness v2 so coordinates match physical screen pixels."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return "already_initialized"
    try:
        if hasattr(user32, "SetProcessDpiAwarenessContext") and user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _DPI_INITIALIZED = True
            return "per_monitor_v2"
    except Exception:
        pass
    if shcore is not None:
        try:
            if shcore.SetProcessDpiAwareness(2) in (0, -2147024891):  # S_OK or E_ACCESSDENIED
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
        path = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "AntigravityControl"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    return (int(pt.x), int(pt.y)) if user32.GetCursorPos(ctypes.byref(pt)) else (0, 0)


def set_cursor_pos(x: int, y: int) -> bool:
    return bool(user32.SetCursorPos(int(x), int(y)))


def get_foreground_window() -> int:
    return int(user32.GetForegroundWindow() or 0) if user32 is not None else 0


def window_from_point(x: int, y: int) -> int:
    if user32 is None:
        return 0
    hwnd = user32.WindowFromPoint(POINT(int(x), int(y)))
    return int((user32.GetAncestor(hwnd, GA_ROOT) or hwnd) if hwnd else 0)


def _get_window_title(hwnd: int) -> str:
    if user32 is None or not hwnd:
        return ""
    title_len = user32.GetWindowTextLengthW(hwnd)
    if title_len <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(title_len + 2)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def _get_window_class(hwnd: int) -> str:
    if user32 is None or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _get_window_pid(hwnd: int) -> int:
    if user32 is None or not hwnd:
        return 0
    try:
        pid_buf = DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
        return int(pid_buf.value)
    except Exception:
        return 0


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
        ft_c, ft_e, ft_k, ft_u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not kernel32.GetProcessTimes(handle, ctypes.byref(ft_c), ctypes.byref(ft_e), ctypes.byref(ft_k), ctypes.byref(ft_u)):
            return 0
        ft_100ns = (int(ft_c.dwHighDateTime) << 32) | int(ft_c.dwLowDateTime)
        return (ft_100ns - FILETIME_EPOCH_DIFF_100NS) // 10 if ft_100ns > FILETIME_EPOCH_DIFF_100NS else 0
    except Exception:
        return 0
    finally:
        kernel32.CloseHandle(handle)


def _format_runtime_id(runtime_id: str | tuple[int, ...] | list[int] | None) -> str:
    if runtime_id is None:
        return ""
    return ".".join(str(x) for x in runtime_id) if isinstance(runtime_id, (tuple, list)) else str(runtime_id)


def _hash_process_generation(
    hwnd: int, pid: int, creation_time: int, runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> str:
    raw = f"{int(hwnd or 0)}|{int(pid or 0)}|{int(creation_time or 0)}|{_format_runtime_id(runtime_id)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def get_process_generation(
    hwnd: int, pid: int | None = None, runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> str:
    """Return deterministic 24-char SHA-256 digest of hwnd|pid|creation_time|runtime_id."""
    hwnd_val = int(hwnd or 0)
    pid_val = _get_window_pid(hwnd_val) if pid is None else int(pid or 0)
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
            hr = dwmapi.DwmGetWindowAttribute(hwnd_val, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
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
        return {"ok": False, "point": [px, py], "hwnd": 0, "root_hwnd": 0, "reason": "non_windows"}
    hwnd = int(user32.WindowFromPoint(POINT(px, py)) or 0)
    if not hwnd:
        return {
            "ok": False, "point": [px, py], "hwnd": 0, "root_hwnd": 0, "class_name": "",
            "root_title": "", "pid": 0, "process_name": "", "creation_time": 0, "process_generation": "",
        }
    root = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    pid_val = _get_window_pid(root)
    creation_time = get_process_creation_time(pid_val)
    return {
        "ok": True, "point": [px, py], "hwnd": hwnd, "root_hwnd": root,
        "class_name": _get_window_class(hwnd), "root_title": _get_window_title(root),
        "pid": pid_val, "process_name": get_process_name(pid_val), "creation_time": creation_time,
        "process_generation": _hash_process_generation(root, pid_val, creation_time),
    }


def _cursor_bitmap_size(icon_info: ICONINFO) -> tuple[int, int]:
    if gdi32 is None or not hasattr(gdi32, "GetObjectW"):
        return 64, 64
    try:
        bm = BITMAP()
        hbm = icon_info.hbmColor or icon_info.hbmMask
        if hbm and gdi32.GetObjectW(hbm, ctypes.sizeof(bm), ctypes.byref(bm)):
            w = max(16, min(256, abs(int(bm.bmWidth))))
            raw_h = abs(int(bm.bmHeight))
            # Monochrome cursor masks stack AND and XOR planes vertically.
            if not icon_info.hbmColor and raw_h >= 2:
                raw_h //= 2
            return w, max(16, min(256, raw_h))
    except Exception:
        pass
    return 64, 64


def _repair_non_alpha_cursor(mem_dc: Any, hcursor: Any, bits_ptr: Any, cur_w: int, cur_h: int, raw_black: bytes) -> bytes:
    """Reconstruct alpha for legacy monochrome/XOR cursors (e.g. I-beam) drawn over black & white."""
    buf_len = cur_w * cur_h * 4
    ctypes.memset(bits_ptr, 0xFF, buf_len)
    user32.DrawIconEx(mem_dc, 0, 0, hcursor, cur_w, cur_h, 0, None, DI_NORMAL)
    if hasattr(gdi32, "GdiFlush"):
        gdi32.GdiFlush()
    raw_white = ctypes.string_at(bits_ptr, buf_len)
    repaired = bytearray(buf_len)
    for i in range(0, buf_len, 4):
        bb, bg, br = raw_black[i], raw_black[i + 1], raw_black[i + 2]
        wb, wg, wr = raw_white[i], raw_white[i + 1], raw_white[i + 2]
        if (bb, bg, br) == (0, 0, 0) and (wb, wg, wr) == (255, 255, 255):
            continue  # transparent
        if (bb, bg, br) == (255, 255, 255) and (wb, wg, wr) == (0, 0, 0):
            repaired[i + 3] = 255  # XOR inverted pixel rendered dark
        else:
            repaired[i], repaired[i + 1], repaired[i + 2], repaired[i + 3] = bb, bg, br, 255
    return bytes(repaired)


def compose_cursor_on_image(pil_img: Any, origin_x: int = 0, origin_y: int = 0) -> tuple[Any, dict[str, Any]]:
    """Composite the live Windows cursor onto pil_img via GetCursorInfo/GetIconInfo/DrawIconEx."""
    if pil_img is None:
        return pil_img, {"composed": False, "reason": "no_image"}
    if not _IS_WINDOWS or user32 is None or gdi32 is None:
        return pil_img, {"composed": False, "reason": "unavailable_non_windows"}
    if not all(hasattr(user32, n) for n in ("GetCursorInfo", "GetIconInfo", "DrawIconEx", "GetDC", "ReleaseDC")) or not all(
        hasattr(gdi32, n) for n in ("CreateCompatibleDC", "DeleteDC", "CreateDIBSection", "SelectObject", "DeleteObject")
    ):
        return pil_img, {"composed": False, "reason": "gdi_unavailable"}
    try:
        from PIL import Image
    except ImportError:
        return pil_img, {"composed": False, "reason": "pillow_unavailable"}

    screen_dc = mem_dc = hbm = old_obj = None
    icon_info = ICONINFO()
    have_icon_info = False
    try:
        ci = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
        if not user32.GetCursorInfo(ctypes.byref(ci)):
            return pil_img, {"composed": False, "reason": "get_cursor_info_failed"}
        cx, cy = int(ci.ptScreenPos.x), int(ci.ptScreenPos.y)
        ix, iy = cx - int(origin_x), cy - int(origin_y)
        base_meta = {"screen_xy": [cx, cy], "image_xy": [ix, iy]}
        if not (int(ci.flags) & CURSOR_SHOWING) or not ci.hCursor:
            return pil_img, {"composed": False, "reason": "cursor_hidden", **base_meta}
        if not user32.GetIconInfo(ci.hCursor, ctypes.byref(icon_info)):
            return pil_img, {"composed": False, "reason": "get_icon_info_failed", **base_meta}
        have_icon_info = True
        hx, hy = int(icon_info.xHotspot), int(icon_info.yHotspot)
        cur_w, cur_h = _cursor_bitmap_size(icon_info)
        dx, dy = ix - hx, iy - hy
        base_meta["hotspot"] = [hx, hy]
        if dx >= pil_img.width or dy >= pil_img.height or dx + cur_w <= 0 or dy + cur_h <= 0:
            return pil_img, {"composed": False, "reason": "cursor_out_of_bounds", **base_meta}

        screen_dc = user32.GetDC(None)
        if not screen_dc:
            return pil_img, {"composed": False, "reason": "get_dc_failed"}
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return pil_img, {"composed": False, "reason": "create_dc_failed"}

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize, bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = ctypes.sizeof(BITMAPINFOHEADER), cur_w, -cur_h
        bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount, bmi.bmiHeader.biCompression = 1, 32, BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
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
        if overlay.getchannel("A").getextrema() == (0, 0):
            repaired = _repair_non_alpha_cursor(mem_dc, ci.hCursor, bits_ptr, cur_w, cur_h, raw_black)
            overlay = Image.frombytes("RGBA", (cur_w, cur_h), repaired, "raw", "BGRA")

        sx0, sy0, sx1, sy1 = max(0, -dx), max(0, -dy), min(cur_w, pil_img.width - dx), min(cur_h, pil_img.height - dy)
        if sx1 <= sx0 or sy1 <= sy0:
            return pil_img, {"composed": False, "reason": "cursor_out_of_bounds", **base_meta}
        base = pil_img.convert("RGBA") if pil_img.mode != "RGBA" else pil_img.copy()
        base.alpha_composite(overlay.crop((sx0, sy0, sx1, sy1)), dest=(max(0, dx), max(0, dy)))
        out = base.convert(pil_img.mode) if pil_img.mode != "RGBA" else base
        return out, {"composed": True, **base_meta, "size": [cur_w, cur_h]}
    except Exception as exc:
        return pil_img, {"composed": False, "reason": f"error: {exc}"}
    finally:
        for fn, args in (
            (gdi32.SelectObject, (mem_dc, old_obj) if mem_dc and old_obj else None),
            (gdi32.DeleteObject, (hbm,) if hbm else None),
            (gdi32.DeleteDC, (mem_dc,) if mem_dc else None),
            (user32.ReleaseDC, (None, screen_dc) if screen_dc else None),
            (gdi32.DeleteObject, (icon_info.hbmMask,) if have_icon_info and icon_info.hbmMask else None),
            (gdi32.DeleteObject, (icon_info.hbmColor,) if have_icon_info and icon_info.hbmColor else None),
        ):
            if args is not None:
                try:
                    fn(*args)
                except Exception:
                    pass


def _window_dict(hwnd: int, title: str, cls_name: str, pid_val: int, proc_name: str, is_visible: bool) -> dict[str, Any]:
    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    creation_time = get_process_creation_time(pid_val)
    return {
        "hwnd": int(hwnd), "title": title, "class_name": cls_name, "pid": pid_val,
        "process_name": proc_name, "creation_time": creation_time,
        "process_generation": _hash_process_generation(int(hwnd), pid_val, creation_time),
        "rect": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
        "is_iconic": bool(user32.IsIconic(hwnd)), "is_visible": is_visible,
    }


def get_window_info(hwnd: int) -> dict[str, Any]:
    if not hwnd or user32 is None:
        return {
            "hwnd": 0, "title": "", "class_name": "", "pid": 0, "process_name": "", "creation_time": 0,
            "process_generation": "", "rect": (0, 0, 0, 0), "is_iconic": False, "is_visible": False,
        }
    pid_val = _get_window_pid(hwnd)
    return _window_dict(
        hwnd, _get_window_title(hwnd), _get_window_class(hwnd),
        pid_val, get_process_name(pid_val), bool(user32.IsWindowVisible(hwnd)),
    )


def find_windows(
    title_query: str | None = None, process_query: str | None = None,
    class_query: str | None = None, visible_only: bool = True,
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
        title = _get_window_title(hwnd) if title_l is not None else None
        if title_l is not None and title_l not in title.lower():  # type: ignore[union-attr]
            return True
        cls_name = _get_window_class(hwnd) if cls_l is not None else None
        if cls_l is not None and cls_l not in cls_name.lower():  # type: ignore[union-attr]
            return True
        pid_val = _get_window_pid(hwnd)
        proc_name = get_process_name(pid_val)
        if proc_l is not None and proc_l not in proc_name.lower():
            return True
        results.append(_window_dict(
            hwnd, _get_window_title(hwnd) if title is None else title,
            _get_window_class(hwnd) if cls_name is None else cls_name,
            pid_val, proc_name, is_visible,
        ))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def get_gui_thread_info(hwnd: int = 0) -> dict[str, Any]:
    tid = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(DWORD(0)))) if hwnd else 0
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        return {"ok": False, "hwnd_active": 0, "hwnd_focus": 0, "hwnd_caret": 0, "caret_rect": (0, 0, 0, 0)}
    return {
        "ok": True,
        "hwnd_active": int(info.hwndActive or 0), "hwnd_focus": int(info.hwndFocus or 0),
        "hwnd_caret": int(info.hwndCaret or 0),
        "caret_rect": (int(info.rcCaret.left), int(info.rcCaret.top), int(info.rcCaret.right), int(info.rcCaret.bottom)),
    }


def integrity_label(rid: int | None) -> str:
    if rid is None:
        return "unknown"
    for limit, name in (
        (SECURITY_MANDATORY_LOW_RID, "untrusted"), (SECURITY_MANDATORY_MEDIUM_RID, "low"),
        (SECURITY_MANDATORY_HIGH_RID, "medium"), (SECURITY_MANDATORY_SYSTEM_RID, "high"),
    ):
        if rid < limit:
            return name
    return "system"


def _query_process_integrity_level(target_pid: int) -> tuple[int | None, str]:
    if kernel32 is None or advapi32 is None:
        return None, "unknown"
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
    if not h_proc:
        return (SECURITY_MANDATORY_HIGH_RID, "high_or_protected") if ctypes.get_last_error() == 5 else (None, "unknown")
    h_tok = HANDLE()
    try:
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            return (SECURITY_MANDATORY_HIGH_RID, "high_or_protected") if ctypes.get_last_error() == 5 else (None, "unknown")
        needed = DWORD(0)
        advapi32.GetTokenInformation(h_tok, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            return None, "unknown"
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(h_tok, TOKEN_INTEGRITY_LEVEL, buf, needed.value, ctypes.byref(needed)):
            return None, "unknown"
        tml = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
        count_ptr = advapi32.GetSidSubAuthorityCount(tml.Label.Sid)
        if not count_ptr or count_ptr.contents.value == 0:
            return None, "unknown"
        rid = int(advapi32.GetSidSubAuthority(tml.Label.Sid, count_ptr.contents.value - 1).contents.value)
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
        if refresh or _SELF_INTEGRITY_CACHE is None:
            _SELF_INTEGRITY_CACHE = _query_process_integrity_level(_SELF_PID)
        return _SELF_INTEGRITY_CACHE


def get_process_integrity_level(pid: int | None = None) -> tuple[int | None, str]:
    if pid is None or int(pid) == _SELF_PID:
        return get_current_integrity_level()
    return _query_process_integrity_level(int(pid))


def check_uipi_access(target_hwnd: int) -> dict[str, Any]:
    """Check in <1ms whether the current daemon can send UI input to target_hwnd."""
    cur_rid, cur_label = get_current_integrity_level()
    if not target_hwnd or user32 is None:
        return {"allowed": True, "current_rid": cur_rid, "current_label": cur_label, "target_rid": None, "target_label": "unknown"}
    target_pid = _get_window_pid(target_hwnd)
    tgt_rid, tgt_label = get_process_integrity_level(target_pid)
    allowed = not (cur_rid is not None and tgt_rid is not None and tgt_rid > cur_rid)
    return {
        "allowed": allowed, "current_rid": cur_rid, "current_label": cur_label,
        "target_rid": tgt_rid, "target_label": tgt_label, "target_pid": target_pid,
    }


def normalize_shortcut(combo: str) -> list[str]:
    return [_SHORTCUT_ALIASES.get(p, p) for raw in combo.lower().replace("-", "+").split("+") if (p := raw.strip())]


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
        if _IS_WINDOWS:
            return bool(ctypes.windll.shell32.IsUserAnAdmin() != 0)
    except Exception:
        pass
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
            "ok": False, "code": "PROTECTED_PROCESS", "process_name": proc_name,
            "error": f"Refusing to close protected OS/shell process '{proc_name}'.",
        }
    uipi = check_uipi_access(hwnd)
    if not uipi["allowed"]:
        return {
            "ok": False, "code": "ELEVATION_REQUIRED",
            "error": f"Window '{info.get('title', '')}' requires '{uipi['target_label']}' integrity.",
            "uipi": uipi,
        }
    return {
        "ok": bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)),
        "tier": "tier2_uia", "hwnd": int(hwnd), "title": info.get("title", ""), "process_name": proc_name,
    }


def is_protected_process(process_name: str) -> bool:
    return process_name.strip().lower() in PROTECTED_PROCESSES


def is_panic_pressed() -> bool:
    """Detect physical emergency stop hotkey Ctrl+Alt+Esc."""
    return all((user32.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in (0x11, 0x12, 0x1B))


def get_desktop_environment() -> dict[str, Any]:
    """Return WindowStation and ThreadDesktop names without crossing desktop boundaries."""
    winsta_name = desktop_name = ""
    try:
        needed = DWORD(0)
        for handle, is_winsta in (
            (user32.GetProcessWindowStation(), True),
            (user32.GetThreadDesktop(kernel32.GetCurrentThreadId()), False),
        ):
            if handle:
                buf = ctypes.create_unicode_buffer(128)
                if user32.GetUserObjectInformationW(handle, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                    if is_winsta:
                        winsta_name = buf.value
                    else:
                        desktop_name = buf.value
    except Exception:
        pass
    return {
        "window_station": winsta_name, "thread_desktop": desktop_name,
        "is_interactive_default": desktop_name.lower() == "default",
    }


def send_inputs(inputs: list[INPUT]) -> int:
    if not inputs:
        return 0
    return int(user32.SendInput(len(inputs), (INPUT * len(inputs))(*inputs), ctypes.sizeof(INPUT)))
