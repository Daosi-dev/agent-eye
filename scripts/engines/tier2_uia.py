"""Tier 2: Windows IUIAutomation2/CUIAutomation8 (comtypes), Cached BFS & #32770 Fast-Path."""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import ctypes
import hashlib
import math
import re
import threading
import time
from typing import Any, Callable

try:
    import comtypes
    import comtypes.client
except ImportError:
    comtypes = None  # type: ignore[assignment]

try:
    from scripts import display_mapper
except ImportError:
    display_mapper = None  # type: ignore[assignment]

from scripts.win32_core import (
    BM_CLICK,
    DWORD,
    POINT,
    WNDENUMPROC,
    WM_GETTEXT,
    WM_GETTEXTLENGTH,
    WM_SETTEXT,
    _format_runtime_id,
    _hash_process_generation,
    check_uipi_access,
    find_windows,
    get_foreground_window,
    get_process_creation_time,
    get_process_generation,
    get_window_info,
    user32,
)

# CLSIDs & COM timeouts
CLSID_CUIAutomation8 = "{e22ad333-b25f-460c-83d0-0581107395c9}"
CLSID_CUIAutomation = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
DEFAULT_UIA_TRANSACTION_TIMEOUT_MS = 1200
DEFAULT_UIA_CONNECTION_TIMEOUT_MS = 500

# Pattern & Property IDs from UIAutomationClient
UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_RANGE_VALUE_PATTERN_ID = 10003
UIA_SCROLL_PATTERN_ID = 10004
UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015

UIA_RUNTIME_ID_PROPERTY_ID = 30000
UIA_BOUNDING_RECTANGLE_PROPERTY_ID = 30001
UIA_CONTROL_TYPE_PROPERTY_ID = 30003
UIA_NAME_PROPERTY_ID = 30005
UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID = 30009
UIA_IS_ENABLED_PROPERTY_ID = 30010
UIA_AUTOMATION_ID_PROPERTY_ID = 30011
UIA_IS_OFFSCREEN_PROPERTY_ID = 30022
UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID = 30028
UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID = 30031
UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID = 30033
UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID = 30034
UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID = 30036
UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID = 30041
UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID = 30043
UIA_VALUE_VALUE_PROPERTY_ID = 30045
UIA_VALUE_IS_READONLY_PROPERTY_ID = 30046
UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID = 30051

PROPERTY_CONDITION_FLAGS_NONE = 0
PROPERTY_CONDITION_FLAGS_IGNORE_CASE = 1
PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING = 2

# ScrollAmount enum values (UIAutomationClient)
SCROLL_AMOUNT_LARGE_DECREMENT = 0
SCROLL_AMOUNT_SMALL_DECREMENT = 1
SCROLL_AMOUNT_NO_AMOUNT = 2
SCROLL_AMOUNT_LARGE_INCREMENT = 3
SCROLL_AMOUNT_SMALL_INCREMENT = 4

TOGGLE_STATE_NAMES: dict[int, str] = {
    0: "off",
    1: "on",
    2: "indeterminate",
}

EXPAND_COLLAPSE_STATE_NAMES: dict[int, str] = {
    0: "collapsed",
    1: "expanded",
    2: "partially_expanded",
    3: "leaf",
}

_REF_TOKEN_RE = re.compile(r"^e\d+$", re.IGNORECASE)

_CACHE_PROPERTY_IDS: tuple[int, ...] = (
    UIA_RUNTIME_ID_PROPERTY_ID,
    UIA_BOUNDING_RECTANGLE_PROPERTY_ID,
    UIA_CONTROL_TYPE_PROPERTY_ID,
    UIA_NAME_PROPERTY_ID,
    UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID,
    UIA_IS_ENABLED_PROPERTY_ID,
    UIA_AUTOMATION_ID_PROPERTY_ID,
    UIA_IS_OFFSCREEN_PROPERTY_ID,
    UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_VALUE_VALUE_PROPERTY_ID,
    UIA_VALUE_IS_READONLY_PROPERTY_ID,
    UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID,
)


def serialize_toggle_state(state: Any) -> str:
    """Serialize UIA ToggleState enum integer to canonical string label."""
    try:
        return TOGGLE_STATE_NAMES.get(int(state), "unknown")
    except Exception:
        return "unknown"


def serialize_expand_collapse_state(state: Any) -> str:
    """Serialize UIA ExpandCollapseState enum integer to canonical string label."""
    try:
        return EXPAND_COLLAPSE_STATE_NAMES.get(int(state), "unknown")
    except Exception:
        return "unknown"


def _runtime_id_digest(rid: tuple[int, ...] | list[int] | str | None) -> str:
    rid_str = _format_runtime_id(rid)
    if not rid_str:
        return ""
    return hashlib.sha256(rid_str.encode("utf-8")).hexdigest()[:16]

INTERACTIVE_CONTROL_TYPES: dict[int, str] = {
    50000: "Button",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50007: "ListItem",
    50011: "MenuItem",
    50013: "RadioButton",
    50015: "Slider",
    50016: "Spinner",
    50019: "TabItem",
    50024: "TreeItem",
    50031: "SplitButton",
}

