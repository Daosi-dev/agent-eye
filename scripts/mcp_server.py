"""Pure-stdlib JSON-RPC 2.0 MCP server over stdio for Agent-Eye v3.0.0.

Supports two tool-discovery modes:
- ``full`` (default): exposes all 24 core Agent-Eye tools upfront.
- ``lazy`` (NOCA-style deferred disclosure): exposes only ``search_tools`` plus
  essential read/recall tools initially, unlocking additional tools on demand
  via a local pure-stdlib Okapi BM25 lexical index.

Protocol framing supports standard MCP stdio NDJSON lines (2024-11-05 /
2025-03-26) and gracefully handles LSP-style ``Content-Length:`` headers.
All diagnostic logging goes strictly to ``stderr``; ``stdout`` carries only
JSON-RPC protocol frames.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import io
import json
import math
import re
import sys
from typing import Any, Callable, TextIO

SERVER_NAME = "agent-eye"
SERVER_VERSION = "3.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

VALID_MODES = ("full", "lazy")
VALID_POLICIES = ("auto", "strict")

LAZY_CORE_TOOLS: tuple[str, ...] = (
    "doctor",
    "snapshot",
    "events",
    "recall_context",
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_DEFAULT_MAX_SEARCH_RESULTS = 3
_MIN_SEARCH_RESULTS = 1
_MAX_SEARCH_RESULTS = 10

DispatchFn = Callable[[str, dict[str, Any]], dict[str, Any]]
MapperFn = Callable[[dict[str, Any]], tuple[str, dict[str, Any]]]


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for one MCP tool."""

    name: str
    summary: str
    description: str
    input_schema: dict[str, Any]
    mapper: MapperFn

    def to_mcp_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


def _log_err(message: str) -> None:
    try:
        sys.stderr.write(f"[agent-eye-mcp] {message}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _copy_present(args: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in keys:
        if key in args and args[key] is not None:
            out[key] = args[key]
    return out


def _schema(
    properties: dict[str, Any],
    *,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


def _cdp_props() -> dict[str, Any]:
    return {
        "cdp_port": {"type": "integer", "description": "Optional explicit browser CDP debugging port."},
        "cdp_url": {"type": "string", "description": "Optional explicit browser CDP HTTP or WebSocket URL."},
    }


def _state_id_prop() -> dict[str, Any]:
    return {
        "state_id": {"type": "string", "description": "Optional snapshot state_id for stale-state verification."},
    }


def _idempotency_prop() -> dict[str, Any]:
    return {
        "idempotency_key": {"type": "string", "description": "Optional caller-generated key for safe replay/deduplication."},
    }


def _passthrough_mapper(cmd: str) -> MapperFn:
    def _map(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return cmd, {k: v for k, v in args.items() if v is not None}

    return _map


def _map_window_action(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "")).strip()
    if action == "launch":
        if not args.get("target"):
            raise ValueError("Parameter 'target' is required when action='launch'.")
        return "launch", _copy_present(
            args,
            ("target", "args", "wait_title", "timeout_ms", "idempotency_key"),
        )
    if action == "focus":
        return "focus", _copy_present(args, ("title", "hwnd", "idempotency_key"))
    if action == "close":
        return "close", _copy_present(args, ("title", "hwnd", "idempotency_key"))
    raise ValueError(f"Unsupported window_action action: {action!r}")


def _map_press_keys(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action") or ("hotkey" if args.get("keys") and not args.get("key") else "press")).strip()
    if action == "press":
        if not args.get("key"):
            raise ValueError("Parameter 'key' is required when action='press'.")
        return "press", _copy_present(args, ("key", "title", "force", "idempotency_key"))
    if action == "hotkey":
        keys = args.get("keys") or args.get("key")
        if not keys:
            raise ValueError("Parameter 'keys' is required when action='hotkey'.")
        payload = _copy_present(args, ("title", "force", "idempotency_key"))
        payload["keys"] = str(keys)
        return "hotkey", payload
    raise ValueError(f"Unsupported press_keys action: {action!r}")


def _map_browser_nav(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "navigate")).strip()
    if action == "open":
        return "open_browser", _copy_present(
            args,
            ("url", "browser", "port", "headless", "cdp_port", "cdp_url", "idempotency_key"),
        )
    if action == "navigate":
        if not args.get("url"):
            raise ValueError("Parameter 'url' is required when action='navigate'.")
        return "navigate", _copy_present(
            args,
            ("url", "wait_until", "timeout_ms", "cdp_port", "cdp_url", "idempotency_key"),
        )
    if action == "back":
        return "back", _copy_present(args, ("cdp_port", "cdp_url", "idempotency_key"))
    if action == "forward":
        return "forward", _copy_present(args, ("cdp_port", "cdp_url", "idempotency_key"))
    if action == "reload":
        return "reload", _copy_present(
            args,
            ("ignore_cache", "wait_until", "timeout_ms", "cdp_port", "cdp_url", "idempotency_key"),
        )
    raise ValueError(f"Unsupported browser_nav action: {action!r}")


def _map_tabs(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "list")).strip()
    payload = _copy_present(args, ("cdp_port", "cdp_url", "idempotency_key"))
    if action == "list":
        return "tabs", payload
    if action == "new":
        payload["new"] = str(args.get("url") or args.get("target") or "about:blank")
        return "tabs", payload
    if action == "switch":
        if args.get("target") is None:
            raise ValueError("Parameter 'target' is required when action='switch'.")
        payload["switch"] = str(args["target"])
        return "tabs", payload
    if action == "close":
        payload["close"] = "" if args.get("target") is None else str(args["target"])
        return "tabs", payload
    raise ValueError(f"Unsupported tabs action: {action!r}")


def _map_downloads(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "list")).strip()
    if action not in ("list", "status", "progress", "set_dir"):
        raise ValueError(f"Unsupported downloads action: {action!r}")
    if action == "set_dir" and not args.get("download_dir"):
        raise ValueError("Parameter 'download_dir' is required when action='set_dir'.")
    payload = _copy_present(args, ("guid", "download_dir", "cdp_port", "cdp_url", "idempotency_key"))
    payload["action"] = action
    return "downloads", payload


