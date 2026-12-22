"""Shared constants, facade-aware lookups, pure helpers, and RouteCache."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import sys
import time
from typing import Any, Callable

from scripts.win32_core import (
    check_uipi_access as _check_uipi_access,
    find_windows as _find_windows,
    get_foreground_window as _get_foreground_window,
    get_integrity_tag,
    get_window_info as _get_window_info,
)

try:
    from scripts.display_mapper import (
        list_monitors as _list_monitors,
        norm_to_physical as _norm_to_physical,
    )
except ImportError:
    _list_monitors = None  # type: ignore[assignment]
    _norm_to_physical = None  # type: ignore[assignment]

try:
    from scripts.engines import tier1_browser as _tier1_browser
except ImportError:
    _tier1_browser = None  # type: ignore[assignment]

try:
    from scripts.overlay_hud import (
        get_hud_info_path as _get_hud_info_path,
        read_hud_info as _read_hud_info,
        send_hud_event as _send_hud_event,
        start_hud_process as _start_hud_process,
        stop_hud_process as _stop_hud_process,
    )
except ImportError:
    _get_hud_info_path = None  # type: ignore[assignment]
    _read_hud_info = None  # type: ignore[assignment]
    _send_hud_event = None  # type: ignore[assignment]
    _start_hud_process = None  # type: ignore[assignment]
    _stop_hud_process = None  # type: ignore[assignment]

REQUEST_CONTROL_KEYS = frozenset(
    {
        "request_id",
        "policy",
        "approve_tools",
        "idempotency_key",
        "state_id",
        "include_cursor",
        "debug",
        "compact",
    }
)

BATCH_EARLY_STOP_CODES = frozenset(
    {
        "POLICY_DENIED",
        "HUMAN_HANDOFF_REQUIRED",
        "ELEVATION_REQUIRED",
        "STALE_STATE",
        "PROCESS_GENERATION_MISMATCH",
        "UNCERTAIN_ACTION",
        "USER_INTERRUPT",
    }
)

BROWSER_PROCESSES = frozenset({"chrome.exe", "msedge.exe", "brave.exe", "firefox.exe"})
CANVAS_APP_PREFIXES = (
    "capcut",
    "jianying",
    "godot",
    "blender",
    "obs64",
    "unity",
    "unreal",
    "photoshop",
    "premiere",
    "afterfx",
)
GATE_TEXT_MARKERS = (
    "verify you are human",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "are you a robot",
    "complete the security check",
)


def facade_attr(name: str, default: Any = None) -> Any:
    """Resolve `name` via `scripts.fallback_router` at call time so unittest patches apply."""
    mod = sys.modules.get("scripts.fallback_router")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


def check_uipi_access(hwnd: int) -> dict[str, Any]:
    return facade_attr("check_uipi_access", _check_uipi_access)(hwnd)


def find_windows(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return facade_attr("find_windows", _find_windows)(*args, **kwargs)


def get_foreground_window() -> int:
    return facade_attr("get_foreground_window", _get_foreground_window)()


def get_window_info(hwnd: int) -> dict[str, Any]:
    return facade_attr("get_window_info", _get_window_info)(hwnd)


def get_tier1_browser() -> Any:
    return facade_attr("tier1_browser", _tier1_browser)


def safe_list_monitors() -> list[dict[str, Any]]:
    fn = facade_attr("list_monitors", _list_monitors)
    return [] if fn is None else fn()


def get_norm_to_physical() -> Any:
    return facade_attr("norm_to_physical", _norm_to_physical)


def hud_funcs() -> tuple[Any, Any, Any, Any, Any]:
    return (
        facade_attr("get_hud_info_path", _get_hud_info_path),
        facade_attr("read_hud_info", _read_hud_info),
        facade_attr("send_hud_event", _send_hud_event),
        facade_attr("start_hud_process", _start_hud_process),
        facade_attr("stop_hud_process", _stop_hud_process),
    )


def classify_window(win_info: dict[str, Any]) -> str:
    """Classify window in <1ms so the router jumps straight to the optimal tier."""
    cls = str(win_info.get("class_name", ""))
    proc = str(win_info.get("process_name", "")).lower()
    if cls == "#32770":
        return "FILE_DIALOG"
    if proc in BROWSER_PROCESSES:
        return "BROWSER"
    if any(proc.startswith(p) for p in CANVAS_APP_PREFIXES):
        return "CANVAS_APP"
    return "DESKTOP_APP"


def detect_human_gate(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in GATE_TEXT_MARKERS)


def _call_with_supported_kwargs(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call `fn` passing only keyword arguments it accepts (safe across engine versions)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def is_browser_ref(ref: str | None) -> bool:
    return bool(ref and str(ref).strip().lower().startswith("b"))


def is_uia_ref(ref: str | None) -> bool:
    return bool(ref and str(ref).strip().lower().startswith("e"))


def browser_unavailable_error() -> dict[str, Any]:
    return {
        "ok": False,
        "code": "CDP_ERROR",
        "tier": "tier1_browser",
        "error": "Browser CDP engine is unavailable in this environment.",
    }


def ref_not_found_error(ref: str, *, hint: bool = True) -> dict[str, Any]:
    msg = f"UIA ref '{ref}' not found or expired."
    if hint:
        msg += " Run snapshot --mode tree first."
    return {"ok": False, "code": "REF_NOT_FOUND", "tier": "tier2_uia", "ref": str(ref), "error": msg}


def elevation_required_error(uipi: dict[str, Any], message: str) -> dict[str, Any]:
    return {"ok": False, "code": "ELEVATION_REQUIRED", "error": message, "uipi": uipi}


def normalize_integrity_tag(tag: str | None) -> str:
    raw = str(tag if tag is not None else get_integrity_tag()).strip().lower()
    return "high" if raw == "high" else "medium"


def elapsed_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 2)


def extract_clear_flag(args: dict[str, Any]) -> bool:
    return bool(args["clear"]) if "clear" in args else not bool(args.get("no_clear", False))


def poll_for_window(title_query: str, timeout_ms: int, interval: float = 0.05) -> dict[str, Any] | None:
    deadline = time.perf_counter() + (timeout_ms / 1000.0)
    while time.perf_counter() < deadline:
        found = find_windows(title_query=title_query, visible_only=True)
        if found:
            return found[0]
        time.sleep(interval)
    return None


@dataclass
class RouteStats:
    preferred_tier: str | None = None
    uia_failures: int = 0
    last_miss_ts: float = 0.0
    calls: int = 0
    avg_ms: float = 0.0


class RouteCache:
    """In-RAM capability cache that auto-promotes Tier 2.5 after consecutive UIA misses (TTL decay)."""

    def __init__(self, miss_ttl_s: float = 60.0) -> None:
        self._entries: dict[tuple[str, str], RouteStats] = {}
        self.miss_ttl_s = float(miss_ttl_s)

    def key(self, win_info: dict[str, Any]) -> tuple[str, str]:
        return (str(win_info.get("process_name", "")).lower(), str(win_info.get("class_name", "")))

    def get(self, win_info: dict[str, Any]) -> RouteStats:
        st = self._entries.get(self.key(win_info))
        if st is None:
            st = RouteStats()
            self._entries[self.key(win_info)] = st
            return st
        if (
            st.preferred_tier == "tier25_ocr"
            and st.uia_failures >= 2
            and st.last_miss_ts > 0.0
            and (time.monotonic() - st.last_miss_ts) > self.miss_ttl_s
        ):
            st.uia_failures = 0
            st.preferred_tier = None
        return st

    def record_uia_miss(self, win_info: dict[str, Any]) -> None:
        st = self.get(win_info)
        st.uia_failures += 1
        st.last_miss_ts = time.monotonic()
        if st.uia_failures >= 2:
            st.preferred_tier = "tier25_ocr"

    def record_success(self, win_info: dict[str, Any], tier: str, elapsed: float) -> None:
        st = self.get(win_info)
        st.calls += 1
        st.avg_ms = ((st.avg_ms * (st.calls - 1)) + elapsed) / st.calls
        if tier == "tier2_uia":
            st.uia_failures = 0
            st.last_miss_ts = 0.0
        st.preferred_tier = tier
