"""Modular Tier 1 CDP browser engine package."""

from .actions import (
    _match_tab, back, click_browser, close_tab, discover_browsers, fill, forward,
    hover, list_tabs, navigate, new_tab, open_browser, press_key, reload,
    screenshot_browser, scroll_browser, select_option, switch_tab, type_browser,
)
from .cdp_pool import (
    CDP_POOL, CDPClient, CDPSessionPool, CONTEXT_TRACKER, DEFAULT_CDP_PORTS,
    DOM_REF_TTL_S, DOWNLOAD_TRACKER, GATE_MARKERS, NEGATIVE_PROBE_TTL_S,
    PORT_PROBE_TIMEOUT_S, _collect_candidate_ports, _filter_page_targets,
    _parse_cdp_url, _probe_cdp_http, _probe_open_ports, check_page_gate,
    close_cdp_pool, find_cdp_endpoint, get_nav_generation, invalidate_cdp_cache,
    ws_connect,
)
from .dom import (
    DOM_REF_CACHE, DomRefCache, _js_query_helper, _resolve_ref_args,
    eval_js, extract_browser, resolve_dom_ref, snapshot_dom, wait_for,
)
from .extras import (
    BrowserContextTracker, DownloadTracker, cdp_clipboard_get, cdp_clipboard_set,
    close_browser_context, create_browser_context, download_progress,
    download_status, list_browser_contexts, list_downloads, set_download_dir,
)

__all__ = [
    "GATE_MARKERS", "DEFAULT_CDP_PORTS", "NEGATIVE_PROBE_TTL_S", "PORT_PROBE_TIMEOUT_S", "DOM_REF_TTL_S",
    "ws_connect", "discover_browsers", "invalidate_cdp_cache", "find_cdp_endpoint",
    "DownloadTracker", "BrowserContextTracker", "CDPClient", "CDPSessionPool", "DomRefCache",
    "CDP_POOL", "DOWNLOAD_TRACKER", "CONTEXT_TRACKER", "DOM_REF_CACHE",
    "close_cdp_pool", "resolve_dom_ref", "get_nav_generation", "check_page_gate",
    "snapshot_dom", "extract_browser", "eval_js", "wait_for",
    "open_browser", "navigate", "back", "forward", "reload",
    "list_tabs", "new_tab", "switch_tab", "close_tab",
    "click_browser", "fill", "type_browser", "hover", "select_option",
    "press_key", "scroll_browser", "screenshot_browser",
    "set_download_dir", "list_downloads", "download_status", "download_progress",
    "create_browser_context", "list_browser_contexts", "close_browser_context",
    "cdp_clipboard_get", "cdp_clipboard_set",
]