def _map_terminal_run(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "run")).strip()
    if action == "run":
        if not args.get("command"):
            raise ValueError("Parameter 'command' is required when action='run'.")
        return "terminal_run", _copy_present(
            args,
            ("command", "cwd", "env", "shell", "timeout_s", "background", "idempotency_key"),
        )
    if action == "status":
        if not args.get("operation_id"):
            raise ValueError("Parameter 'operation_id' is required when action='status'.")
        return "op_status", _copy_present(args, ("operation_id", "offset", "limit"))
    if action == "list":
        return "op_list", {}
    if action == "cancel":
        if not args.get("operation_id"):
            raise ValueError("Parameter 'operation_id' is required when action='cancel'.")
        return "op_cancel", _copy_present(args, ("operation_id", "idempotency_key"))
    raise ValueError(f"Unsupported terminal_run action: {action!r}")


def _map_file_ops(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "")).strip()
    if action == "read":
        if not args.get("path"):
            raise ValueError("Parameter 'path' is required when action='read'.")
        return "file_read", _copy_present(args, ("path", "base_dir", "offset", "limit", "encoding"))
    if action == "write":
        if not args.get("path"):
            raise ValueError("Parameter 'path' is required when action='write'.")
        if "content" not in args or args["content"] is None:
            raise ValueError("Parameter 'content' is required when action='write'.")
        return "file_write", _copy_present(
            args,
            ("path", "content", "base_dir", "overwrite", "mkdirs", "encoding", "idempotency_key"),
        )
    if action == "copy":
        if not args.get("src") or not args.get("dst"):
            raise ValueError("Parameters 'src' and 'dst' are required when action='copy'.")
        return "file_copy", _copy_present(args, ("src", "dst", "base_dir", "overwrite", "idempotency_key"))
    if action == "move":
        if not args.get("src") or not args.get("dst"):
            raise ValueError("Parameters 'src' and 'dst' are required when action='move'.")
        return "file_move", _copy_present(args, ("src", "dst", "base_dir", "overwrite", "idempotency_key"))
    if action == "list":
        return "file_list", _copy_present(args, ("path", "base_dir", "max_entries"))
    raise ValueError(f"Unsupported file_ops action: {action!r}")


def _map_events(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "events")).strip()
    if action == "events":
        return "events", _copy_present(args, ("after_seq", "limit", "cmd", "ok", "request_id"))
    if action == "trace":
        if not args.get("request_id"):
            raise ValueError("Parameter 'request_id' is required when action='trace'.")
        return "trace", _copy_present(args, ("request_id",))
    if action == "stats":
        return "stats", {}
    raise ValueError(f"Unsupported events action: {action!r}")