CONTROL_TYPE_NAMES: dict[int, str] = {
    **INTERACTIVE_CONTROL_TYPES,
    50001: "Calendar",
    50006: "Image",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50012: "ProgressBar",
    50014: "ScrollBar",
    50017: "StatusBar",
    50018: "Tab",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

# Leaf UIA types that do not contain distinct interactive descendants worth querying
_LEAF_NON_CONTAINER_TYPES: frozenset[int] = frozenset(
    {
        50000,  # Button
        50002,  # CheckBox
        50004,  # Edit
        50005,  # Hyperlink
        50006,  # Image
        50012,  # ProgressBar
        50013,  # RadioButton
        50014,  # ScrollBar
        50015,  # Slider
        50020,  # Text
        50022,  # ToolTip
        50027,  # Thumb
        50038,  # Separator
    }
)
# Layout wrappers that may occasionally have zero bounding rect at shallow depth
_TRANSPARENT_CONTAINER_TYPES: frozenset[int] = frozenset({50025, 50026, 50030, 50032, 50033})

_THREAD_LOCAL = threading.local()
_UIA_GEN_LOCK = threading.Lock()
_UIA_MOD_CACHE: Any | None = None

_UIA_MAX_WORKERS = 6
_POOL_LOCK = threading.Lock()
_POOL_GENERATION = 0
_STUCK_WORKERS = 0
_UIA_EXECUTOR = ThreadPoolExecutor(max_workers=_UIA_MAX_WORKERS, thread_name_prefix="uia-worker")


class UiaRefCache:
    """Thread-safe TTL cache storing snapshot UIA element refs (e1, e2, ...) for fast follow-up actions."""

    def __init__(self, ttl_s: float = 120.0) -> None:
        self.ttl_s = float(ttl_s)
        self._lock = threading.RLock()
        self._meta: dict[str, dict[str, Any]] = {}
        self._elements: dict[str, Any] = {}
        self._expires: dict[str, float] = {}
        self._generation: int = 0

    def next_generation(self) -> int:
        with self._lock:
            self._generation += 1
            return self._generation

    @staticmethod
    def _norm_ref(ref: str) -> str:
        return str(ref).strip().lower()

    def _purge_locked(self, now: float) -> int:
        expired = [k for k, exp in self._expires.items() if exp <= now]
        for k in expired:
            self._meta.pop(k, None)
            self._elements.pop(k, None)
            self._expires.pop(k, None)
        return len(expired)

    def set(
        self,
        ref: str,
        entry: dict[str, Any],
        element: Any = None,
        ttl_s: float | None = None,
    ) -> None:
        key = self._norm_ref(ref)
        if not key:
            return
        now = time.monotonic()
        exp = now + (self.ttl_s if ttl_s is None else float(ttl_s))
        with self._lock:
            self._generation += 1
            self._purge_locked(now)
            self._meta[key] = dict(entry)
            if element is not None:
                self._elements[key] = element
            else:
                self._elements.pop(key, None)
            self._expires[key] = exp

    def replace_snapshot(
        self,
        records: list[tuple[dict[str, Any], Any]],
        ttl_s: float | None = None,
        generation: int | None = None,
    ) -> bool:
        now = time.monotonic()
        exp = now + (self.ttl_s if ttl_s is None else float(ttl_s))
        with self._lock:
            if generation is not None and generation < self._generation:
                return False
            if generation is None:
                self._generation += 1
            self._meta.clear()
            self._elements.clear()
            self._expires.clear()
            for entry, element in records:
                key = self._norm_ref(str(entry.get("ref", "")))
                if not key:
                    continue
                self._meta[key] = dict(entry)
                if element is not None:
                    self._elements[key] = element
                self._expires[key] = exp
            return True

    def get(self, ref: str) -> dict[str, Any] | None:
        key = self._norm_ref(ref)
        if not key:
            return None
        now = time.monotonic()
        with self._lock:
            exp = self._expires.get(key)
            if exp is None or exp <= now:
                self._meta.pop(key, None)
                self._elements.pop(key, None)
                self._expires.pop(key, None)
                return None
            return dict(self._meta[key])

    def get_with_element(self, ref: str) -> tuple[dict[str, Any] | None, Any]:
        key = self._norm_ref(ref)
        if not key:
            return None, None
        now = time.monotonic()
        with self._lock:
            exp = self._expires.get(key)
            if exp is None or exp <= now:
                self._meta.pop(key, None)
                self._elements.pop(key, None)
                self._expires.pop(key, None)
                return None, None
            return dict(self._meta[key]), self._elements.get(key)

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._meta.clear()
            self._elements.clear()
            self._expires.clear()

    def prune_expired(self) -> int:
        with self._lock:
            return self._purge_locked(time.monotonic())

    def __len__(self) -> int:
        with self._lock:
            self._purge_locked(time.monotonic())
            return len(self._meta)

    def __contains__(self, ref: object) -> bool:
        if not isinstance(ref, str):
            return False
        return self.get(ref) is not None


UIA_REF_CACHE = UiaRefCache(ttl_s=120.0)


def resolve_uia_ref(ref: str) -> dict[str, Any] | None:
    """Resolve a cached UIA snapshot ref (e.g. 'e1') to its metadata dict, or None if expired/missing."""
    return UIA_REF_CACHE.get(ref)


def _get_uia_module() -> Any:
    global _UIA_MOD_CACHE
    if comtypes is None:
        raise RuntimeError("comtypes is unavailable (Windows UIAutomation required).")
    if _UIA_MOD_CACHE is not None:
        return _UIA_MOD_CACHE
    with _UIA_GEN_LOCK:
        if _UIA_MOD_CACHE is None:
            _UIA_MOD_CACHE = comtypes.client.GetModule("UIAutomationCore.dll")
        return _UIA_MOD_CACHE


def _ensure_uia_client() -> tuple[Any, Any]:
    """Initialize thread-local COM MTA apartment & CUIAutomation8 (IUIAutomation2) singleton."""
    uia = getattr(_THREAD_LOCAL, "uia", None)
    mod = getattr(_THREAD_LOCAL, "mod", None)
    if uia is not None and mod is not None:
        return uia, mod

    if not getattr(_THREAD_LOCAL, "com_initialized", False):
        # COINIT_MULTITHREADED = 0
        ctypes.windll.ole32.CoInitializeEx(None, 0)
        _THREAD_LOCAL.com_initialized = True

    mod = _get_uia_module()
    uia = None
    uia_version = 1

    # Prefer CUIAutomation8 + IUIAutomation2 so TransactionTimeout/ConnectionTimeout bound stuck apps
    if hasattr(mod, "IUIAutomation2"):
        try:
            uia = comtypes.client.CreateObject(
                CLSID_CUIAutomation8,
                interface=mod.IUIAutomation2,
            )
            uia_version = 2
            try:
                uia.TransactionTimeout = DEFAULT_UIA_TRANSACTION_TIMEOUT_MS
            except Exception:
                pass
            try:
                uia.ConnectionTimeout = DEFAULT_UIA_CONNECTION_TIMEOUT_MS
            except Exception:
                pass
        except Exception:
            uia = None

    if uia is None:
        uia = comtypes.client.CreateObject(
            CLSID_CUIAutomation,
            interface=mod.IUIAutomation,
        )
        uia_version = 1

    _THREAD_LOCAL.uia = uia
    _THREAD_LOCAL.mod = mod
    _THREAD_LOCAL.uia_version = uia_version
    return uia, mod


def warm_uia_client(timeout_ms: int = 3000) -> bool:
    """Pre-initialize COM MTA + CUIAutomation8 on a UIA worker thread (safe for daemon startup)."""
    def _warm() -> dict[str, Any]:
        uia, _ = _ensure_uia_client()
        return {"ok": uia is not None}

    try:
        res = _run_with_deadline(_warm, timeout_ms=timeout_ms)
        return bool(res.get("ok"))
    except Exception:
        return False


def check_uia_available() -> bool:
    try:
        uia, _ = _ensure_uia_client()
        return uia is not None
    except Exception:
        return False


def _get_hwnd_class(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _find_descendant_hwnd_by_class(parent_hwnd: int, class_name: str) -> int:
    """Recursively locate first child window matching class_name (thread-safe WNDENUMPROC)."""
    target_l = class_name.lower()
    found = 0

    def _cb(child_hwnd: int, _lp: int) -> bool:
        nonlocal found
        if _get_hwnd_class(int(child_hwnd)).lower() == target_l:
            found = int(child_hwnd)
            return False
        return True

    user32.EnumChildWindows(parent_hwnd, WNDENUMPROC(_cb), 0)
    return found


def _find_file_dialog_edit_hwnd(dialog_hwnd: int) -> int:
    """Locate the File Name Edit HWND in a #32770 dialog via ComboBoxEx32 -> ComboBox -> Edit chain."""
    # 1. Explicit File Name control IDs: 1148 (cmb13 / ComboBoxEx32) & 1152 (edt1 / Edit)
    for ctrl_id in (1148, 1152):
        item = int(user32.GetDlgItem(dialog_hwnd, ctrl_id) or 0)
        if not item:
            continue
        cls = _get_hwnd_class(item).lower()
        if cls == "edit":
            return item
        if cls == "comboboxex32":
            cb = int(user32.FindWindowExW(item, None, "ComboBox", None) or 0)
            if cb:
                ed = int(user32.FindWindowExW(cb, None, "Edit", None) or 0)
                if ed:
                    return ed
            ed = int(user32.FindWindowExW(item, None, "Edit", None) or 0)
            if ed:
                return ed
        if cls == "combobox":
            ed = int(user32.FindWindowExW(item, None, "Edit", None) or 0)
            if ed:
                return ed

    # 2. Modern Vista/10/11 IFileDialog #32770 embeds ComboBoxEx32 -> ComboBox -> Edit under DUI host
    cbex = _find_descendant_hwnd_by_class(dialog_hwnd, "ComboBoxEx32")
    if cbex:
        cb = int(user32.FindWindowExW(cbex, None, "ComboBox", None) or 0)
        if cb:
            ed = int(user32.FindWindowExW(cb, None, "Edit", None) or 0)
            if ed:
                return ed
        ed = int(user32.FindWindowExW(cbex, None, "Edit", None) or 0)
        if ed:
            return ed

    # 3. Fallback to first descendant Edit
    return _find_descendant_hwnd_by_class(dialog_hwnd, "Edit")


def handle_file_dialog_fastpath(
    hwnd: int,
    text: str | None = None,
    submit: bool = True,
) -> dict[str, Any]:
    """Fill and submit Windows #32770 Open/Save As dialog silently via Win32 messages."""
    t0 = time.perf_counter()
    uipi = check_uipi_access(hwnd)
    if not uipi["allowed"]:
        return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Elevated file dialog.", "uipi": uipi}

    edit_hwnd = 0
    if text is not None:
        edit_hwnd = _find_file_dialog_edit_hwnd(hwnd)
        if not edit_hwnd:
            return {"ok": False, "code": "DIALOG_EDIT_NOT_FOUND", "error": "Could not locate Edit field in #32770 dialog."}
        buf = ctypes.create_unicode_buffer(text)
        user32.SendMessageW(edit_hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))

    if submit:
        # Control ID 1 = IDOK ("Open" / "Save") with 64-bit-safe GetDlgItem prototype
        dlg_item = int(user32.GetDlgItem(hwnd, 1) or 0)
        ok_btn = int(user32.FindWindowExW(hwnd, None, "Button", None) or 0) if not dlg_item else 0
        btn_hwnd = dlg_item or ok_btn
        if btn_hwnd:
            user32.PostMessageW(btn_hwnd, BM_CLICK, 0, 0)

    return {
        "ok": True,
        "tier": "tier2_uia",
        "method": "win32_file_dialog_fastpath",
        "background": True,
        "edit_hwnd": edit_hwnd or None,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _resolve_target_hwnd(title: str | None, hwnd: int | None = None) -> int:
    if hwnd:
        return int(hwnd)
    if title:
        wins = find_windows(title_query=title, visible_only=True)
        if wins:
            return int(wins[0]["hwnd"])
    return get_foreground_window()


def _build_cache_request(uia: Any, mod: Any) -> Any:
    """Create an IUIAutomationCacheRequest pre-fetching all properties needed in 1 COM RPC."""
    cr = uia.CreateCacheRequest()
    for prop_id in _CACHE_PROPERTY_IDS:
        try:
            cr.AddProperty(prop_id)
        except Exception:
            pass
    try:
        cr.TreeScope = getattr(mod, "TreeScope_Element", 1)
    except Exception:
        pass
    return cr


def _element_from_handle_cached(uia: Any, hwnd: int, cache_req: Any) -> Any:
    if hwnd:
        if hasattr(uia, "ElementFromHandleBuildCache"):
            try:
                return uia.ElementFromHandleBuildCache(hwnd, cache_req)
            except Exception:
                pass
        return uia.ElementFromHandle(hwnd)
    if hasattr(uia, "GetRootElementBuildCache"):
        try:
            return uia.GetRootElementBuildCache(cache_req)
        except Exception:
            pass
    return uia.GetRootElement()


def _read_rect_tuple(rc: Any) -> tuple[int, int, int, int] | None:
    if rc is None:
        return None
    try:
        left = int(rc.left)
        top = int(rc.top)
        right = int(rc.right)
        bottom = int(rc.bottom)
    except AttributeError:
        try:
            # Some mock/VARIANT rectangles are 4-tuples (left, top, width, height) or (l, t, r, b)
            left, top, right, bottom = int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3])
        except Exception:
            return None
    except Exception:
        return None
    if right - left <= 0 or bottom - top <= 0:
        return None
    return left, top, right, bottom


