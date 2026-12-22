"""Compact declarative tool specs, JSON Schemas, and daemon mappers for MCP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

VALID_MODES = ("full", "lazy")
LAZY_CORE_TOOLS: tuple[str, ...] = ("doctor", "snapshot", "events", "recall_context")
DEFAULT_MAX_SEARCH_RESULTS, MIN_SEARCH_RESULTS, MAX_SEARCH_RESULTS = 3, 1, 10

MapperFn = Callable[[dict[str, Any]], tuple[str, dict[str, Any]]]
_UNSET: Any = object()


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for one MCP tool."""
    name: str
    summary: str
    description: str
    input_schema: dict[str, Any]
    mapper: MapperFn

    def to_mcp_dict(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


# Compact schema DSL (always produces additionalProperties: False)
def _f(typ: str | None, desc: str = "", *, enum: list[str] | None = None, default: Any = _UNSET, lo: int | float | None = None, hi: int | float | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {} if typ is None else {"type": typ}
    if enum is not None: out["enum"] = enum
    if lo is not None: out["minimum"] = lo
    if hi is not None: out["maximum"] = hi
    if default is not _UNSET: out["default"] = default
    if desc: out["description"] = desc
    out.update(extra)
    return out


_s = lambda d="", **kw: _f("string", d, **kw)
_i = lambda d="", **kw: _f("integer", d, **kw)
_n = lambda d="", **kw: _f("number", d, **kw)
_b = lambda d="", **kw: _f("boolean", d, **kw)
_a = lambda d="": _f(None, d)


def _obj(props: dict[str, Any], req: tuple[str, ...] = ()) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if req: schema["required"] = list(req)
    return schema


def _spec(name: str, summary: str, desc: str, props: dict[str, Any], req: tuple[str, ...] = (), mapper: MapperFn | None = None) -> ToolSpec:
    return ToolSpec(name, summary, desc, _obj(props, req), mapper or _passthrough(name))


_CDP = {"cdp_port": _i("Optional explicit browser CDP debugging port."), "cdp_url": _s("Optional explicit browser CDP HTTP or WebSocket URL.")}
_STATE = {"state_id": _s("Optional snapshot state_id for stale-state verification.")}
_IDEM = {"idempotency_key": _s("Optional caller-generated key for safe replay/deduplication.")}


def _pick(args: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: args[k] for k in keys if k in args and args[k] is not None}


def _passthrough(cmd: str) -> MapperFn:
    return lambda args: (cmd, {k: v for k, v in args.items() if v is not None})


def _route(tool: str, args: dict[str, Any], default: str, routes: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", default)).strip()
    if action not in routes:
        raise ValueError(f"Unsupported {tool} action: {action!r}")
    cmd, req, keys = routes[action]
    if tool == "file_ops" and action in ("copy", "move") and (not args.get("src") or not args.get("dst")):
        raise ValueError(f"Parameters 'src' and 'dst' are required when action='{action}'.")
    for k in req:
        if (k not in args or args[k] is None) if k == "content" else (not args.get(k)):
            raise ValueError(f"Parameter '{k}' is required when action='{action}'.")
    return cmd, _pick(args, keys)


def _map_press_keys(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action") or ("hotkey" if args.get("keys") and not args.get("key") else "press")).strip()
    if action == "press":
        if not args.get("key"): raise ValueError("Parameter 'key' is required when action='press'.")
        return "press", _pick(args, ("key", "title", "force", "idempotency_key"))
    if action == "hotkey":
        keys = args.get("keys") or args.get("key")
        if not keys: raise ValueError("Parameter 'keys' is required when action='hotkey'.")
        return "hotkey", {**_pick(args, ("title", "force", "idempotency_key")), "keys": str(keys)}
    raise ValueError(f"Unsupported press_keys action: {action!r}")


def _map_tabs(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action, payload = str(args.get("action", "list")).strip(), _pick(args, ("cdp_port", "cdp_url", "idempotency_key"))
    if action == "list": return "tabs", payload
    if action == "new": return "tabs", {**payload, "new": str(args.get("url") or args.get("target") or "about:blank")}
    if action == "switch":
        if args.get("target") is None: raise ValueError("Parameter 'target' is required when action='switch'.")
        return "tabs", {**payload, "switch": str(args["target"])}
    if action == "close": return "tabs", {**payload, "close": "" if args.get("target") is None else str(args["target"])}
    raise ValueError(f"Unsupported tabs action: {action!r}")


def _map_downloads(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "list")).strip()
    if action not in ("list", "status", "progress", "set_dir"): raise ValueError(f"Unsupported downloads action: {action!r}")
    if action == "set_dir" and not args.get("download_dir"): raise ValueError("Parameter 'download_dir' is required when action='set_dir'.")
    return "downloads", {**_pick(args, ("guid", "download_dir", "cdp_port", "cdp_url", "idempotency_key")), "action": action}


_ROUTES: dict[str, tuple[str, dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]]] = {
    "window_action": ("", {
        "launch": ("launch", ("target",), ("target", "args", "wait_title", "timeout_ms", "idempotency_key")),
        "focus": ("focus", (), ("title", "hwnd", "idempotency_key")),
        "close": ("close", (), ("title", "hwnd", "idempotency_key")),
    }),
    "browser_nav": ("navigate", {
        "open": ("open_browser", (), ("url", "browser", "port", "headless", "cdp_port", "cdp_url", "idempotency_key")),
        "navigate": ("navigate", ("url",), ("url", "wait_until", "timeout_ms", "cdp_port", "cdp_url", "idempotency_key")),
        "back": ("back", (), ("cdp_port", "cdp_url", "idempotency_key")),
        "forward": ("forward", (), ("cdp_port", "cdp_url", "idempotency_key")),
        "reload": ("reload", (), ("ignore_cache", "wait_until", "timeout_ms", "cdp_port", "cdp_url", "idempotency_key")),
    }),
    "terminal_run": ("run", {
        "run": ("terminal_run", ("command",), ("command", "cwd", "env", "shell", "timeout_s", "background", "idempotency_key")),
        "status": ("op_status", ("operation_id",), ("operation_id", "offset", "limit")),
        "list": ("op_list", (), ()),
        "cancel": ("op_cancel", ("operation_id",), ("operation_id", "idempotency_key")),
    }),
    "file_ops": ("", {
        "read": ("file_read", ("path",), ("path", "base_dir", "offset", "limit", "encoding")),
        "write": ("file_write", ("path", "content"), ("path", "content", "base_dir", "overwrite", "mkdirs", "encoding", "idempotency_key")),
        "copy": ("file_copy", (), ("src", "dst", "base_dir", "overwrite", "idempotency_key")),
        "move": ("file_move", (), ("src", "dst", "base_dir", "overwrite", "idempotency_key")),
        "list": ("file_list", (), ("path", "base_dir", "max_entries")),
    }),
    "events": ("events", {
        "events": ("events", (), ("after_seq", "limit", "cmd", "ok", "request_id")),
        "trace": ("trace", ("request_id",), ("request_id",)),
        "stats": ("stats", (), ()),
    }),
    "recall_context": ("recall", {
        "recall": ("recall_context", ("archive_id",), ("archive_id", "offset", "limit")),
        "list": ("list_archives", (), ()),
        "compact": ("compact", (), ("objective", "summary_file", "max_events", "idempotency_key")),
    }),
}
_rmap = lambda name: (lambda args: _route(name, args, *_ROUTES[name]))
_UIA_OPS = ["invoke", "press", "toggle", "select", "expand", "collapse", "set_text", "set_value",
            "increment", "decrement", "scroll_up", "scroll_down", "scroll_left", "scroll_right", "focus"]

CORE_TOOL_SPECS: tuple[ToolSpec, ...] = (
    _spec("doctor", "System diagnostics, monitors, browsers, OCR, UIA, and daemon health",
          "Inspect DPI scaling, monitors, installed browsers/CDP pool, OCR, UIA, and Warm Daemon latency.", {**_CDP}),
    _spec("windows", "List visible desktop windows and metadata",
          "List visible windows with title, process, category, HWND, and integrity metadata.",
          {"title": _s("Optional substring filter on window title."), "process": _s("Optional filter on executable/process name.")}),
    _spec("window_action", "Launch an app, focus/restore a window, or close a window",
          "Manage desktop windows: action='launch' starts an executable, 'focus' restores/activates a window, 'close' safely closes a non-protected window.",
          {"action": _s(enum=["launch", "focus", "close"]), "target": _s("Executable path or command name (for launch)."),
           "args": _s("Command-line arguments string (for launch)."), "wait_title": _s("Optional window title to wait for after launch."),
           "timeout_ms": _i("Timeout in milliseconds for wait_title.", lo=0),
           "title": _s("Target window title substring (for focus/close)."), "hwnd": _i("Target window HWND (for focus/close)."), **_IDEM},
          ("action",), _rmap("window_action")),
    _spec("snapshot", "Capture DOM refs, UIA tree, or Vision screenshot",
          "Capture structured browser DOM refs (dom), UIA tree (tree), Vision screenshot with outer ruler grid (vision), or smart auto snapshot.",
          {"mode": _s(enum=["auto", "dom", "tree", "vision"], default="vision"), "monitor": _i(lo=0, default=0),
           "window": _s("Optional window title filter."), "no_grid": _b("Disable the 1000x1000 Outer-Ruler grid on vision screenshots."),
           "save_raw": _b("Also save unannotated raw screenshot."), "include_cursor": _b("Composite the mouse cursor onto vision screenshots."),
           "max_elements": _i(lo=1, hi=1000, default=150), "max_depth": _i(lo=1, hi=32, default=8),
           "out": _s("Optional output file path for screenshot PNG."), **_CDP}),
    _spec("click", "Click, double-click, or right-click via ref, selector, text, or coords",
          "Click an element via smart capability routing (cached ref, CDP selector, UIA, OCR text, or Vision x/y coordinates).",
          {"ref": _s("Cached snapshot element ref (e.g. b1 or e1)."), "text": _s("Visible label or OCR text to locate and click."),
           "selector": _s("CSS selector for browser DOM click."), "title": _s("Target window title substring."),
           "x": _n("Normalized (0-1000) or pixel X coordinate."), "y": _n("Normalized (0-1000) or pixel Y coordinate."),
           "monitor": _i(lo=0, default=0), "button": _s(enum=["left", "right", "middle"], default="left"),
           "clicks": _i(lo=1, hi=3, default=1), "human": _b("Use human-like Bezier cursor kinematics."),
           "no_restore_cursor": _b(), "no_snapshot_on_fail": _b(), **_STATE, **_CDP, **_IDEM}),
    _spec("drag", "Bezier mouse drag from (x1, y1) to (x2, y2)",
          "Perform a single-stroke Bezier drag between two coordinates with optional verification.",
          {"x1": _n(), "y1": _n(), "x2": _n(), "y2": _n(), "monitor": _i(lo=0, default=0),
           "turbo": _b(), "human": _b(), "no_verify": _b(), **_IDEM}, ("x1", "y1", "x2", "y2")),
    _spec("type", "Type Unicode or Vietnamese text into focused or targeted input",
          "Input Unicode text cleanly (supports Vietnamese IME via clipboard or SendInput) optionally targeting a ref, selector, or window title.",
          {"text": _s(), "ref": _s(), "selector": _s(), "title": _s(), "human": _b(), "no_clipboard": _b(),
           "enter": _b("Press Enter after typing."), **_STATE, **_CDP, **_IDEM}, ("text",)),
    _spec("fill", "Clear and fill a form input or textarea",
          "Clear and fill an input/textarea via CDP (React/Vue/Angular compatible) or UIA element ref.",
          {"text": _s(), "ref": _s(), "selector": _s(), "title": _s(), "no_clear": _b(), "enter": _b(), **_STATE, **_CDP, **_IDEM}, ("text",)),
    _spec("select", "Select an option in a browser select dropdown",
          "Select an option inside a browser <select> element by option value or visible label.",
          {"ref": _s(), "selector": _s(), "value": _s(), "label": _s(), **_STATE, **_CDP, **_IDEM}),
    _spec("hover", "Hover pointer over an element or coordinates",
          "Move pointer to hover over a ref, CSS selector, or x/y coordinates.",
          {"ref": _s(), "selector": _s(), "x": _n(), "y": _n(), "monitor": _i(lo=0, default=0), "title": _s(), **_STATE, **_CDP}),
    _spec("press_keys", "Press a single key, key combo, or hardware scan-code hotkey",
          "Send keyboard keys: action='press' for Enter/Escape/Tab/Control+a, or action='hotkey' for hardware scan-code hotkey combinations.",
          {"action": _s(enum=["press", "hotkey"], default="press"),
           "key": _s("Key name or combo for press (e.g. Enter, Escape, Control+a)."),
           "keys": _s("Hotkey combo for hotkey (e.g. ctrl+shift+s)."),
           "title": _s("Optional target window title substring."),
           "force": _b("Allow overridden safety check when explicitly requested."), **_IDEM},
          mapper=_map_press_keys),
    _spec("scroll", "Scroll vertically or horizontally on desktop or browser element",
          "Scroll by delta dy/dx (or delta_y/delta_x) at coordinates or inside a targeted ref/selector.",
          {"dy": _i(), "dx": _i(), "delta_y": _i(), "delta_x": _i(), "x": _n(), "y": _n(),
           "monitor": _i(lo=0, default=0), "ref": _s(), "selector": _s(), "title": _s(), **_STATE, **_CDP}),
    _spec("extract", "Extract DOM text, UIA text, or WinRT OCR lines",
          "Read structured text from a browser DOM selector/ref, desktop UIA element, screen monitor via WinRT OCR, or an image file.",
          {"ref": _s(), "selector": _s(), "title": _s(), "monitor": _i(lo=0, default=0),
           "ocr": _b("Force WinRT OCR extraction."), "image": _s("Optional local image path for OCR extraction."), **_CDP}),
    _spec("uia_action", "Execute a pattern-authorized Windows UIA control action",
          "Invoke a semantic Windows UIAutomation control pattern (invoke, toggle, expand, collapse, set_text, set_value, increment, decrement, scroll_*, focus) with staleness verification.",
          {"ref": _s("Cached UIA element ref (e.g. e1) or target identifier."), "operation": _s(enum=_UIA_OPS),
           "value": _a("Text or numeric value for set_text / set_value."), "title": _s(), "hwnd": _i(), **_STATE, **_IDEM},
          ("ref", "operation")),
    _spec("browser_nav", "Open browser, navigate URL, go back/forward, or reload tab",
          "Control browser navigation via CDP: action='open', 'navigate', 'back', 'forward', or 'reload'.",
          {"action": _s(enum=["open", "navigate", "back", "forward", "reload"], default="navigate"),
           "url": _s("Destination URL (for open/navigate)."), "browser": _s(enum=["chrome", "edge", "brave", "auto"], default="auto"),
           "port": _i("CDP debugging port when launching browser (default 9222)."), "headless": _b(), "ignore_cache": _b(),
           "wait_until": _s(enum=["load", "domcontentloaded", "none"], default="load"),
           "timeout_ms": _i(lo=0, default=10000), **_CDP, **_IDEM},
          ("action",), _rmap("browser_nav")),
    _spec("tabs", "List, open, switch, or close browser tabs",
          "Manage browser tabs via CDP: action='list', 'new', 'switch', or 'close'.",
          {"action": _s(enum=["list", "new", "switch", "close"], default="list"),
           "url": _s("URL for new tab (default about:blank)."),
           "target": _s("Target tab ID, 0-based index, or title/URL query (for switch/close)."), **_CDP, **_IDEM},
          mapper=_map_tabs),
    _spec("downloads", "Track browser downloads, progress, status, and download directory",
          "Inspect CDP-tracked browser downloads: action='list', 'status', 'progress', or 'set_dir'.",
          {"action": _s(enum=["list", "status", "progress", "set_dir"], default="list"),
           "guid": _s("Optional download GUID for status/progress."),
           "download_dir": _s("Target download folder (required for action='set_dir')."), **_CDP, **_IDEM},
          mapper=_map_downloads),
    _spec("eval", "Evaluate JavaScript expression in the active browser tab",
          "Evaluate a JavaScript expression in the active browser tab via CDP Runtime.evaluate.",
          {"expr": _s("JavaScript expression to evaluate."), **_CDP, **_IDEM}, ("expr",),
          lambda args: ("eval", {"expr": str(args["expr"]), **_pick(args, ("cdp_port", "cdp_url", "idempotency_key"))})),
    _spec("browser_screenshot", "Capture background-safe browser PNG via CDP",
          "Capture the active browser viewport or full page as PNG via CDP Page.captureScreenshot without foregrounding the window.",
          {"out": _s("Optional output PNG path."), "full_page": _b(default=False), **_CDP}),
    _spec("terminal_run", "Run managed shell/process commands, inspect output, or cancel ops",
          "Execute commands with bounded output capture and process-tree cancellation: action='run', 'status' (paged stdout/stderr), 'list', or 'cancel'.",
          {"action": _s(enum=["run", "status", "list", "cancel"], default="run"),
           "command": _a("Command string or argv list (required for action='run')."), "cwd": _s(),
           "env": {"type": "object", "additionalProperties": {"type": "string"}},
           "shell": _b(default=False), "timeout_s": _n(lo=0), "background": _b(default=False),
           "operation_id": _s("Operation ID (for action='status' or 'cancel')."),
           "offset": _i(lo=0, default=0), "limit": _i(lo=1, hi=65536, default=6000), **_IDEM},
          mapper=_rmap("terminal_run")),
    _spec("file_ops", "Safe file read, write, copy, move, and directory listing",
          "Perform safe local file operations with traversal/symlink blocking and explicit overwrite protection: action='read', 'write', 'copy', 'move', or 'list'.",
          {"action": _s(enum=["read", "write", "copy", "move", "list"]),
           "path": _s("Target file or directory path (for read/write/list)."),
           "src": _s("Source path (for copy/move)."), "dst": _s("Destination path (for copy/move)."),
           "content": _s("Text content to write (for action='write')."), "base_dir": _s("Optional sandbox base directory."),
           "overwrite": _b("Explicit opt-in required to overwrite existing files.", default=False),
           "mkdirs": _b(default=False), "encoding": _s(default="utf-8"),
           "offset": _i(lo=0, default=0), "limit": _i(lo=1, hi=262144, default=65536),
           "max_entries": _i(lo=1, hi=2000, default=200), **_IDEM},
          ("action",), _rmap("file_ops")),
    _spec("batch", "Execute a multi-step action pipeline in a single RPC call",
          "Run an ordered array of action step objects in one daemon round-trip.",
          {"steps": {"type": "array", "items": {"type": "object"}, "description": "List of action step dicts."},
           "continue_on_error": _b(default=False), **_IDEM}, ("steps",)),
    _spec("events", "Query audit events, trace a request_id, or view audit stats",
          "Read the integrity-scoped local SQLite audit ledger: action='events' (paged), 'trace' (all events for a request_id), or 'stats'.",
          {"action": _s(enum=["events", "trace", "stats"], default="events"),
           "after_seq": _i(lo=0, default=0), "limit": _i(lo=1, hi=500, default=100),
           "cmd": _s("Optional command name filter."), "ok": _b("Optional filter by success status."),
           "request_id": _s("Request ID filter (required for action='trace').")},
          mapper=_rmap("events")),
    _spec("recall_context", "Recall archived context pages, list archives, or compact history",
          "Page through local compacted context archives (action='recall'), list archives ('list'), or build a 5-section handoff archive ('compact').",
          {"action": _s(enum=["recall", "list", "compact"], default="recall"),
           "archive_id": _s("Archive ID to recall (required for action='recall')."),
           "offset": _i(lo=0, default=0), "limit": _i(lo=1, hi=20000, default=6000),
           "objective": _s("Optional objective text for action='compact'."),
           "summary_file": _s("Optional UTF-8 summary file to embed when compacting."),
           "max_events": _i(lo=1, hi=5000, default=200), **_IDEM},
          mapper=_rmap("recall_context")),
)

SEARCH_TOOLS_SPEC = _spec(
    "search_tools", "Discover and unlock Agent-Eye tools by keyword",
    "Search all available Agent-Eye tools using local BM25 lexical ranking. Matched tools are revealed with full inputSchema and unlocked for subsequent tools/list and tools/call calls.",
    {"query": _s("Keywords describing the capability you need (e.g. 'click button', 'download progress', 'write file', 'run shell')."),
     "max_results": _i("Maximum number of matching tools to reveal (clamped 1-10).", lo=MIN_SEARCH_RESULTS, hi=MAX_SEARCH_RESULTS, default=DEFAULT_MAX_SEARCH_RESULTS)},
    ("query",), lambda args: ("search_tools", dict(args)),
)

_TOOL_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in CORE_TOOL_SPECS}


def get_tool_definitions(mode: str = "full") -> list[dict[str, Any]]:
    """Return initial MCP tool definitions for ``full`` or ``lazy`` mode."""
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}.")
    specs = CORE_TOOL_SPECS if mode == "full" else (SEARCH_TOOLS_SPEC, *(_TOOL_BY_NAME[n] for n in LAZY_CORE_TOOLS))
    return [spec.to_mcp_dict() for spec in specs]


def map_tool_to_daemon(tool_name: str, arguments: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """Map an MCP tool invocation to internal Agent-Eye daemon ``(cmd, args)``."""
    spec = _TOOL_BY_NAME.get(tool_name)
    if spec is None:
        raise KeyError(f"Unknown tool: {tool_name}")
    return spec.mapper(dict(arguments or {}))