def _map_recall_context(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(args.get("action", "recall")).strip()
    if action == "recall":
        if not args.get("archive_id"):
            raise ValueError("Parameter 'archive_id' is required when action='recall'.")
        return "recall_context", _copy_present(args, ("archive_id", "offset", "limit"))
    if action == "list":
        return "list_archives", {}
    if action == "compact":
        return "compact", _copy_present(args, ("objective", "summary_file", "max_events", "idempotency_key"))
    raise ValueError(f"Unsupported recall_context action: {action!r}")


CORE_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="doctor",
        summary="System diagnostics, monitors, browsers, OCR, UIA, and daemon health",
        description="Inspect DPI scaling, monitors, installed browsers/CDP pool, OCR, UIA, and Warm Daemon latency.",
        input_schema=_schema({**_cdp_props()}),
        mapper=_passthrough_mapper("doctor"),
    ),
    ToolSpec(
        name="windows",
        summary="List visible desktop windows and metadata",
        description="List visible windows with title, process, category, HWND, and integrity metadata.",
        input_schema=_schema(
            {
                "title": {"type": "string", "description": "Optional substring filter on window title."},
                "process": {"type": "string", "description": "Optional filter on executable/process name."},
            }
        ),
        mapper=_passthrough_mapper("windows"),
    ),
    ToolSpec(
        name="window_action",
        summary="Launch an app, focus/restore a window, or close a window",
        description="Manage desktop windows: action='launch' starts an executable, 'focus' restores/activates a window, 'close' safely closes a non-protected window.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["launch", "focus", "close"]},
                "target": {"type": "string", "description": "Executable path or command name (for launch)."},
                "args": {"type": "string", "description": "Command-line arguments string (for launch)."},
                "wait_title": {"type": "string", "description": "Optional window title to wait for after launch."},
                "timeout_ms": {"type": "integer", "minimum": 0, "description": "Timeout in milliseconds for wait_title."},
                "title": {"type": "string", "description": "Target window title substring (for focus/close)."},
                "hwnd": {"type": "integer", "description": "Target window HWND (for focus/close)."},
                **_idempotency_prop(),
            },
            required=("action",),
        ),
        mapper=_map_window_action,
    ),
    ToolSpec(
        name="snapshot",
        summary="Capture DOM refs, UIA tree, or Vision screenshot",
        description="Capture structured browser DOM refs (dom), UIA tree (tree), Vision screenshot with outer ruler grid (vision), or smart auto snapshot.",
        input_schema=_schema(
            {
                "mode": {"type": "string", "enum": ["auto", "dom", "tree", "vision"], "default": "vision"},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "window": {"type": "string", "description": "Optional window title filter."},
                "no_grid": {"type": "boolean", "description": "Disable the 1000x1000 Outer-Ruler grid on vision screenshots."},
                "save_raw": {"type": "boolean", "description": "Also save unannotated raw screenshot."},
                "include_cursor": {"type": "boolean", "description": "Composite the mouse cursor onto vision screenshots."},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 150},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": 32, "default": 8},
                "out": {"type": "string", "description": "Optional output file path for screenshot PNG."},
                **_cdp_props(),
            }
        ),
        mapper=_passthrough_mapper("snapshot"),
    ),
    ToolSpec(
        name="click",
        summary="Click, double-click, or right-click via ref, selector, text, or coords",
        description="Click an element via smart capability routing (cached ref, CDP selector, UIA, OCR text, or Vision x/y coordinates).",
        input_schema=_schema(
            {
                "ref": {"type": "string", "description": "Cached snapshot element ref (e.g. b1 or e1)."},
                "text": {"type": "string", "description": "Visible label or OCR text to locate and click."},
                "selector": {"type": "string", "description": "CSS selector for browser DOM click."},
                "title": {"type": "string", "description": "Target window title substring."},
                "x": {"type": "number", "description": "Normalized (0-1000) or pixel X coordinate."},
                "y": {"type": "number", "description": "Normalized (0-1000) or pixel Y coordinate."},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "clicks": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
                "human": {"type": "boolean", "description": "Use human-like Bezier cursor kinematics."},
                "no_restore_cursor": {"type": "boolean"},
                "no_snapshot_on_fail": {"type": "boolean"},
                **_state_id_prop(),
                **_cdp_props(),
                **_idempotency_prop(),
            }
        ),
        mapper=_passthrough_mapper("click"),
    ),
    ToolSpec(
        name="drag",
        summary="Bezier mouse drag from (x1, y1) to (x2, y2)",
        description="Perform a single-stroke Bezier drag between two coordinates with optional verification.",
        input_schema=_schema(
            {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "turbo": {"type": "boolean"},
                "human": {"type": "boolean"},
                "no_verify": {"type": "boolean"},
                **_idempotency_prop(),
            },
            required=("x1", "y1", "x2", "y2"),
        ),
        mapper=_passthrough_mapper("drag"),
    ),
    ToolSpec(
        name="type",
        summary="Type Unicode or Vietnamese text into focused or targeted input",
        description="Input Unicode text cleanly (supports Vietnamese IME via clipboard or SendInput) optionally targeting a ref, selector, or window title.",
        input_schema=_schema(
            {
                "text": {"type": "string"},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "title": {"type": "string"},
                "human": {"type": "boolean"},
                "no_clipboard": {"type": "boolean"},
                "enter": {"type": "boolean", "description": "Press Enter after typing."},
                **_state_id_prop(),
                **_cdp_props(),
                **_idempotency_prop(),
            },
            required=("text",),
        ),
        mapper=_passthrough_mapper("type"),
    ),
    ToolSpec(
        name="fill",
        summary="Clear and fill a form input or textarea",
        description="Clear and fill an input/textarea via CDP (React/Vue/Angular compatible) or UIA element ref.",
        input_schema=_schema(
            {
                "text": {"type": "string"},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "title": {"type": "string"},
                "no_clear": {"type": "boolean"},
                "enter": {"type": "boolean"},
                **_state_id_prop(),
                **_cdp_props(),
                **_idempotency_prop(),
            },
            required=("text",),
        ),
        mapper=_passthrough_mapper("fill"),
    ),
    ToolSpec(
        name="select",
        summary="Select an option in a browser select dropdown",
        description="Select an option inside a browser <select> element by option value or visible label.",
        input_schema=_schema(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "value": {"type": "string"},
                "label": {"type": "string"},
                **_state_id_prop(),
                **_cdp_props(),
                **_idempotency_prop(),
            }
        ),
        mapper=_passthrough_mapper("select"),
    ),
    ToolSpec(
        name="hover",
        summary="Hover pointer over an element or coordinates",
        description="Move pointer to hover over a ref, CSS selector, or x/y coordinates.",
        input_schema=_schema(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "title": {"type": "string"},
                **_state_id_prop(),
                **_cdp_props(),
            }
        ),
        mapper=_passthrough_mapper("hover"),
    ),
    ToolSpec(
        name="press_keys",
        summary="Press a single key, key combo, or hardware scan-code hotkey",
        description="Send keyboard keys: action='press' for Enter/Escape/Tab/Control+a, or action='hotkey' for hardware scan-code hotkey combinations.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["press", "hotkey"], "default": "press"},
                "key": {"type": "string", "description": "Key name or combo for press (e.g. Enter, Escape, Control+a)."},
                "keys": {"type": "string", "description": "Hotkey combo for hotkey (e.g. ctrl+shift+s)."},
                "title": {"type": "string", "description": "Optional target window title substring."},
                "force": {"type": "boolean", "description": "Allow overridden safety check when explicitly requested."},
                **_idempotency_prop(),
            }
        ),
        mapper=_map_press_keys,
    ),
    ToolSpec(
        name="scroll",
        summary="Scroll vertically or horizontally on desktop or browser element",
        description="Scroll by delta dy/dx (or delta_y/delta_x) at coordinates or inside a targeted ref/selector.",
        input_schema=_schema(
            {
                "dy": {"type": "integer"},
                "dx": {"type": "integer"},
                "delta_y": {"type": "integer"},
                "delta_x": {"type": "integer"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "title": {"type": "string"},
                **_state_id_prop(),
                **_cdp_props(),
            }
        ),
        mapper=_passthrough_mapper("scroll"),
    ),
    ToolSpec(
        name="extract",
        summary="Extract DOM text, UIA text, or WinRT OCR lines",
        description="Read structured text from a browser DOM selector/ref, desktop UIA element, screen monitor via WinRT OCR, or an image file.",
        input_schema=_schema(
            {
                "ref": {"type": "string"},
                "selector": {"type": "string"},
                "title": {"type": "string"},
                "monitor": {"type": "integer", "minimum": 0, "default": 0},
                "ocr": {"type": "boolean", "description": "Force WinRT OCR extraction."},
                "image": {"type": "string", "description": "Optional local image path for OCR extraction."},
                **_cdp_props(),
            }
        ),
        mapper=_passthrough_mapper("extract"),
    ),
    ToolSpec(
        name="uia_action",
        summary="Execute a pattern-authorized Windows UIA control action",
        description="Invoke a semantic Windows UIAutomation control pattern (invoke, toggle, expand, collapse, set_text, set_value, increment, decrement, scroll_*, focus) with staleness verification.",
        input_schema=_schema(
            {
                "ref": {"type": "string", "description": "Cached UIA element ref (e.g. e1) or target identifier."},
                "operation": {
                    "type": "string",
                    "enum": [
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
                    ],
                },
                "value": {"description": "Text or numeric value for set_text / set_value."},
                "title": {"type": "string"},
                "hwnd": {"type": "integer"},
                **_state_id_prop(),
                **_idempotency_prop(),
            },
            required=("ref", "operation"),
        ),
        mapper=_passthrough_mapper("uia_action"),
    ),
    ToolSpec(
        name="browser_nav",
        summary="Open browser, navigate URL, go back/forward, or reload tab",
        description="Control browser navigation via CDP: action='open', 'navigate', 'back', 'forward', or 'reload'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["open", "navigate", "back", "forward", "reload"], "default": "navigate"},
                "url": {"type": "string", "description": "Destination URL (for open/navigate)."},
                "browser": {"type": "string", "enum": ["chrome", "edge", "brave", "auto"], "default": "auto"},
                "port": {"type": "integer", "description": "CDP debugging port when launching browser (default 9222)."},
                "headless": {"type": "boolean"},
                "ignore_cache": {"type": "boolean"},
                "wait_until": {"type": "string", "enum": ["load", "domcontentloaded", "none"], "default": "load"},
                "timeout_ms": {"type": "integer", "minimum": 0, "default": 10000},
                **_cdp_props(),
                **_idempotency_prop(),
            },
            required=("action",),
        ),
        mapper=_map_browser_nav,
    ),
    ToolSpec(
        name="tabs",
        summary="List, open, switch, or close browser tabs",
        description="Manage browser tabs via CDP: action='list', 'new', 'switch', or 'close'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["list", "new", "switch", "close"], "default": "list"},
                "url": {"type": "string", "description": "URL for new tab (default about:blank)."},
                "target": {"type": "string", "description": "Target tab ID, 0-based index, or title/URL query (for switch/close)."},
                **_cdp_props(),
                **_idempotency_prop(),
            }
        ),
        mapper=_map_tabs,
    ),
    ToolSpec(
        name="downloads",
        summary="Track browser downloads, progress, status, and download directory",
        description="Inspect CDP-tracked browser downloads: action='list', 'status', 'progress', or 'set_dir'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["list", "status", "progress", "set_dir"], "default": "list"},
                "guid": {"type": "string", "description": "Optional download GUID for status/progress."},
                "download_dir": {"type": "string", "description": "Target download folder (required for action='set_dir')."},
                **_cdp_props(),
                **_idempotency_prop(),
            }
        ),
        mapper=_map_downloads,
    ),
    ToolSpec(
        name="eval",
        summary="Evaluate JavaScript expression in the active browser tab",
        description="Evaluate a JavaScript expression in the active browser tab via CDP Runtime.evaluate.",
        input_schema=_schema(
            {
                "expr": {"type": "string", "description": "JavaScript expression to evaluate."},
                **_cdp_props(),
                **_idempotency_prop(),
            },
            required=("expr",),
        ),
        mapper=lambda args: (
            "eval",
            {
                "expr": str(args["expr"]),
                **_copy_present(args, ("cdp_port", "cdp_url", "idempotency_key")),
            },
        ),
    ),
    ToolSpec(
        name="browser_screenshot",
        summary="Capture background-safe browser PNG via CDP",
        description="Capture the active browser viewport or full page as PNG via CDP Page.captureScreenshot without foregrounding the window.",
        input_schema=_schema(
            {
                "out": {"type": "string", "description": "Optional output PNG path."},
                "full_page": {"type": "boolean", "default": False},
                **_cdp_props(),
            }
        ),
        mapper=_passthrough_mapper("browser_screenshot"),
    ),
    ToolSpec(
        name="terminal_run",
        summary="Run managed shell/process commands, inspect output, or cancel ops",
        description="Execute commands with bounded output capture and process-tree cancellation: action='run', 'status' (paged stdout/stderr), 'list', or 'cancel'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["run", "status", "list", "cancel"], "default": "run"},
                "command": {"description": "Command string or argv list (required for action='run')."},
                "cwd": {"type": "string"},
                "env": {"type": "object", "additionalProperties": {"type": "string"}},
                "shell": {"type": "boolean", "default": False},
                "timeout_s": {"type": "number", "minimum": 0},
                "background": {"type": "boolean", "default": False},
                "operation_id": {"type": "string", "description": "Operation ID (for action='status' or 'cancel')."},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 65536, "default": 6000},
                **_idempotency_prop(),
            }
        ),
        mapper=_map_terminal_run,
    ),
    ToolSpec(
        name="file_ops",
        summary="Safe file read, write, copy, move, and directory listing",
        description="Perform safe local file operations with traversal/symlink blocking and explicit overwrite protection: action='read', 'write', 'copy', 'move', or 'list'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["read", "write", "copy", "move", "list"]},
                "path": {"type": "string", "description": "Target file or directory path (for read/write/list)."},
                "src": {"type": "string", "description": "Source path (for copy/move)."},
                "dst": {"type": "string", "description": "Destination path (for copy/move)."},
                "content": {"type": "string", "description": "Text content to write (for action='write')."},
                "base_dir": {"type": "string", "description": "Optional sandbox base directory."},
                "overwrite": {"type": "boolean", "default": False, "description": "Explicit opt-in required to overwrite existing files."},
                "mkdirs": {"type": "boolean", "default": False},
                "encoding": {"type": "string", "default": "utf-8"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 262144, "default": 65536},
                "max_entries": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 200},
                **_idempotency_prop(),
            },
            required=("action",),
        ),
        mapper=_map_file_ops,
    ),
    ToolSpec(
        name="batch",
        summary="Execute a multi-step action pipeline in a single RPC call",
        description="Run an ordered array of action step objects in one daemon round-trip.",
        input_schema=_schema(
            {
                "steps": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of action step dicts.",
                },
                "continue_on_error": {"type": "boolean", "default": False},
                **_idempotency_prop(),
            },
            required=("steps",),
        ),
        mapper=_passthrough_mapper("batch"),
    ),
    ToolSpec(
        name="events",
        summary="Query audit events, trace a request_id, or view audit stats",
        description="Read the integrity-scoped local SQLite audit ledger: action='events' (paged), 'trace' (all events for a request_id), or 'stats'.",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["events", "trace", "stats"], "default": "events"},
                "after_seq": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                "cmd": {"type": "string", "description": "Optional command name filter."},
                "ok": {"type": "boolean", "description": "Optional filter by success status."},
                "request_id": {"type": "string", "description": "Request ID filter (required for action='trace')."},
            }
        ),
        mapper=_map_events,
    ),
    ToolSpec(
        name="recall_context",
        summary="Recall archived context pages, list archives, or compact history",
        description="Page through local compacted context archives (action='recall'), list archives ('list'), or build a 5-section handoff archive ('compact').",
        input_schema=_schema(
            {
                "action": {"type": "string", "enum": ["recall", "list", "compact"], "default": "recall"},
                "archive_id": {"type": "string", "description": "Archive ID to recall (required for action='recall')."},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20000, "default": 6000},
                "objective": {"type": "string", "description": "Optional objective text for action='compact'."},
                "summary_file": {"type": "string", "description": "Optional UTF-8 summary file to embed when compacting."},
                "max_events": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 200},
                **_idempotency_prop(),
            }
        ),
        mapper=_map_recall_context,
    ),
)