def _read_cached_bounds(el: Any, is_offscreen: bool = False) -> tuple[int, int, int, int] | None:
    if is_offscreen:
        return None
    try:
        rc = el.CachedBoundingRectangle
    except Exception:
        try:
            rc = el.CurrentBoundingRectangle
        except Exception:
            return None
    return _read_rect_tuple(rc)


def _read_cached_str_prop(el: Any, attr: str, fallback_attr: str | None = None) -> str:
    try:
        val = getattr(el, attr)
        if isinstance(val, str):
            return val.strip()
    except Exception:
        pass
    if fallback_attr:
        try:
            val = getattr(el, fallback_attr)
            if isinstance(val, str):
                return val.strip()
        except Exception:
            pass
    return ""


def _read_cached_bool_prop(el: Any, attr: str, default: bool = False) -> bool:
    try:
        return bool(getattr(el, attr))
    except Exception:
        return default


def _read_cached_value(el: Any) -> str:
    try:
        if hasattr(el, "GetCachedPropertyValueEx"):
            val = el.GetCachedPropertyValueEx(UIA_VALUE_VALUE_PROPERTY_ID, True)
            if isinstance(val, str):
                return val.strip()
        elif hasattr(el, "GetCachedPropertyValue"):
            val = el.GetCachedPropertyValue(UIA_VALUE_VALUE_PROPERTY_ID)
            if isinstance(val, str):
                return val.strip()
    except Exception:
        pass
    return ""


def _read_cached_runtime_id(el: Any) -> tuple[int, ...] | None:
    try:
        if hasattr(el, "GetCachedPropertyValueEx"):
            rid = el.GetCachedPropertyValueEx(UIA_RUNTIME_ID_PROPERTY_ID, True)
        elif hasattr(el, "GetCachedPropertyValue"):
            rid = el.GetCachedPropertyValue(UIA_RUNTIME_ID_PROPERTY_ID)
        else:
            rid = None
        if isinstance(rid, (tuple, list)) and rid:
            return tuple(int(x) for x in rid)
    except Exception:
        pass
    return None


def _read_cached_bool_prop_id(el: Any, prop_id: int) -> bool | None:
    """Read a cached UIA BOOL property without extra COM RPCs; ignores COM NotSupportedValue objects."""
    try:
        if hasattr(el, "GetCachedPropertyValueEx"):
            val = el.GetCachedPropertyValueEx(prop_id, True)
        elif hasattr(el, "GetCachedPropertyValue"):
            val = el.GetCachedPropertyValue(prop_id)
        else:
            return None
        if isinstance(val, (bool, int)):
            return bool(val)
    except Exception:
        pass
    return None


def _read_cached_patterns(el: Any, is_enabled: bool) -> list[str]:
    """Derive mutation-authorized operation labels purely from cached UIA pattern availability."""
    patterns: list[str] = []
    if _read_cached_bool_prop_id(el, UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID):
        patterns.append("invoke")
    if _read_cached_bool_prop_id(el, UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID):
        patterns.append("toggle")
    if _read_cached_bool_prop_id(el, UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID):
        patterns.append("select")
    if _read_cached_bool_prop_id(el, UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID):
        patterns.extend(("expand", "collapse"))
    if _read_cached_bool_prop_id(el, UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID):
        if _read_cached_bool_prop_id(el, UIA_VALUE_IS_READONLY_PROPERTY_ID) is not True:
            patterns.append("set_text")
    if _read_cached_bool_prop_id(el, UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID):
        if _read_cached_bool_prop_id(el, UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID) is not True:
            patterns.extend(("set_value", "increment", "decrement"))
    if _read_cached_bool_prop_id(el, UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID):
        patterns.extend(("scroll_up", "scroll_down", "scroll_left", "scroll_right"))
    focusable = _read_cached_bool_prop(el, "CachedIsKeyboardFocusable", False)
    if is_enabled and focusable:
        patterns.append("focus")
    return patterns


def _read_live_runtime_id(el: Any) -> tuple[int, ...] | None:
    if el is None:
        return None
    try:
        rid: Any = None
        if hasattr(el, "GetRuntimeId"):
            rid = el.GetRuntimeId()
        elif hasattr(el, "GetCurrentPropertyValue"):
            rid = el.GetCurrentPropertyValue(UIA_RUNTIME_ID_PROPERTY_ID)
        if isinstance(rid, (tuple, list)) and rid:
            return tuple(int(x) for x in rid)
    except Exception:
        pass
    return None


def _read_live_bool_prop(el: Any, prop_id: int, attr_name: str) -> bool | None:
    if el is None:
        return None
    try:
        if hasattr(el, attr_name):
            val = getattr(el, attr_name)
            if isinstance(val, (bool, int)):
                return bool(val)
    except Exception:
        pass
    try:
        if hasattr(el, "GetCurrentPropertyValueEx"):
            val = el.GetCurrentPropertyValueEx(prop_id, True)
            if isinstance(val, (bool, int)):
                return bool(val)
        elif hasattr(el, "GetCurrentPropertyValue"):
            val = el.GetCurrentPropertyValue(prop_id)
            if isinstance(val, (bool, int)):
                return bool(val)
    except Exception:
        pass
    return None


def _get_element_bounds(el: Any) -> tuple[int, int, int, int] | None:
    try:
        if getattr(el, "CurrentIsOffscreen", 0):
            return None
        return _read_rect_tuple(el.CurrentBoundingRectangle)
    except Exception:
        return None


def _create_prop_cond_ignore_case(
    uia: Any,
    mod: Any,
    prop_id: int,
    value: str,
    match_substring: bool = False,
) -> Any | None:
    flags = getattr(mod, "PropertyConditionFlags_IgnoreCase", PROPERTY_CONDITION_FLAGS_IGNORE_CASE)
    if match_substring:
        flags |= getattr(mod, "PropertyConditionFlags_MatchSubstring", PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING)
    if hasattr(uia, "CreatePropertyConditionEx"):
        try:
            return uia.CreatePropertyConditionEx(prop_id, value, flags)
        except Exception:
            pass
    if not match_substring:
        try:
            return uia.CreatePropertyCondition(prop_id, value)
        except Exception:
            pass
    return None


