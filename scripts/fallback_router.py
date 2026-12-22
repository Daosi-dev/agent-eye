"""Smart Capability Router facade re-exporting the modular `scripts.router` package.

Patchable OS/engine symbols are exposed at module scope so existing unittest
patches targeting `scripts.fallback_router.*` continue to work transparently.
"""

from __future__ import annotations

from scripts.router import (
    BROWSER_PROCESSES,
    CANVAS_APP_PREFIXES,
    GATE_TEXT_MARKERS,
    FallbackRouter,
    RouteCache,
    RouteStats,
    _call_with_supported_kwargs,
    classify_window,
    detect_human_gate,
)
from scripts.router.helpers import (
    _get_hud_info_path as get_hud_info_path,
    _list_monitors as list_monitors,
    _norm_to_physical as norm_to_physical,
    _read_hud_info as read_hud_info,
    _send_hud_event as send_hud_event,
    _start_hud_process as start_hud_process,
    _stop_hud_process as stop_hud_process,
    _tier1_browser as tier1_browser,
)
from scripts.win32_core import (
    check_uipi_access,
    find_windows,
    get_foreground_window,
    get_window_info,
)

__all__ = [
    "BROWSER_PROCESSES",
    "CANVAS_APP_PREFIXES",
    "GATE_TEXT_MARKERS",
    "FallbackRouter",
    "RouteCache",
    "RouteStats",
    "_call_with_supported_kwargs",
    "check_uipi_access",
    "classify_window",
    "detect_human_gate",
    "find_windows",
    "get_foreground_window",
    "get_hud_info_path",
    "get_window_info",
    "list_monitors",
    "norm_to_physical",
    "read_hud_info",
    "send_hud_event",
    "start_hud_process",
    "stop_hud_process",
    "tier1_browser",
]