SEARCH_TOOLS_SPEC = ToolSpec(
    name="search_tools",
    summary="Discover and unlock Agent-Eye tools by keyword",
    description="Search all available Agent-Eye tools using local BM25 lexical ranking. Matched tools are revealed with full inputSchema and unlocked for subsequent tools/list and tools/call calls.",
    input_schema=_schema(
        {
            "query": {"type": "string", "description": "Keywords describing the capability you need (e.g. 'click button', 'download progress', 'write file', 'run shell')."},
            "max_results": {
                "type": "integer",
                "minimum": _MIN_SEARCH_RESULTS,
                "maximum": _MAX_SEARCH_RESULTS,
                "default": _DEFAULT_MAX_SEARCH_RESULTS,
                "description": "Maximum number of matching tools to reveal (clamped 1-10).",
            },
        },
        required=("query",),
    ),
    mapper=lambda args: ("search_tools", dict(args)),
)

_TOOL_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in CORE_TOOL_SPECS}


def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    expanded = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", str(text))
    return [tok.lower() for tok in _TOKEN_RE.findall(expanded)]


def _extract_schema_text(schema: dict[str, Any]) -> str:
    parts: list[str] = []
    props = schema.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_def in props.items():
            parts.append(str(prop_name))
            if isinstance(prop_def, dict):
                desc = prop_def.get("description")
                if desc:
                    parts.append(str(desc))
                enum_vals = prop_def.get("enum")
                if isinstance(enum_vals, list):
                    parts.extend(str(v) for v in enum_vals)
    return " ".join(parts)