def _uia_find_by_text(
    root_el: Any,
    uia: Any,
    mod: Any,
    query: str,
    deadline: float | None = None,
    max_depth: int = 8,
    max_nodes: int = 320,
) -> Any | None:
    """Fast case-insensitive C++ property search (Name/AutomationId), then bounded cached BFS fallback."""
    scope_desc = getattr(mod, "TreeScope_Descendants", 4)

    # 1. Native C++ case-insensitive exact Name match
    cond_name = _create_prop_cond_ignore_case(uia, mod, UIA_NAME_PROPERTY_ID, query, match_substring=False)
    if cond_name is not None:
        try:
            el = root_el.FindFirst(scope_desc, cond_name)
            if el:
                return el
        except Exception:
            pass

    if deadline is not None and time.perf_counter() >= deadline:
        return None

    # 2. Native C++ case-insensitive AutomationId match
    cond_aid = _create_prop_cond_ignore_case(uia, mod, UIA_AUTOMATION_ID_PROPERTY_ID, query, match_substring=False)
    if cond_aid is not None:
        try:
            el = root_el.FindFirst(scope_desc, cond_aid)
            if el:
                return el
        except Exception:
            pass

    if deadline is not None and time.perf_counter() >= deadline:
        return None

    # 3. Native C++ case-insensitive substring Name match (Windows 10/11 UIA)
    cond_sub = _create_prop_cond_ignore_case(uia, mod, UIA_NAME_PROPERTY_ID, query, match_substring=True)
    if cond_sub is not None:
        try:
            el = root_el.FindFirst(scope_desc, cond_sub)
            if el:
                return el
        except Exception:
            pass

    if deadline is not None and time.perf_counter() >= deadline:
        return None

    # 4. Bounded cached BFS scan over direct children (zero uncached per-node COM RPCs)
    cache_req = _build_cache_request(uia, mod)
    true_cond = uia.CreateTrueCondition()
    scope_children = getattr(mod, "TreeScope_Children", 2)
    q_low = query.lower()
    queue: deque[tuple[Any, int]] = deque([(root_el, 0)])
    visited = 0

    while queue and visited < max_nodes:
        if deadline is not None and time.perf_counter() >= deadline:
            return None
        node, depth = queue.popleft()
        if depth >= max_depth:
            continue
        try:
            children = node.FindAllBuildCache(scope_children, true_cond, cache_req)
        except Exception:
            continue
        if not children:
            continue
        count = int(getattr(children, "Length", 0) or 0)
        for i in range(count):
            if deadline is not None and time.perf_counter() >= deadline:
                return None
            if visited >= max_nodes:
                break
            visited += 1
            try:
                cand = children.GetElement(i)
            except Exception:
                continue
            is_offscreen = _read_cached_bool_prop(cand, "CachedIsOffscreen", False)
            if is_offscreen:
                continue
            name = _read_cached_str_prop(cand, "CachedName")
            aid = _read_cached_str_prop(cand, "CachedAutomationId")
            if (name and q_low in name.lower()) or (aid and q_low in aid.lower()):
                return cand
            try:
                ctype = int(cand.CachedControlType)
            except Exception:
                ctype = 0
            if depth + 1 < max_depth and ctype not in _LEAF_NON_CONTAINER_TYPES:
                queue.append((cand, depth + 1))

    return None


class _InvokeGuard:
    """Atomic cancel-vs-invoke handshake preventing late background UIA invokes after timeout."""

    __slots__ = ("_lock", "cancelled", "invoke_started")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.cancelled = False
        self.invoke_started = False

    def try_start_invoke(self) -> bool:
        with self._lock:
            if self.cancelled:
                return False
            self.invoke_started = True
            return True

    def clear_invoke_on_error(self) -> None:
        with self._lock:
            self.invoke_started = False

    def cancel_on_timeout(self) -> bool:
        """Atomically cancel future invokes; returns True if an invoke already started."""
        with self._lock:
            self.cancelled = True
            return self.invoke_started


def _try_invoke_semantic_patterns(
    el: Any,
    mod: Any,
    invoke_guard: _InvokeGuard | None = None,
) -> str | None:
    """Invoke UIA Invoke/Toggle/SelectionItem pattern silently in background; returns pattern name or None."""
    for pat_id, method_name in (
        (UIA_INVOKE_PATTERN_ID, "Invoke"),
        (UIA_TOGGLE_PATTERN_ID, "Toggle"),
        (UIA_SELECTION_ITEM_PATTERN_ID, "Select"),
    ):
        if invoke_guard is not None and invoke_guard.cancelled:
            return None
        try:
            unk = el.GetCurrentPattern(pat_id)
            if unk:
                if pat_id == UIA_INVOKE_PATTERN_ID:
                    pat = unk.QueryInterface(mod.IUIAutomationInvokePattern)
                    if invoke_guard is not None and not invoke_guard.try_start_invoke():
                        return None
                    pat.Invoke()
                elif pat_id == UIA_TOGGLE_PATTERN_ID:
                    pat = unk.QueryInterface(mod.IUIAutomationTogglePattern)
                    if invoke_guard is not None and not invoke_guard.try_start_invoke():
                        return None
                    pat.Toggle()
                else:
                    pat = unk.QueryInterface(mod.IUIAutomationSelectionItemPattern)
                    if invoke_guard is not None and not invoke_guard.try_start_invoke():
                        return None
                    pat.Select()
                return method_name
        except Exception:
            if invoke_guard is not None:
                invoke_guard.clear_invoke_on_error()
            continue
    return None