class _BM25Index:
    """Pure-stdlib Okapi BM25 lexical index over Agent-Eye tool specs."""

    def __init__(self, tools: tuple[ToolSpec, ...], *, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = float(k1)
        self._b = float(b)
        self._tools = list(tools)
        self._doc_freqs: list[dict[str, int]] = []
        self._doc_lens: list[int] = []
        self._df: dict[str, int] = {}

        for spec in self._tools:
            # Weight name/summary higher than description and schema tokens.
            name_toks = _tokenize(spec.name)
            summary_toks = _tokenize(spec.summary)
            desc_toks = _tokenize(spec.description)
            schema_toks = _tokenize(_extract_schema_text(spec.input_schema))
            tokens = (name_toks * 3) + (summary_toks * 2) + desc_toks + schema_toks

            tf: dict[str, int] = {}
            for tok in tokens:
                tf[tok] = tf.get(tok, 0) + 1
            for tok in tf:
                self._df[tok] = self._df.get(tok, 0) + 1
            self._doc_freqs.append(tf)
            self._doc_lens.append(len(tokens))

        self._n_docs = len(self._tools)
        total_len = sum(self._doc_lens)
        self._avgdl = max(total_len / self._n_docs, 1.0) if self._n_docs else 1.0

    def search(self, query: str, max_results: int = _DEFAULT_MAX_SEARCH_RESULTS) -> list[tuple[ToolSpec, float]]:
        q_tokens = _tokenize(query)
        if not q_tokens or self._n_docs == 0:
            return []

        limit = max(_MIN_SEARCH_RESULTS, min(_MAX_SEARCH_RESULTS, int(max_results)))
        unique_q = list(dict.fromkeys(q_tokens))
        scored: list[tuple[float, int, ToolSpec]] = []

        for idx, spec in enumerate(self._tools):
            tf = self._doc_freqs[idx]
            dl = self._doc_lens[idx]
            score = 0.0
            for term in unique_q:
                freq = tf.get(term, 0)
                if freq <= 0:
                    continue
                df = self._df.get(term, 0)
                idf = math.log((self._n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = freq + self._k1 * (1.0 - self._b + self._b * (dl / self._avgdl))
                score += idf * ((freq * (self._k1 + 1.0)) / max(denom, 1e-9))
            if score > 0.0:
                scored.append((score, -idx, spec))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [(spec, round(score, 4)) for score, _, spec in scored[:limit]]


_GLOBAL_BM25 = _BM25Index(CORE_TOOL_SPECS)


def get_tool_definitions(mode: str = "full") -> list[dict[str, Any]]:
    """Return initial MCP tool definitions for ``full`` or ``lazy`` mode."""
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}.")
    if mode == "full":
        return [spec.to_mcp_dict() for spec in CORE_TOOL_SPECS]
    initial = [SEARCH_TOOLS_SPEC] + [_TOOL_BY_NAME[name] for name in LAZY_CORE_TOOLS]
    return [spec.to_mcp_dict() for spec in initial]


def map_tool_to_daemon(tool_name: str, arguments: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """Map an MCP tool invocation to internal Agent-Eye daemon ``(cmd, args)``."""
    spec = _TOOL_BY_NAME.get(tool_name)
    if spec is None:
        raise KeyError(f"Unknown tool: {tool_name}")
    return spec.mapper(dict(arguments or {}))


def _default_dispatch(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
    """Lazily call ``scripts.cli._send_rpc_with_autostart`` with zero import side effects."""
    try:
        from scripts.cli import _send_rpc_with_autostart
    except ImportError:
        try:
            from cli import _send_rpc_with_autostart  # type: ignore[import-not-found]
        except Exception as exc:
            return {
                "ok": False,
                "error": {
                    "code": "DAEMON_UNAVAILABLE",
                    "message": f"Failed to import scripts.cli._send_rpc_with_autostart: {exc}",
                    "retryable": True,
                    "uncertain": False,
                },
            }
    try:
        resp = _send_rpc_with_autostart(cmd, args)
    except Exception as exc:
        return {
            "ok": False,
            "error": {
                "code": "RPC_ERROR",
                "message": str(exc),
                "retryable": True,
                "uncertain": True,
            },
        }
    if not isinstance(resp, dict):
        return {
            "ok": False,
            "error": {
                "code": "INVALID_DAEMON_RESPONSE",
                "message": f"Expected dict response from daemon, got {type(resp).__name__}.",
                "retryable": False,
                "uncertain": True,
            },
        }
    return resp


def _jsonrpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def _mcp_tool_response(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
        "isError": not bool(result.get("ok", False)),
    }


def _validate_required(spec: ToolSpec, arguments: dict[str, Any]) -> str | None:
    required = spec.input_schema.get("required")
    if not isinstance(required, list):
        return None
    for key in required:
        if key not in arguments or arguments[key] is None:
            return f"Missing required argument '{key}' for tool '{spec.name}'."
    return None


class MCPServer:
    """Stateful JSON-RPC 2.0 MCP server session handler."""

    def __init__(
        self,
        *,
        mode: str = "full",
        policy: str = "auto",
        approve_tools: bool = False,
        dispatch_fn: DispatchFn | None = None,
    ) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}.")
        if policy not in VALID_POLICIES:
            raise ValueError(f"Invalid policy {policy!r}; expected one of {VALID_POLICIES}.")
        self.mode = mode
        self.policy = policy
        self.approve_tools = bool(approve_tools)
        self._dispatch_fn: DispatchFn = dispatch_fn if dispatch_fn is not None else _default_dispatch
        self._revealed: set[str] = (
            set(LAZY_CORE_TOOLS) if mode == "lazy" else set(_TOOL_BY_NAME.keys())
        )
        self._shutdown_requested = False

    @property
    def revealed_tools(self) -> list[str]:
        return [spec.name for spec in CORE_TOOL_SPECS if spec.name in self._revealed]

    def _list_tools(self) -> list[dict[str, Any]]:
        if self.mode == "full":
            return [spec.to_mcp_dict() for spec in CORE_TOOL_SPECS]
        out = [SEARCH_TOOLS_SPEC.to_mcp_dict()]
        for spec in CORE_TOOL_SPECS:
            if spec.name in self._revealed:
                out.append(spec.to_mcp_dict())
        return out

    def _handle_search_tools(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return {
                "ok": False,
                "error": {
                    "code": "INVALID_QUERY",
                    "message": "Parameter 'query' must be a non-empty string.",
                    "retryable": False,
                    "uncertain": False,
                },
            }

        raw_max = arguments.get("max_results", _DEFAULT_MAX_SEARCH_RESULTS)
        try:
            max_results = max(_MIN_SEARCH_RESULTS, min(_MAX_SEARCH_RESULTS, int(raw_max)))
        except (TypeError, ValueError):
            return {
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "Parameter 'max_results' must be an integer between 1 and 10.",
                    "retryable": False,
                    "uncertain": False,
                },
            }

        hits = _GLOBAL_BM25.search(query, max_results=max_results)
        newly_revealed: list[str] = []
        matches: list[dict[str, Any]] = []
        for spec, score in hits:
            if spec.name not in self._revealed:
                self._revealed.add(spec.name)
                newly_revealed.append(spec.name)
            matches.append(
                {
                    "name": spec.name,
                    "score": score,
                    "summary": spec.summary,
                    "description": spec.description,
                    "inputSchema": spec.input_schema,
                }
            )

        payload: dict[str, Any] = {
            "ok": True,
            "query": query,
            "matches": matches,
            "newly_revealed": newly_revealed,
            "revealed_tools": self.revealed_tools,
        }
        if not matches:
            payload["note"] = (
                "No tools matched query. Try keywords such as: window, click, drag, type, "
                "fill, select, scroll, ocr, uia, browser, tabs, download, eval, terminal, file, batch, events, recall."
            )
        return payload

    def handle_message(self, msg: Any) -> tuple[dict[str, Any] | None, bool]:
        """Process one decoded JSON-RPC message.

        Returns ``(response_or_none, should_exit)``.
        """
        if not isinstance(msg, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Request must be a JSON object."), False

        msg_id = msg.get("id")
        is_notification = "id" not in msg

        if msg.get("jsonrpc") != "2.0":
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_REQUEST, "Missing or invalid 'jsonrpc' field (must be '2.0')."), False

        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_REQUEST, "Missing or invalid 'method' field."), False

        params = msg.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if is_notification:
                return None, False
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "Field 'params' must be an object."), False

        # Notifications do not produce responses.
        if method in ("notifications/initialized", "initialized"):
            return None, False
        if method in ("exit", "notifications/exit"):
            return None, True
        if method.startswith("notifications/"):
            return None, False

        if method == "initialize":
            client_version = params.get("protocolVersion")
            negotiated = (
                client_version
                if isinstance(client_version, str) and client_version in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            result = {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
            return (None if is_notification else _jsonrpc_result(msg_id, result)), False

        if method == "ping":
            return (None if is_notification else _jsonrpc_result(msg_id, {})), False

        if method == "shutdown":
            self._shutdown_requested = True
            return (None if is_notification else _jsonrpc_result(msg_id, None)), False

        if method == "tools/list":
            return (None if is_notification else _jsonrpc_result(msg_id, {"tools": self._list_tools()})), False

        if method == "tools/call":
            if is_notification:
                return None, False
            resp = self._handle_tools_call(msg_id, params)
            return resp, False

        if is_notification:
            return None, False
        return _jsonrpc_error(msg_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"), False

    def _handle_tools_call(self, msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "tools/call requires non-empty string 'name'.")

        raw_args = params.get("arguments")
        if raw_args is None:
            arguments: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            arguments = raw_args
        else:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "tools/call 'arguments' must be an object.")

        if tool_name == "search_tools":
            if self.mode != "lazy":
                return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "Tool 'search_tools' is only available in lazy mode.")
            result = self._handle_search_tools(arguments)
            return _jsonrpc_result(msg_id, _mcp_tool_response(result))

        spec = _TOOL_BY_NAME.get(tool_name)
        if spec is None:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name}")

        if self.mode == "lazy" and tool_name not in self._revealed:
            return _jsonrpc_result(
                msg_id,
                _mcp_tool_response(
                    {
                        "ok": False,
                        "error": {
                            "code": "TOOL_NOT_REVEALED",
                            "message": (
                                f"Tool '{tool_name}' is not revealed yet in lazy mode. "
                                f"Call search_tools first with a query matching '{tool_name}' to unlock its schema."
                            ),
                            "retryable": False,
                            "uncertain": False,
                        },
                    }
                ),
            )

        err_msg = _validate_required(spec, arguments)
        if err_msg is not None:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, err_msg)

        try:
            cmd, mapped_args = spec.mapper(arguments)
        except ValueError as exc:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, str(exc))

        mapped_args["policy"] = self.policy
        mapped_args["approve_tools"] = self.approve_tools

        try:
            dispatch_result = self._dispatch_fn(cmd, mapped_args)
        except Exception as exc:
            _log_err(f"Dispatch error for tool={tool_name} cmd={cmd}: {exc}")
            dispatch_result = {
                "ok": False,
                "error": {
                    "code": "DISPATCH_ERROR",
                    "message": str(exc),
                    "retryable": False,
                    "uncertain": True,
                },
            }

        if not isinstance(dispatch_result, dict):
            dispatch_result = {
                "ok": False,
                "error": {
                    "code": "INVALID_DISPATCH_RESULT",
                    "message": f"Dispatcher returned {type(dispatch_result).__name__} instead of dict.",
                    "retryable": False,
                    "uncertain": True,
                },
            }

        return _jsonrpc_result(msg_id, _mcp_tool_response(dispatch_result))