def _click_uia_sync(
    hwnd: int,
    text: str,
    deadline: float | None = None,
    invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _ensure_uia_client()
    root = uia.ElementFromHandle(hwnd) if hwnd else uia.GetRootElement()
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "Could not acquire UIA root element."}

    el = _uia_find_by_text(root, uia, mod, text, deadline=deadline)
    if not el:
        return {"ok": False, "code": "UIA_NOT_FOUND", "error": f"UIA element '{text}' not found."}

    bounds = _get_element_bounds(el)
    if invoke_guard is not None and invoke_guard.cancelled:
        return {
            "ok": False,
            "code": "UIA_TIMEOUT",
            "tier": "tier2_uia",
            "invoke_in_flight": False,
            "error": "UIA click cancelled after timeout before invoke.",
        }
    method_name = _try_invoke_semantic_patterns(el, mod, invoke_guard=invoke_guard)
    if method_name:
        return {
            "ok": True,
            "tier": "tier2_uia",
            "background": True,
            "pattern": method_name,
            "bounds": list(bounds) if bounds else None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    if invoke_guard is not None and invoke_guard.cancelled:
        return {
            "ok": False,
            "code": "UIA_TIMEOUT",
            "tier": "tier2_uia",
            "invoke_in_flight": False,
            "error": "UIA click cancelled after timeout before invoke.",
        }

    if bounds is None:
        return {"ok": False, "code": "UIA_NO_BOUNDS", "error": "UIA element has empty or offscreen BoundingRectangle."}

    return {
        "ok": False,
        "code": "UIA_NO_PATTERN_HAS_BOUNDS",
        "bounds": list(bounds),
        "center_phys": [(bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2],
        "error": "UIA element found with bounds but no semantic Invoke pattern.",
    }


def _click_uia_ref_sync(
    entry: dict[str, Any],
    live_el: Any | None,
    invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ref = str(entry.get("ref", ""))
    hwnd = int(entry.get("hwnd") or 0)
    rect = list(entry.get("rect") or [])
    center_phys = list(entry.get("center_phys") or [])
    norm_xy = list(entry.get("norm_xy") or [])
    monitor = int(entry.get("monitor", 0))

    uia, mod = _ensure_uia_client()
    el = live_el

    # Try semantic pattern on cached live element first (single COM RPC, <1ms)
    if el is not None:
        method_name = _try_invoke_semantic_patterns(el, mod, invoke_guard=invoke_guard)
        if method_name:
            fresh_bounds = _get_element_bounds(el) or (tuple(rect) if len(rect) == 4 else None)
            return {
                "ok": True,
                "tier": "tier2_uia",
                "background": True,
                "ref": ref,
                "hwnd": hwnd,
                "pattern": method_name,
                "bounds": list(fresh_bounds) if fresh_bounds else rect,
                "center_phys": center_phys,
                "norm_xy": norm_xy,
                "monitor": monitor,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if invoke_guard is not None and invoke_guard.cancelled:
            return {
                "ok": False,
                "code": "UIA_TIMEOUT",
                "tier": "tier2_uia",
                "ref": ref,
                "invoke_in_flight": False,
                "error": "UIA ref click cancelled after timeout before invoke.",
            }

    # Re-acquire element fast via ElementFromPoint at cached center_phys if live_el was missing/stale
    if len(center_phys) == 2:
        try:
            pt = POINT(int(center_phys[0]), int(center_phys[1]))
            cand = uia.ElementFromPoint(pt)
            if cand is not None:
                expected_name = str(entry.get("name", "")).strip().lower()
                cand_name = ""
                try:
                    cand_name = (cand.CurrentName or "").strip().lower()
                except Exception:
                    pass
                if not expected_name or not cand_name or expected_name == cand_name:
                    method_name = _try_invoke_semantic_patterns(cand, mod, invoke_guard=invoke_guard)
                    if method_name:
                        fresh_bounds = _get_element_bounds(cand) or (tuple(rect) if len(rect) == 4 else None)
                        return {
                            "ok": True,
                            "tier": "tier2_uia",
                            "background": True,
                            "ref": ref,
                            "hwnd": hwnd,
                            "pattern": method_name,
                            "bounds": list(fresh_bounds) if fresh_bounds else rect,
                            "center_phys": center_phys,
                            "norm_xy": norm_xy,
                            "monitor": monitor,
                            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                    if invoke_guard is not None and invoke_guard.cancelled:
                        return {
                            "ok": False,
                            "code": "UIA_TIMEOUT",
                            "tier": "tier2_uia",
                            "ref": ref,
                            "invoke_in_flight": False,
                            "error": "UIA ref click cancelled after timeout before invoke.",
                        }
        except Exception:
            pass

    if len(rect) == 4 and len(center_phys) == 2:
        return {
            "ok": False,
            "code": "UIA_NO_PATTERN_HAS_BOUNDS",
            "ref": ref,
            "hwnd": hwnd,
            "bounds": rect,
            "center_phys": center_phys,
            "norm_xy": norm_xy,
            "monitor": monitor,
            "error": f"UIA ref '{ref}' has cached bounds but no semantic Invoke pattern.",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return {
        "ok": False,
        "code": "UIA_NO_BOUNDS",
        "ref": ref,
        "error": f"UIA ref '{ref}' has no usable pattern or bounds.",
    }


def _type_uia_sync(hwnd: int, text: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    info = get_window_info(hwnd)
    if info.get("class_name") == "#32770":
        return handle_file_dialog_fastpath(hwnd, text=text, submit=False)

    uia, mod = _ensure_uia_client()
    focused = uia.GetFocusedElement()
    if focused:
        try:
            unk = focused.GetCurrentPattern(UIA_VALUE_PATTERN_ID)
            if unk:
                vp = unk.QueryInterface(mod.IUIAutomationValuePattern)
                if not vp.CurrentIsReadOnly:
                    vp.SetValue(text)
                    return {
                        "ok": True,
                        "tier": "tier2_uia",
                        "background": True,
                        "method": "ValuePattern",
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
        except Exception:
            pass
    return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "error": "Focused control has no writable ValuePattern."}


def _extract_uia_sync(
    hwnd: int,
    max_elements: int = 150,
    max_depth: int = 8,
    deadline: float | None = None,
    partial_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _ensure_uia_client()
    cache_req = _build_cache_request(uia, mod)
    root = _element_from_handle_cached(uia, hwnd, cache_req)
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "No UIA root."}

    true_cond = uia.CreateTrueCondition()
    scope_children = getattr(mod, "TreeScope_Children", 2)

    texts: list[str] = []
    seen: set[str] = set()
    queue: deque[tuple[Any, int]] = deque([(root, 0)])
    max_nodes = max(max_elements * 5, 300)
    visited = 0
    partial = False
    truncated = False

    def _add_text(val: str) -> None:
        if val and val not in seen and len(texts) < max_elements:
            seen.add(val)
            texts.append(val)
            if partial_state is not None:
                partial_state["texts"] = list(texts)

    while queue:
        if deadline is not None and time.perf_counter() >= deadline:
            partial = True
            truncated = True
            break
        if len(texts) >= max_elements or visited >= max_nodes:
            truncated = True
            break
        node, depth = queue.popleft()
        if depth >= max_depth:
            truncated = True
            continue
        try:
            children = node.FindAllBuildCache(scope_children, true_cond, cache_req)
        except Exception:
            continue
        if not children:
            continue
        count = int(getattr(children, "Length", 0) or 0)
        for i in range(count):
            if deadline is not None and time.perf_counter() >= deadline:
                partial = True
                truncated = True
                break
            if len(texts) >= max_elements or visited >= max_nodes:
                truncated = True
                break
            visited += 1
            try:
                cand = children.GetElement(i)
            except Exception:
                continue
            if _read_cached_bool_prop(cand, "CachedIsOffscreen", False):
                continue
            name = _read_cached_str_prop(cand, "CachedName")
            value = _read_cached_value(cand)
            if name:
                _add_text(name)
            if value and value != name:
                _add_text(value[:400])
            try:
                ctype = int(cand.CachedControlType)
            except Exception:
                ctype = 0
            if depth + 1 < max_depth and ctype not in _LEAF_NON_CONTAINER_TYPES:
                queue.append((cand, depth + 1))

    if not texts:
        return {"ok": False, "code": "UIA_EMPTY_TREE", "error": "UIA tree returned no readable names."}
    return {
        "ok": True,
        "tier": "tier2_uia",
        "text": "\n".join(texts)[:16000],
        "count": len(texts),
        "partial": partial,
        "truncated": truncated,
        "visited": visited,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _rotate_pool_if_saturated(pool_gen: int) -> None:
    global _UIA_EXECUTOR, _POOL_GENERATION, _STUCK_WORKERS
    with _POOL_LOCK:
        if pool_gen != _POOL_GENERATION:
            return
        _STUCK_WORKERS += 1
        if _STUCK_WORKERS >= max(2, _UIA_MAX_WORKERS - 1):
            old_pool = _UIA_EXECUTOR
            _POOL_GENERATION += 1
            _STUCK_WORKERS = 0
            _UIA_EXECUTOR = ThreadPoolExecutor(
                max_workers=_UIA_MAX_WORKERS,
                thread_name_prefix="uia-worker",
            )
            try:
                old_pool.shutdown(wait=False, cancel_futures=False)
            except Exception:
                pass


def _mark_stuck_finished(pool_gen: int) -> None:
    global _STUCK_WORKERS
    with _POOL_LOCK:
        if pool_gen == _POOL_GENERATION and _STUCK_WORKERS > 0:
            _STUCK_WORKERS -= 1


def _run_with_deadline(
    fn: Callable[..., dict[str, Any]],
    *args: Any,
    timeout_ms: int = 80,
    partial_rescue: Callable[[], dict[str, Any] | None] | None = None,
    invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    with _POOL_LOCK:
        pool = _UIA_EXECUTOR
        pool_gen = _POOL_GENERATION
    fut = pool.submit(fn, *args)
    try:
        return fut.result(timeout=max(0.005, timeout_ms / 1000.0))
    except FutureTimeoutError:
        if not fut.done():
            _rotate_pool_if_saturated(pool_gen)
            fut.add_done_callback(lambda _f, g=pool_gen: _mark_stuck_finished(g))
        if partial_rescue is not None:
            rescued = partial_rescue()
            if rescued is not None:
                return rescued
        payload: dict[str, Any] = {
            "ok": False,
            "code": "UIA_TIMEOUT",
            "tier": "tier2_uia",
            "error": f"UIA operation exceeded {timeout_ms}ms circuit breaker.",
        }
        if invoke_guard is not None:
            in_flight = invoke_guard.cancel_on_timeout()
            payload["invoke_in_flight"] = in_flight
            if in_flight:
                payload["error"] = (
                    f"UIA invoke exceeded {timeout_ms}ms circuit breaker while already in flight; "
                    "skipping physical retry to prevent double-click."
                )
        return payload
    except Exception as exc:
        return {"ok": False, "code": "UIA_ERROR", "error": str(exc)}


def click_uia(
    text: str,
    title: str | None = None,
    timeout_ms: int = 250,
    hwnd: int | None = None,
) -> dict[str, Any]:
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if target_hwnd:
        uipi = check_uipi_access(target_hwnd)
        if not uipi["allowed"]:
            return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}
    soft_deadline = time.perf_counter() + max(0.02, (timeout_ms * 0.85) / 1000.0)
    invoke_guard = _InvokeGuard()
    return _run_with_deadline(
        _click_uia_sync,
        target_hwnd,
        text,
        soft_deadline,
        invoke_guard,
        timeout_ms=timeout_ms,
        invoke_guard=invoke_guard,
    )


def click_uia_ref(ref: str, timeout_ms: int = 250) -> dict[str, Any]:
    """Click a cached UIA snapshot ref (e.g. 'e1') via direct pattern or return cached bounds for Tier 3."""
    entry, live_el = UIA_REF_CACHE.get_with_element(ref)
    if entry is None:
        return {
            "ok": False,
            "code": "REF_NOT_FOUND",
            "ref": ref,
            "error": f"UIA ref '{ref}' not found or expired. Run snapshot --mode tree first.",
        }
    hwnd = int(entry.get("hwnd") or 0)
    if hwnd:
        uipi = check_uipi_access(hwnd)
        if not uipi["allowed"]:
            return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}
    invoke_guard = _InvokeGuard()
    res = _run_with_deadline(
        _click_uia_ref_sync,
        entry,
        live_el,
        invoke_guard,
        timeout_ms=timeout_ms,
        invoke_guard=invoke_guard,
    )
    if "ref" not in res:
        res["ref"] = ref
    return res


def type_uia(
    text: str,
    title: str | None = None,
    timeout_ms: int = 250,
    hwnd: int | None = None,
) -> dict[str, Any]:
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if target_hwnd:
        uipi = check_uipi_access(target_hwnd)
        if not uipi["allowed"]:
            return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}
    return _run_with_deadline(_type_uia_sync, target_hwnd, text, timeout_ms=timeout_ms)


_SUPPORTED_PATTERN_OPS: frozenset[str] = frozenset(
    {
        "invoke",
        "press",
        "toggle",
        "select",
        "expand",
        "collapse",
        "set_text",
        "set_value",
        "increment",
        "decrement",
        "scroll_up",
        "scroll_down",
        "scroll_left",
        "scroll_right",
        "focus",
    }
)


def _query_pattern(el: Any, pat_id: int, mod: Any, iface_name: str) -> Any | None:
    unk = el.GetCurrentPattern(pat_id)
    if not unk:
        return None
    iface = getattr(mod, iface_name, None) if mod is not None else None
    if iface is not None and hasattr(unk, "QueryInterface"):
        return unk.QueryInterface(iface)
    return unk


def _parse_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _verify_ref_identity(
    entry: dict[str, Any],
    live_el: Any | None,
    *,
    requested_hwnd: int | None = None,
    expected_process_generation: str | None = None,
    expected_runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> dict[str, Any] | None:
    ref = str(entry.get("ref", ""))
    entry_hwnd = int(entry.get("hwnd") or 0)
    if requested_hwnd and entry_hwnd and int(requested_hwnd) != entry_hwnd:
        return {
            "ok": False,
            "code": "STALE_STATE",
            "ref": ref,
            "error": f"Cached ref '{ref}' hwnd {entry_hwnd} does not match target hwnd {int(requested_hwnd)}.",
        }

    cached_rid = entry.get("runtime_id")
    cached_rid_digest = str(entry.get("runtime_id_digest") or _runtime_id_digest(cached_rid))
    if expected_runtime_id is not None:
        exp_str = _format_runtime_id(expected_runtime_id)
        if exp_str and cached_rid is not None and exp_str != _format_runtime_id(cached_rid) and exp_str != cached_rid_digest:
            return {
                "ok": False,
                "code": "STALE_STATE",
                "ref": ref,
                "error": f"Cached ref '{ref}' runtime_id does not match expected runtime_id.",
            }

    cached_gen = str(entry.get("process_generation") or "")
    if expected_process_generation and cached_gen and str(expected_process_generation) != cached_gen:
        return {
            "ok": False,
            "code": "PROCESS_GENERATION_MISMATCH",
            "ref": ref,
            "expected_process_generation": str(expected_process_generation),
            "cached_process_generation": cached_gen,
            "error": f"Cached ref '{ref}' process generation mismatch.",
        }

    live_rid = _read_live_runtime_id(live_el) if (live_el is not None and cached_rid is not None) else None
    if live_rid is not None and cached_rid is not None and tuple(live_rid) != tuple(cached_rid):
        return {
            "ok": False,
            "code": "STALE_STATE",
            "ref": ref,
            "error": f"Cached ref '{ref}' runtime_id changed since snapshot.",
        }

    target_gen = str(expected_process_generation or cached_gen)
    if target_gen and entry_hwnd:
        rid_for_hash = _format_runtime_id(live_rid if live_rid is not None else cached_rid)
        pid_hint = None if user32 is not None else entry.get("pid")
        live_gen = get_process_generation(entry_hwnd, pid=pid_hint, runtime_id=rid_for_hash)
        if live_gen and live_gen != target_gen:
            return {
                "ok": False,
                "code": "PROCESS_GENERATION_MISMATCH",
                "ref": ref,
                "expected_process_generation": target_gen,
                "live_process_generation": live_gen,
                "error": f"Window or process generation changed for ref '{ref}'.",
            }
    return None


def _execute_pattern_on_element(
    el: Any,
    mod: Any,
    operation: str,
    *,
    value: Any = None,
    invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    """Execute one pattern-authorized mutation directly on el (ControlType is never consulted)."""
    op = str(operation or "").strip().lower()
    if op not in _SUPPORTED_PATTERN_OPS:
        return {
            "ok": False,
            "code": "INVALID_ACTION",
            "operation": op,
            "error": f"Unsupported UIA pattern operation '{operation}'.",
        }
    if invoke_guard is not None and invoke_guard.cancelled:
        return {
            "ok": False,
            "code": "UIA_TIMEOUT",
            "tier": "tier2_uia",
            "invoke_in_flight": False,
            "error": f"UIA '{op}' cancelled after timeout before execution.",
        }

    def _begin() -> bool:
        return invoke_guard is None or invoke_guard.try_start_invoke()

    def _rollback() -> None:
        if invoke_guard is not None:
            invoke_guard.clear_invoke_on_error()

    if op in ("invoke", "press"):
        try:
            pat = _query_pattern(el, UIA_INVOKE_PATTERN_ID, mod, "IUIAutomationInvokePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "InvokePattern unavailable."}
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before Invoke."}
            pat.Invoke()
            return {"ok": True, "tier": "tier2_uia", "background": True, "pattern": "Invoke", "operation": op}
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op == "toggle":
        try:
            pat = _query_pattern(el, UIA_TOGGLE_PATTERN_ID, mod, "IUIAutomationTogglePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "TogglePattern unavailable."}
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before Toggle."}
            pat.Toggle()
            state = serialize_toggle_state(getattr(pat, "CurrentToggleState", None))
            return {
                "ok": True,
                "tier": "tier2_uia",
                "background": True,
                "pattern": "Toggle",
                "operation": op,
                "toggle_state": state,
            }
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op == "select":
        try:
            pat = _query_pattern(el, UIA_SELECTION_ITEM_PATTERN_ID, mod, "IUIAutomationSelectionItemPattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "SelectionItemPattern unavailable."}
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before Select."}
            pat.Select()
            return {"ok": True, "tier": "tier2_uia", "background": True, "pattern": "Select", "operation": op}
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op in ("expand", "collapse"):
        try:
            pat = _query_pattern(el, UIA_EXPAND_COLLAPSE_PATTERN_ID, mod, "IUIAutomationExpandCollapsePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "ExpandCollapsePattern unavailable."}
            cur_state = serialize_expand_collapse_state(getattr(pat, "CurrentExpandCollapseState", None))
            if cur_state == "leaf":
                return {
                    "ok": False,
                    "code": "UIA_PATTERN_UNSUPPORTED",
                    "operation": op,
                    "expand_collapse_state": "leaf",
                    "error": f"Cannot {op} a leaf element.",
                }
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": f"Cancelled before {op}."}
            if op == "expand":
                pat.Expand()
            else:
                pat.Collapse()
            new_state = serialize_expand_collapse_state(getattr(pat, "CurrentExpandCollapseState", None))
            return {
                "ok": True,
                "tier": "tier2_uia",
                "background": True,
                "pattern": "ExpandCollapse",
                "operation": op,
                "previous_state": cur_state,
                "expand_collapse_state": new_state,
            }
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op == "set_text":
        if value is None:
            return {"ok": False, "code": "INVALID_VALUE", "operation": op, "error": "set_text requires a non-null value."}
        try:
            pat = _query_pattern(el, UIA_VALUE_PATTERN_ID, mod, "IUIAutomationValuePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "error": "ValuePattern unavailable."}
            if bool(getattr(pat, "CurrentIsReadOnly", False)):
                return {
                    "ok": False,
                    "code": "UIA_VALUE_UNSUPPORTED",
                    "operation": op,
                    "readonly": True,
                    "error": "ValuePattern is read-only.",
                }
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before SetValue."}
            pat.SetValue(str(value))
            return {"ok": True, "tier": "tier2_uia", "background": True, "pattern": "ValuePattern", "operation": op}
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op in ("set_value", "increment", "decrement"):
        try:
            pat = _query_pattern(el, UIA_RANGE_VALUE_PATTERN_ID, mod, "IUIAutomationRangeValuePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "error": "RangeValuePattern unavailable."}
            if bool(getattr(pat, "CurrentIsReadOnly", False)):
                return {
                    "ok": False,
                    "code": "UIA_VALUE_UNSUPPORTED",
                    "operation": op,
                    "readonly": True,
                    "error": "RangeValuePattern is read-only.",
                }
            cur_min = _parse_finite_float(getattr(pat, "CurrentMinimum", None))
            cur_max = _parse_finite_float(getattr(pat, "CurrentMaximum", None))
            has_bounds = cur_min is not None and cur_max is not None and cur_max >= cur_min

            if op == "set_value":
                target_val = _parse_finite_float(value)
                if target_val is None:
                    return {
                        "ok": False,
                        "code": "INVALID_VALUE",
                        "operation": op,
                        "error": "set_value requires a finite numeric value.",
                    }
                if has_bounds and (target_val < cur_min or target_val > cur_max):
                    return {
                        "ok": False,
                        "code": "INVALID_VALUE",
                        "operation": op,
                        "min": cur_min,
                        "max": cur_max,
                        "error": f"Value {target_val} is outside [{cur_min}, {cur_max}].",
                    }
                if not _begin():
                    return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before RangeValue.SetValue."}
                pat.SetValue(target_val)
                return {
                    "ok": True,
                    "tier": "tier2_uia",
                    "background": True,
                    "pattern": "RangeValuePattern",
                    "operation": op,
                    "value": target_val,
                    "min": cur_min,
                    "max": cur_max,
                }

            step = _parse_finite_float(getattr(pat, "CurrentSmallChange", None))
            if step is None or step <= 0.0:
                return {
                    "ok": False,
                    "code": "UIA_INVALID_STEP",
                    "operation": op,
                    "small_change": getattr(pat, "CurrentSmallChange", None),
                    "error": "RangeValuePattern requires a positive finite SmallChange for increment/decrement.",
                }
            cur_val = _parse_finite_float(getattr(pat, "CurrentValue", None))
            if cur_val is None:
                return {
                    "ok": False,
                    "code": "UIA_ERROR",
                    "operation": op,
                    "error": "RangeValuePattern CurrentValue is not finite.",
                }
            next_val = cur_val + step if op == "increment" else cur_val - step
            if has_bounds:
                next_val = max(cur_min, min(cur_max, next_val))
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": f"Cancelled before {op}."}
            pat.SetValue(next_val)
            return {
                "ok": True,
                "tier": "tier2_uia",
                "background": True,
                "pattern": "RangeValuePattern",
                "operation": op,
                "previous_value": cur_val,
                "value": next_val,
                "step": step,
            }
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    if op in ("scroll_up", "scroll_down", "scroll_left", "scroll_right"):
        try:
            pat = _query_pattern(el, UIA_SCROLL_PATTERN_ID, mod, "IUIAutomationScrollPattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "ScrollPattern unavailable."}
            vertical = op in ("scroll_up", "scroll_down")
            cap_attr = "CurrentVerticallyScrollable" if vertical else "CurrentHorizontallyScrollable"
            if hasattr(pat, cap_attr) and getattr(pat, cap_attr) is False:
                return {
                    "ok": False,
                    "code": "UIA_PATTERN_UNSUPPORTED",
                    "operation": op,
                    "error": f"Element is not {'vertically' if vertical else 'horizontally'} scrollable.",
                }
            use_small = str(value or "").strip().lower() == "small"
            no_amt = getattr(mod, "ScrollAmount_NoAmount", SCROLL_AMOUNT_NO_AMOUNT)
            if op == "scroll_up":
                h_amt = no_amt
                v_amt = getattr(
                    mod,
                    "ScrollAmount_SmallDecrement" if use_small else "ScrollAmount_LargeDecrement",
                    SCROLL_AMOUNT_SMALL_DECREMENT if use_small else SCROLL_AMOUNT_LARGE_DECREMENT,
                )
            elif op == "scroll_down":
                h_amt = no_amt
                v_amt = getattr(
                    mod,
                    "ScrollAmount_SmallIncrement" if use_small else "ScrollAmount_LargeIncrement",
                    SCROLL_AMOUNT_SMALL_INCREMENT if use_small else SCROLL_AMOUNT_LARGE_INCREMENT,
                )
            elif op == "scroll_left":
                h_amt = getattr(
                    mod,
                    "ScrollAmount_SmallDecrement" if use_small else "ScrollAmount_LargeDecrement",
                    SCROLL_AMOUNT_SMALL_DECREMENT if use_small else SCROLL_AMOUNT_LARGE_DECREMENT,
                )
                v_amt = no_amt
            else:
                h_amt = getattr(
                    mod,
                    "ScrollAmount_SmallIncrement" if use_small else "ScrollAmount_LargeIncrement",
                    SCROLL_AMOUNT_SMALL_INCREMENT if use_small else SCROLL_AMOUNT_LARGE_INCREMENT,
                )
                v_amt = no_amt
            if not _begin():
                return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": f"Cancelled before {op}."}
            pat.Scroll(h_amt, v_amt)
            return {
                "ok": True,
                "tier": "tier2_uia",
                "background": True,
                "pattern": "ScrollPattern",
                "operation": op,
                "amount": "small" if use_small else "large",
            }
        except Exception as exc:
            _rollback()
            return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}

    # op == "focus": re-read live IsEnabled AND IsKeyboardFocusable immediately before SetFocus
    enabled_now = _read_live_bool_prop(el, UIA_IS_ENABLED_PROPERTY_ID, "CurrentIsEnabled")
    focusable_now = _read_live_bool_prop(el, UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID, "CurrentIsKeyboardFocusable")
    if enabled_now is not True or focusable_now is not True:
        return {
            "ok": False,
            "code": "UIA_NOT_FOCUSABLE",
            "operation": op,
            "enabled": enabled_now,
            "keyboard_focusable": focusable_now,
            "error": "Element is not currently enabled and keyboard-focusable.",
        }
    try:
        if not _begin():
            return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": "Cancelled before SetFocus."}
        el.SetFocus()
        return {
            "ok": True,
            "tier": "tier2_uia",
            "background": True,
            "pattern": "SetFocus",
            "operation": op,
            "enabled": True,
            "keyboard_focusable": True,
        }
    except Exception as exc:
        _rollback()
        return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}


def _execute_uia_pattern_sync(
    entry: dict[str, Any] | None,
    live_el: Any | None,
    target_text: str | None,
    target_hwnd: int,
    operation: str,
    value: Any,
    deadline: float | None,
    invoke_guard: _InvokeGuard | None,
    expected_process_generation: str | None,
    expected_runtime_id: str | tuple[int, ...] | list[int] | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _ensure_uia_client()
    el = live_el
    ref_label = str(entry.get("ref", "")) if entry is not None else ""

    if entry is not None:
        mismatch = _verify_ref_identity(
            entry,
            el,
            requested_hwnd=target_hwnd or None,
            expected_process_generation=expected_process_generation,
            expected_runtime_id=expected_runtime_id,
        )
        if mismatch is not None:
            return mismatch
        if el is None:
            return {
                "ok": False,
                "code": "STALE_STATE",
                "ref": ref_label,
                "error": f"Cached live UIA element missing for ref '{ref_label}'. Re-run snapshot.",
            }
    else:
        root = uia.ElementFromHandle(target_hwnd) if target_hwnd else uia.GetRootElement()
        if not root:
            return {"ok": False, "code": "UIA_NO_ROOT", "error": "Could not acquire UIA root element."}
        el = _uia_find_by_text(root, uia, mod, target_text or "", deadline=deadline)
        if el is None:
            return {"ok": False, "code": "UIA_NOT_FOUND", "error": f"UIA element '{target_text}' not found."}

    res = _execute_pattern_on_element(el, mod, operation, value=value, invoke_guard=invoke_guard)
    if ref_label and "ref" not in res:
        res["ref"] = ref_label
    if target_hwnd and "hwnd" not in res:
        res["hwnd"] = target_hwnd
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return res


def execute_uia_pattern(
    ref_or_target: str,
    operation: str,
    *,
    value: Any = None,
    title: str | None = None,
    hwnd: int | None = None,
    timeout_ms: int = 250,
    expected_process_generation: str | None = None,
    expected_runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> dict[str, Any]:
    """Execute a pattern-authorized UIA mutation on a cached ref (e1, ...) or element query."""
    op = str(operation or "").strip().lower()
    if op not in _SUPPORTED_PATTERN_OPS:
        return {
            "ok": False,
            "code": "INVALID_ACTION",
            "operation": op,
            "error": f"Unsupported UIA pattern operation '{operation}'.",
        }

    target_str = str(ref_or_target or "").strip()
    if not target_str:
        return {"ok": False, "code": "MISSING_TARGET", "error": "ref_or_target is required."}

    entry, live_el = UIA_REF_CACHE.get_with_element(target_str)
    is_ref_like = bool(_REF_TOKEN_RE.match(target_str))
    if entry is None and is_ref_like:
        return {
            "ok": False,
            "code": "REF_NOT_FOUND",
            "ref": target_str,
            "error": f"UIA ref '{target_str}' not found or expired. Run snapshot --mode tree first.",
        }

    if entry is not None:
        entry_hwnd = int(entry.get("hwnd") or 0)
        if hwnd and entry_hwnd and int(hwnd) != entry_hwnd:
            return {
                "ok": False,
                "code": "STALE_STATE",
                "ref": str(entry.get("ref", target_str)),
                "error": f"Cached ref '{target_str}' hwnd {entry_hwnd} does not match target hwnd {int(hwnd)}.",
            }
        target_hwnd = entry_hwnd or int(hwnd or 0)
        mismatch = _verify_ref_identity(
            entry,
            None,
            requested_hwnd=int(hwnd) if hwnd else None,
            expected_process_generation=expected_process_generation,
            expected_runtime_id=expected_runtime_id,
        )
        if mismatch is not None:
            return mismatch
    else:
        target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)

    if target_hwnd:
        uipi = check_uipi_access(target_hwnd)
        if not uipi["allowed"]:
            return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}

    soft_deadline = time.perf_counter() + max(0.02, (timeout_ms * 0.85) / 1000.0)
    invoke_guard = _InvokeGuard()
    return _run_with_deadline(
        _execute_uia_pattern_sync,
        entry,
        live_el,
        None if entry is not None else target_str,
        target_hwnd,
        op,
        value,
        soft_deadline,
        invoke_guard,
        expected_process_generation,
        expected_runtime_id,
        timeout_ms=timeout_ms,
        invoke_guard=invoke_guard,
    )


def _snapshot_uia_tree_sync(
    hwnd: int,
    max_elements: int = 80,
    max_depth: int = 8,
    interactive_only: bool = True,
    deadline: float | None = None,
    partial_state: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
    cache_generation: int | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if display_mapper is None:
        return {"ok": False, "code": "UIA_ERROR", "error": "display_mapper unavailable (numpy missing)."}
    # Hoist monitor enumeration and process identity lookup ONCE outside the node traversal loop
    monitors = display_mapper.list_monitors()
    win_pid = 0
    if hwnd and user32 is not None:
        try:
            pid_buf = DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
            win_pid = int(pid_buf.value)
        except Exception:
            win_pid = 0
    win_creation_time = get_process_creation_time(win_pid) if win_pid > 0 else 0
    win_process_generation = _hash_process_generation(hwnd, win_pid, win_creation_time)

    uia, mod = _ensure_uia_client()
    cache_req = _build_cache_request(uia, mod)
    root = _element_from_handle_cached(uia, hwnd, cache_req)
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "No UIA root."}

    true_cond = uia.CreateTrueCondition()
    scope_children = getattr(mod, "TreeScope_Children", 2)

    elements: list[dict[str, Any]] = []
    cache_records: list[tuple[dict[str, Any], Any]] = []
    queue: deque[tuple[Any, int]] = deque([(root, 0)])
    max_nodes = max(max_elements * 6, 320)
    visited = 0
    partial = False
    truncated = False

    def _is_expired() -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return True
        return deadline is not None and time.perf_counter() >= deadline

    while queue:
        if _is_expired():
            partial = True
            truncated = True
            break
        if len(elements) >= max_elements or visited >= max_nodes:
            truncated = True
            break

        node, depth = queue.popleft()
        if depth >= max_depth:
            truncated = True
            continue

        try:
            children = node.FindAllBuildCache(scope_children, true_cond, cache_req)
        except Exception:
            continue
        if not children:
            continue

        count = int(getattr(children, "Length", 0) or 0)
        for i in range(count):
            if _is_expired():
                partial = True
                truncated = True
                break
            if len(elements) >= max_elements or visited >= max_nodes:
                truncated = True
                break

            visited += 1
            try:
                cand = children.GetElement(i)
            except Exception:
                continue

            is_offscreen = _read_cached_bool_prop(cand, "CachedIsOffscreen", False)
            if is_offscreen:
                # Prune offscreen elements & subtrees immediately
                continue

            try:
                ctype = int(cand.CachedControlType)
            except Exception:
                continue

            bounds = _read_cached_bounds(cand, is_offscreen=False)
            name = _read_cached_str_prop(cand, "CachedName")
            automation_id = _read_cached_str_prop(cand, "CachedAutomationId")
            is_enabled = _read_cached_bool_prop(cand, "CachedIsEnabled", True)
            value = _read_cached_value(cand)

            role = INTERACTIVE_CONTROL_TYPES.get(ctype) if interactive_only else CONTROL_TYPE_NAMES.get(ctype, f"Control_{ctype}")
            should_collect = False
            if bounds is not None:
                if interactive_only:
                    should_collect = role is not None
                else:
                    should_collect = (ctype in INTERACTIVE_CONTROL_TYPES) or bool(name) or bool(value) or bool(automation_id)

            if should_collect and bounds is not None and len(elements) < max_elements:
                cx = (bounds[0] + bounds[2]) // 2
                cy = (bounds[1] + bounds[3]) // 2
                nx, ny, mon_idx = display_mapper.physical_to_norm(cx, cy, monitors=monitors)
                ref_id = f"e{len(elements) + 1}"
                rid = _read_cached_runtime_id(cand)
                rid_digest = _runtime_id_digest(rid)
                patterns = _read_cached_patterns(cand, is_enabled)
                elem_process_generation = _hash_process_generation(hwnd, win_pid, win_creation_time, rid)
                item: dict[str, Any] = {
                    "ref": ref_id,
                    "role": role or CONTROL_TYPE_NAMES.get(ctype, "Control"),
                    "name": name,
                    "norm_xy": [nx, ny],
                    "monitor": mon_idx,
                    "rect": list(bounds),
                    "enabled": is_enabled,
                    "patterns": patterns,
                }
                if automation_id:
                    item["automation_id"] = automation_id
                if value:
                    item["value"] = value[:200]
                if rid_digest:
                    item["runtime_id"] = rid_digest
                elements.append(item)

                cache_entry: dict[str, Any] = {
                    **item,
                    "hwnd": hwnd,
                    "pid": win_pid,
                    "control_type": ctype,
                    "center_phys": [cx, cy],
                    "runtime_id": rid,
                    "runtime_id_digest": rid_digest,
                    "process_generation": elem_process_generation,
                }
                cache_records.append((cache_entry, cand))
                if partial_state is not None:
                    partial_state["elements"] = list(elements)
                    partial_state["cache_records"] = list(cache_records)
                    partial_state["visited"] = visited
                    partial_state["pid"] = win_pid
                    partial_state["process_generation"] = win_process_generation

            # Decide whether to descend into this child's subtree
            if depth + 1 >= max_depth:
                truncated = True
                continue
            if ctype in _LEAF_NON_CONTAINER_TYPES:
                continue
            if bounds is None and (depth >= 1 or ctype not in _TRANSPARENT_CONTAINER_TYPES):
                # Prune zero-area containers
                continue
            queue.append((cand, depth + 1))

    if cache_records and (cancel_event is None or not cancel_event.is_set()):
        UIA_REF_CACHE.replace_snapshot(cache_records, generation=cache_generation)

    return {
        "ok": True,
        "tier": "tier2_uia",
        "mode": "tree",
        "hwnd": hwnd,
        "pid": win_pid,
        "process_generation": win_process_generation,
        "count": len(elements),
        "elements": elements,
        "partial": partial,
        "truncated": truncated,
        "visited": visited,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def snapshot_uia_tree(
    title: str | None = None,
    max_elements: int = 80,
    timeout_ms: int = DEFAULT_UIA_TRANSACTION_TIMEOUT_MS,
    hwnd: int | None = None,
    max_depth: int = 8,
    interactive_only: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if not target_hwnd:
        return {"ok": False, "code": "UIA_NO_WINDOW", "error": "No matching visible window for UIA tree snapshot."}

    # Give BFS cooperative deadline ~85% of budget so it returns cleanly with partial elements before hard cutoff
    soft_deadline = t0 + max(0.02, (timeout_ms * 0.85) / 1000.0)
    partial_state: dict[str, Any] = {"elements": [], "cache_records": [], "visited": 0}
    cancel_event = threading.Event()
    cache_generation = UIA_REF_CACHE.next_generation()

    def _rescue_partial() -> dict[str, Any] | None:
        cancel_event.set()
        elems = partial_state.get("elements") or []
        if not elems:
            return None
        recs = partial_state.get("cache_records") or []
        if recs:
            UIA_REF_CACHE.replace_snapshot(recs, generation=cache_generation)
        payload: dict[str, Any] = {
            "ok": True,
            "tier": "tier2_uia",
            "mode": "tree",
            "hwnd": target_hwnd,
            "count": len(elems),
            "elements": list(elems),
            "partial": True,
            "truncated": True,
            "visited": int(partial_state.get("visited", len(elems))),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if "pid" in partial_state:
            payload["pid"] = partial_state["pid"]
        if "process_generation" in partial_state:
            payload["process_generation"] = partial_state["process_generation"]
        return payload

    return _run_with_deadline(
        _snapshot_uia_tree_sync,
        target_hwnd,
        max_elements,
        max_depth,
        interactive_only,
        soft_deadline,
        partial_state,
        cancel_event,
        cache_generation,
        timeout_ms=timeout_ms,
        partial_rescue=_rescue_partial,
    )


def extract_uia(
    title: str | None = None,
    timeout_ms: int = 400,
    hwnd: int | None = None,
    max_elements: int = 150,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    soft_deadline = t0 + max(0.02, (timeout_ms * 0.85) / 1000.0)
    partial_state: dict[str, Any] = {"texts": []}

    def _rescue_partial() -> dict[str, Any] | None:
        texts = partial_state.get("texts") or []
        if not texts:
            return None
        return {
            "ok": True,
            "tier": "tier2_uia",
            "text": "\n".join(texts)[:16000],
            "count": len(texts),
            "partial": True,
            "truncated": True,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_with_deadline(
        _extract_uia_sync,
        target_hwnd,
        max_elements,
        8,
        soft_deadline,
        partial_state,
        timeout_ms=timeout_ms,
        partial_rescue=_rescue_partial,
    )