def _read_exact_text_bytes(stream: TextIO, num_bytes: int) -> str:
    """Read exactly ``num_bytes`` UTF-8 bytes from a text stream."""
    chunks: list[str] = []
    remaining = num_bytes
    while remaining > 0:
        # Read conservatively one char at a time only if multi-byte chars are possible;
        # fast-pathing chunk reads risks overshooting the next frame in text mode.
        ch = stream.read(1)
        if not ch:
            break
        encoded_len = len(ch.encode("utf-8"))
        chunks.append(ch)
        remaining -= encoded_len
    return "".join(chunks)


def _read_message(stream: Any) -> tuple[str | None, str, str | None]:
    """Read one NDJSON line or Content-Length framed message from ``stream``.

    Returns ``(raw_body, framing, error_message)`` where ``framing`` is
    ``"ndjson"`` or ``"content-length"``. Returns ``(None, "ndjson", None)`` on EOF.
    """
    while True:
        line = stream.readline()
        if not line:
            return None, "ndjson", None
        is_bytes = isinstance(line, (bytes, bytearray))
        text = line.decode("utf-8", errors="replace") if is_bytes else line
        stripped = text.strip()
        if not stripped:
            continue

        if stripped.lower().startswith("content-length:"):
            headers: dict[str, str] = {}
            key, _, val = text.partition(":")
            headers[key.strip().lower()] = val.strip()
            while True:
                hline = stream.readline()
                if not hline:
                    return None, "content-length", "Unexpected EOF while reading headers."
                htext = hline.decode("utf-8", errors="replace") if isinstance(hline, (bytes, bytearray)) else hline
                if not htext.strip():
                    break
                if ":" in htext:
                    hk, _, hv = htext.partition(":")
                    headers[hk.strip().lower()] = hv.strip()
            try:
                content_length = int(headers.get("content-length", ""))
                if content_length < 0:
                    raise ValueError("negative content-length")
            except ValueError:
                return "", "content-length", "Invalid Content-Length header."

            if is_bytes:
                buf = bytearray()
                while len(buf) < content_length:
                    chunk = stream.read(content_length - len(buf))
                    if not chunk:
                        return None, "content-length", "Unexpected EOF while reading framed body."
                    buf.extend(chunk)
                try:
                    return bytes(buf).decode("utf-8"), "content-length", None
                except UnicodeDecodeError as exc:
                    return "", "content-length", f"Invalid UTF-8 body: {exc}"

            body = _read_exact_text_bytes(stream, content_length)
            if len(body.encode("utf-8")) < content_length:
                return None, "content-length", "Unexpected EOF while reading framed body."
            return body, "content-length", None

        return stripped, "ndjson", None


def _write_message(stream: Any, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if framing == "content-length":
        body_bytes = encoded.encode("utf-8")
        frame_bytes = f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii") + body_bytes
        if isinstance(stream, (io.RawIOBase, io.BufferedIOBase)):
            stream.write(frame_bytes)
        else:
            stream.write(f"Content-Length: {len(body_bytes)}\r\n\r\n{encoded}")
    else:
        line = encoded + "\n"
        if isinstance(stream, (io.RawIOBase, io.BufferedIOBase)):
            stream.write(line.encode("utf-8"))
        else:
            stream.write(line)
    stream.flush()


def run_mcp_server(
    mode: str = "full",
    policy: str = "auto",
    approve_tools: bool = False,
    dispatch_fn: DispatchFn | None = None,
    stdin: Any | None = None,
    stdout: Any | None = None,
) -> int:
    """Run the Agent-Eye MCP JSON-RPC 2.0 loop over stdio streams."""
    server = MCPServer(
        mode=mode,
        policy=policy,
        approve_tools=approve_tools,
        dispatch_fn=dispatch_fn,
    )
    in_stream = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
    out_stream = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)

    while True:
        try:
            raw_body, framing, read_err = _read_message(in_stream)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            _log_err(f"Error reading stdin: {exc}")
            break

        if read_err is not None:
            if raw_body is None:
                _log_err(read_err)
                break
            _write_message(out_stream, _jsonrpc_error(None, JSONRPC_PARSE_ERROR, read_err), framing)
            continue

        if raw_body is None:
            break

        try:
            msg = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            _write_message(out_stream, _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc.msg}"), framing)
            continue

        try:
            response, should_exit = server.handle_message(msg)
        except Exception as exc:
            _log_err(f"Unhandled internal error: {exc}")
            req_id = msg.get("id") if isinstance(msg, dict) else None
            response = _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")
            should_exit = False

        if response is not None:
            try:
                _write_message(out_stream, response, framing)
            except BrokenPipeError:
                break

        if should_exit:
            break

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-eye mcp",
        description="Run Agent-Eye JSON-RPC 2.0 MCP server over stdio.",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="full",
        help="Tool discovery mode: 'full' (24 core tools) or 'lazy' (deferred BM25 search_tools).",
    )
    parser.add_argument(
        "--policy",
        choices=VALID_POLICIES,
        default="auto",
        help="Policy mode passed through to Agent-Eye daemon dispatcher.",
    )
    parser.add_argument(
        "--approve-tools",
        action="store_true",
        default=False,
        help="Pass approve_tools=True through to dispatcher for strict-policy runs.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_mcp_server(
        mode=args.mode,
        policy=args.policy,
        approve_tools=bool(args.approve_tools),
    )


if __name__ == "__main__":
    raise SystemExit(main())
