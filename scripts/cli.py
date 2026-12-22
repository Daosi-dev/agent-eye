"""Ultra-fast stdlib-only CLI gateway communicating with the Warm Daemon."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any

try:
    from scripts.contracts import err_envelope, exit_code_for, is_v3_envelope, normalize_to_v3
except ImportError:
    _repo = str(Path(__file__).resolve().parent.parent)
    if _repo not in sys.path:
        sys.path.insert(0, _repo)
    from scripts.contracts import err_envelope, exit_code_for, is_v3_envelope, normalize_to_v3

_CACHED_INTEGRITY_TAG: str | None = None
_KERNEL32: Any | None = None

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_RPC_CONNECT_TIMEOUT_S = 0.35

_COMPACT_DROP_KEYS = frozenset({"monitors", "desktop_environment", "cdp_pool", "browsers_installed"})
_REQUIRED_CORE_KEYS = frozenset({
    "ok", "request_id", "warnings", "tier", "elapsed_ms", "code", "error",
    "state_id", "process_generation", "screen_hash", "operation_id", "archive_id",
})
_GLOBAL_META_KEYS = ("debug", "compact", "policy", "approve_tools", "idempotency_key", "state_id", "request_id", "include_cursor")
_COMMON_FLAG_SPECS: tuple[tuple[str, dict[str, Any], Any], ...] = (
    ("--debug", {"action": "store_true", "help": "Enable HUD telemetry for this command."}, False),
    ("--cdp-port", {"type": int, "help": "Explicit browser CDP debugging port."}, None),
    ("--cdp-url", {"type": str, "help": "Explicit browser CDP HTTP or WebSocket URL."}, None),
    ("--compact", {"action": "store_true", "help": "Emit compact concise JSON output."}, False),
    ("--policy", {"choices": ["auto", "strict"], "help": "Execution policy gate ('auto' or 'strict')."}, "auto"),
    ("--approve-tools", {"action": "store_true", "help": "Approve mutating/uncertain tools under strict policy."}, False),
    ("--idempotency-key", {"type": str, "help": "Caller-supplied idempotency key for safe replay."}, None),
    ("--state-id", {"type": str, "help": "Snapshot state_id for stale-state verification."}, None),
    ("--request-id", {"type": str, "help": "Caller-supplied request_id for tracing."}, None),
    ("--include-cursor", {"action": "store_true", "help": "Composite cursor onto vision snapshots."}, False),
)


def _get_kernel32() -> Any:
    global _KERNEL32
    if _KERNEL32 is None:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _KERNEL32 = k32
    return _KERNEL32


def _is_pid_alive(pid: int) -> bool:
    """Return True if process `pid` exists and has not exited (<0.1ms via Win32 OpenProcess)."""
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        k32 = _get_kernel32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED => alive at higher privilege
        try:
            code = ctypes.c_ulong(0)
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and int(code.value) == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return True


def _integrity_tag() -> str:
    global _CACHED_INTEGRITY_TAG
    if _CACHED_INTEGRITY_TAG is None:
        try:
            _CACHED_INTEGRITY_TAG = "high" if ctypes.windll.shell32.IsUserAnAdmin() != 0 else "medium"
        except Exception:
            _CACHED_INTEGRITY_TAG = "medium"
    return _CACHED_INTEGRITY_TAG


def _state_dir() -> Path:
    override = os.environ.get("AGY_CONTROL_HOME")
    p = Path(override) if override else Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")) / "AntigravityControl"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _python_for_daemon() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return str(pyw) if exe.name.lower() == "python.exe" and pyw.exists() else str(exe)


def _daemon_info_path(tag: str | None = None) -> Path:
    return _state_dir() / f"daemon_{tag or _integrity_tag()}.json"


def _read_daemon_info(tag: str | None = None) -> dict[str, Any] | None:
    p = _daemon_info_path(tag)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        return None


def _cleanup_stale_daemon_info(tag: str, expected_pid: int | None = None) -> bool:
    p = _daemon_info_path(tag)
    if not p.exists():
        return False
    if expected_pid is not None and (cur := _read_daemon_info(tag)) is not None:
        try:
            cur_pid = int(cur.get("pid") or 0)
        except (TypeError, ValueError):
            cur_pid = 0
        if cur_pid and cur_pid != int(expected_pid):
            return False
    try:
        p.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _read_session_key(tag: str | None = None) -> str:
    p = _state_dir() / f"session_{tag or _integrity_tag()}.key"
    return p.read_text(encoding="utf-8-sig").strip() if p.exists() else ""


def _send_rpc(
    cmd: str,
    args: dict[str, Any],
    debug: bool = False,
    timeout: float = 30.0,
    *,
    connect_timeout: float = _RPC_CONNECT_TIMEOUT_S,
) -> dict[str, Any]:
    tag = _integrity_tag()
    info, key = _read_daemon_info(tag), _read_session_key(tag)
    if not info or not key:
        raise ConnectionError("Daemon not initialized.")
    if (raw_pid := info.get("pid")) is not None:
        try:
            daemon_pid = int(raw_pid)
        except (TypeError, ValueError):
            daemon_pid = 0
        if daemon_pid > 0 and not _is_pid_alive(daemon_pid):
            _cleanup_stale_daemon_info(tag, expected_pid=daemon_pid)
            raise ConnectionError(f"Stale daemon state (PID {daemon_pid} is not running).")

    host, port = str(info.get("host", "127.0.0.1")), int(info["port"])
    eff_connect = min(float(timeout), float(connect_timeout)) if timeout and timeout > 0 else float(connect_timeout)
    with socket.create_connection((host, port), timeout=eff_connect) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        payload = json.dumps({"key": key, "cmd": cmd, "args": args, "debug": debug}, ensure_ascii=False, separators=(",", ":")) + "\n"
        sock.sendall(payload.encode("utf-8"))
        chunks: list[bytes] = []
        while buf := sock.recv(65536):
            chunks.append(buf)
            if b"\n" in buf:
                break
        raw = b"".join(chunks).split(b"\n", 1)[0]
        if not raw:
            raise ConnectionError("Empty response from daemon.")
        return json.loads(raw.decode("utf-8"))


def _attach_cli_ms(resp: dict[str, Any], elapsed_ms: float, *, request_id: str | None = None) -> dict[str, Any]:
    out = normalize_to_v3(resp, request_id=request_id)
    if out.get("ok") is True:
        out["data"] = {**(out.get("data") or {}), "cli_total_ms": elapsed_ms}
    else:
        err = dict(out.get("error") or {})
        err["details"] = {**(err.get("details") or {}), "cli_total_ms": elapsed_ms}
        out["error"] = err
    return out


def _ensure_daemon_running() -> dict[str, Any] | None:
    try:
        if (resp := _send_rpc("ping", {}, timeout=1.0)).get("ok"):
            return resp
    except Exception:
        pass

    env = os.environ.copy()
    repo = str(_repo_root())
    env["PYTHONPATH"] = f"{repo}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else repo
    popen_kwargs: dict[str, Any] = {
        "cwd": repo, "env": env,
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen([_python_for_daemon(), "-m", "scripts.bridge_daemon"], **popen_kwargs)

    deadline = time.perf_counter() + 8.0
    while time.perf_counter() < deadline:
        try:
            if (resp := _send_rpc("ping", {}, timeout=0.4)).get("ok"):
                return resp
        except Exception:
            time.sleep(0.025)
    return None


def _send_rpc_with_autostart(cmd: str, args: dict[str, Any], debug: bool = False, timeout: float = 30.0) -> dict[str, Any]:
    """Direct-RPC-first fast path: avoids pre-flight ping TCP handshake on every warm CLI call."""
    req_id = args.get("request_id") if isinstance(args, dict) else None
    try:
        return normalize_to_v3(_send_rpc(cmd, args, debug=debug, timeout=timeout), request_id=req_id)
    except (ConnectionError, OSError):
        if not _ensure_daemon_running():
            return err_envelope("DAEMON_UNAVAILABLE", "Could not start or reach bridge_daemon.", request_id=req_id)
        try:
            return normalize_to_v3(_send_rpc(cmd, args, debug=debug, timeout=timeout), request_id=req_id)
        except Exception as exc:
            return err_envelope("RPC_ERROR", str(exc), request_id=req_id)
    except Exception as exc:
        return err_envelope("RPC_ERROR", str(exc), request_id=req_id)


def _handle_daemon_cmd(action: str, *, request_id: str | None = None) -> dict[str, Any]:
    if action == "status":
        try:
            t0 = time.perf_counter()
            resp = normalize_to_v3(_send_rpc("ping", {}, timeout=1.0), request_id=request_id)
            if resp.get("ok"):
                resp["data"]["ipc_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                resp["data"]["running"] = True
            return resp
        except Exception:
            return normalize_to_v3({"ok": True, "running": False}, request_id=request_id)
    if action == "start":
        t0 = time.perf_counter()
        if not (resp := _ensure_daemon_running()):
            return err_envelope("DAEMON_START_FAILED", "Timed out starting bridge_daemon.", request_id=request_id)
        out = normalize_to_v3(resp, request_id=request_id)
        if out.get("ok"):
            out["data"]["running"] = True
            out["data"]["start_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return out
    if action == "stop":
        try:
            return normalize_to_v3(_send_rpc("shutdown", {}, timeout=2.0), request_id=request_id)
        except Exception:
            return normalize_to_v3({"ok": True, "message": "Daemon was not running."}, request_id=request_id)
    if action == "restart":
        _handle_daemon_cmd("stop", request_id=request_id)
        time.sleep(0.1)
        return _handle_daemon_cmd("start", request_id=request_id)
    return err_envelope("INVALID_ACTION", f"Unknown daemon action: {action}", request_id=request_id)


def _handle_tray_cmd(action: str, *, request_id: str | None = None) -> dict[str, Any]:
    """Lazily wire `cli.py tray start|stop|status` to scripts.tray_icon."""
    from scripts.tray_icon import tray_start, tray_status, tray_stop

    handlers = {"start": tray_start, "stop": tray_stop, "status": tray_status}
    fn = handlers.get(action)
    if fn is None:
        return err_envelope("INVALID_ACTION", f"Unknown tray action: {action}", request_id=request_id)
    return normalize_to_v3(fn(), request_id=request_id)


def _read_steps_file(path_str: str) -> tuple[list[Any] | None, dict[str, Any] | None]:
    p = Path(path_str)
    if not p.exists() or not p.is_file():
        return None, {"ok": False, "code": "STEPS_FILE_NOT_FOUND", "error": f"Steps file not found: {path_str}"}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": f"Invalid JSON in '{path_str}': {exc}"}
    if not isinstance(data, list):
        return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": "Batch steps JSON must be a list."}
    return data, None


def _load_batch_steps(steps_arg: str | None, steps_file: str | None) -> tuple[list[Any] | None, dict[str, Any] | None]:
    """Parse batch steps from --steps-file, @path, existing file path, or inline JSON array."""
    if steps_file:
        return _read_steps_file(steps_file)
    if not steps_arg:
        return None, {"ok": False, "code": "MISSING_STEPS", "error": "Provide --steps '<json>' (or @file.json) or --steps-file <path>."}
    raw = str(steps_arg).strip()
    if raw.startswith("@"):
        return _read_steps_file(raw[1:].strip())
    if not raw.startswith(("[", "{")) and Path(raw).is_file():
        return _read_steps_file(raw)
    try:
        data = json.loads(raw)
    except Exception as exc:
        return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": f"Invalid steps JSON: {exc}"}
    if not isinstance(data, list):
        return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": "Batch steps JSON must be a list."}
    return data, None


def _parse_opt_bool(value: str) -> bool:
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"Expected boolean ('true'/'false'), got {value!r}")


def _format_output(out: dict[str, Any], compact: bool = False) -> str:
    if not compact:
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    keep = lambda d: {k: v for k, v in d.items() if k in _REQUIRED_CORE_KEYS or (k not in _COMPACT_DROP_KEYS and v is not None)}
    if is_v3_envelope(out):
        payload = (
            {"ok": True, "request_id": out["request_id"], "data": keep(out.get("data") or {}), "warnings": list(out.get("warnings") or [])}
            if out.get("ok") is True else dict(out)
        )
    else:
        payload = keep(out)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _add_opts(p: argparse.ArgumentParser, specs: tuple[tuple[Any, ...], ...]) -> argparse.ArgumentParser:
    for flags, kwargs in specs:
        p.add_argument(*(flags if isinstance(flags, tuple) else (flags,)), **kwargs)
    return p


def build_parser() -> argparse.ArgumentParser:
    # Shared flags use SUPPRESS on subparsers so flags placed before OR after the subcommand merge cleanly.
    common = argparse.ArgumentParser(add_help=False)
    parser = argparse.ArgumentParser(prog="antigravity-control", description="Fast hybrid Windows & Browser control CLI backed by a Warm Daemon.")
    for flag, kw, default in _COMMON_FLAG_SPECS:
        common.add_argument(flag, default=argparse.SUPPRESS, **kw)
        parser.add_argument(flag, default=default, **kw)

    sub = parser.add_subparsers(dest="command", required=True)

    def add_cmd(name: str, help_text: str, *opts: tuple[Any, dict[str, Any]]) -> argparse.ArgumentParser:
        return _add_opts(sub.add_parser(name, parents=[common], help=help_text), opts)

    click_opts: tuple[tuple[str, dict[str, Any]], ...] = (
        ("--ref", {"type": str, "default": None, "help": "Cached snapshot element ref (e.g. b1 or e1)."}),
        ("--text", {"type": str, "default": None}),
        ("--selector", {"type": str, "default": None}),
        ("--title", {"type": str, "default": None}),
        ("--x", {"type": float, "default": None}),
        ("--y", {"type": float, "default": None}),
        ("--monitor", {"type": int, "default": 0}),
        ("--button", {"choices": ["left", "right", "middle"], "default": "left"}),
        ("--clicks", {"type": int, "default": 1}),
        ("--human", {"action": "store_true"}),
        ("--no-restore-cursor", {"action": "store_true"}),
        ("--no-snapshot-on-fail", {"action": "store_true"}),
    )

    add_cmd("doctor", "Inspect DPI, monitors, browsers, OCR, UIA, and daemon latency.")
    add_cmd("mcp", "Run Agent-Eye pure-stdlib JSON-RPC 2.0 MCP server over stdio.", ("--mode", {"choices": ["full", "lazy"], "default": "full", "help": "Tool disclosure mode ('full' or 'lazy')."}))
    add_cmd("daemon", "Manage background Warm Daemon.", ("action", {"choices": ["start", "stop", "status", "restart"]}))
    add_cmd("tray", "Manage lightweight native Windows System Tray companion.", ("action", {"choices": ["start", "stop", "status"]}))
    add_cmd("snapshot", "Capture DOM refs (dom), UIA tree (tree), Vision screenshot, or smart auto.",
            ("--monitor", {"type": int, "default": 0}), ("--window", {"type": str, "default": None}),
            ("--mode", {"choices": ["auto", "dom", "tree", "vision"], "default": "vision"}),
            ("--no-grid", {"action": "store_true"}), ("--save-raw", {"action": "store_true"}),
            ("--max-elements", {"type": int, "default": 150}), ("--max-depth", {"type": int, "default": 8}),
            ("--out", {"type": str, "default": None}))
    add_cmd("click", "Click via smart capability routing (Ref/CDP/UIA/OCR/Vision).", *click_opts)
    add_cmd("double_click", "Double-click via smart routing.", *click_opts)
    add_cmd("right_click", "Right-click via smart routing.", *click_opts)
    add_cmd("drag", "Single-stroke Bezier drag with verify & micro-correction.",
            ("--x1", {"type": float, "required": True}), ("--y1", {"type": float, "required": True}),
            ("--x2", {"type": float, "required": True}), ("--y2", {"type": float, "required": True}),
            ("--monitor", {"type": int, "default": 0}), ("--turbo", {"action": "store_true"}),
            ("--human", {"action": "store_true"}), ("--no-verify", {"action": "store_true"}))
    add_cmd("type", "Input Unicode/Vietnamese text cleanly.",
            ("--text", {"type": str, "required": True}), ("--ref", {"type": str, "default": None}),
            ("--selector", {"type": str, "default": None}), ("--title", {"type": str, "default": None}),
            ("--human", {"action": "store_true"}), ("--no-clipboard", {"action": "store_true"}),
            ("--enter", {"action": "store_true"}))
    add_cmd("fill", "Clear and fill an input/textarea via CDP (React/Vue/Angular compatible) or UIA ref.",
            ("--selector", {"type": str, "default": None}), ("--ref", {"type": str, "default": None}),
            ("--text", {"type": str, "required": True}), ("--no-clear", {"action": "store_true"}),
            ("--enter", {"action": "store_true"}), ("--title", {"type": str, "default": None}))
    add_cmd("hover", "Hover over an element (--ref/--selector) or coordinates (--x/--y).",
            ("--selector", {"type": str, "default": None}), ("--ref", {"type": str, "default": None}),
            ("--x", {"type": float, "default": None}), ("--y", {"type": float, "default": None}),
            ("--monitor", {"type": int, "default": 0}), ("--title", {"type": str, "default": None}))
    add_cmd("select", "Select an option in a browser <select> by --value or --label.",
            ("--selector", {"type": str, "default": None}), ("--ref", {"type": str, "default": None}),
            ("--value", {"type": str, "default": None}), ("--label", {"type": str, "default": None}))
    add_cmd("press", "Press a key or key combo (e.g. Enter, Escape, Tab, Control+a).",
            ("--key", {"type": str, "required": True}), ("--title", {"type": str, "default": None}), ("--force", {"action": "store_true"}))
    add_cmd("hotkey", "Send hardware scan-code hotkey combination.",
            ("--keys", {"type": str, "required": True}), ("--title", {"type": str, "default": None}), ("--force", {"action": "store_true"}))
    add_cmd("scroll", "Scroll horizontally or vertically (supports --ref / --selector).",
            ("--dy", {"type": int, "default": None}), ("--dx", {"type": int, "default": None}),
            ("--delta-y", {"type": int, "default": None}), ("--delta-x", {"type": int, "default": None}),
            ("--x", {"type": float, "default": None}), ("--y", {"type": float, "default": None}),
            ("--monitor", {"type": int, "default": 0}), ("--ref", {"type": str, "default": None}),
            ("--selector", {"type": str, "default": None}), ("--title", {"type": str, "default": None}))
    add_cmd("extract", "Extract DOM text, UIA text, or WinRT OCR lines.",
            ("--ref", {"type": str, "default": None}), ("--selector", {"type": str, "default": None}),
            ("--title", {"type": str, "default": None}), ("--monitor", {"type": int, "default": 0}),
            ("--ocr", {"action": "store_true"}), ("--image", {"type": str, "default": None}))
    add_cmd("uia_action", "Execute a pattern-authorized Windows UIA control action.",
            ("--ref", {"type": str, "required": True}), ("--op", {"type": str, "required": True}),
            ("--value", {"type": str, "default": None}), ("--title", {"type": str, "default": None}), ("--hwnd", {"type": int, "default": None}))
    add_cmd("open_browser", "Launch Chrome/Edge/Brave with persistent automation profile & CDP.",
            ("--url", {"type": str, "default": "about:blank"}), ("--browser", {"choices": ["chrome", "edge", "brave", "auto"], "default": "auto"}),
            ("--port", {"type": int, "default": 9222}), ("--headless", {"action": "store_true"}))
    add_cmd("navigate", "Navigate active browser tab to URL via CDP.",
            ("--url", {"type": str, "required": True}), ("--wait-until", {"choices": ["load", "domcontentloaded", "none"], "default": "load"}),
            ("--timeout-ms", {"type": int, "default": 10000}))
    add_cmd("back", "Navigate backward in active browser tab.")
    add_cmd("forward", "Navigate forward in active browser tab.")
    add_cmd("reload", "Reload active browser tab.",
            ("--ignore-cache", {"action": "store_true"}), ("--wait-until", {"choices": ["load", "domcontentloaded", "none"], "default": "load"}),
            ("--timeout-ms", {"type": int, "default": 10000}))
    add_cmd("tabs", "List, create, switch, or close browser tabs via CDP.",
            ("--new", {"type": str, "nargs": "?", "const": "about:blank", "default": None, "help": "Open a new tab with optional URL."}),
            ("--switch", {"type": str, "default": None, "help": "Switch active tab by target ID, 0-based index, or title/URL query."}),
            ("--close", {"type": str, "nargs": "?", "const": "", "default": None, "help": "Close tab by ID/index/query (or active tab if omitted)."}))
    add_cmd("downloads", "Inspect CDP downloads or configure download directory.",
            ("action", {"choices": ["list", "status", "progress", "set_dir"]}),
            ("--guid", {"type": str, "default": None}), ("--dir", {"type": str, "default": None}))
    add_cmd("context", "Create, list, or close isolated CDP browser contexts.",
            ("action", {"choices": ["create", "list", "close"]}), ("--context-id", {"type": str, "default": None}),
            ("--proxy", {"type": str, "default": None}), ("--url", {"type": str, "default": None}), ("--dispose-on-detach", {"action": "store_true"}))
    add_cmd("cdp_clipboard", "Read or write browser clipboard via CDP.", ("action", {"choices": ["get", "set"]}), ("--text", {"type": str, "default": ""}))
    add_cmd("eval", "Evaluate JavaScript expression in active browser tab via CDP.", ("--expr", {"type": str, "required": True}))
    add_cmd("browser_screenshot", "Capture background-safe browser PNG via CDP Page.captureScreenshot.",
            ("--out", {"type": str, "default": None}), ("--full-page", {"action": "store_true"}))
    add_cmd("terminal_run", "Run managed shell/process commands or inspect/cancel operations.",
            ("--command", {"dest": "shell_command", "type": str, "default": None}),
            ("--cwd", {"type": str, "default": None}), ("--shell", {"action": "store_true"}),
            ("--timeout-s", {"type": float, "default": None}), ("--background", {"action": "store_true"}),
            ("--action", {"choices": ["run", "status", "list", "cancel"], "default": "run"}),
            ("--operation-id", {"type": str, "default": None}), ("--offset", {"type": int, "default": 0}), ("--limit", {"type": int, "default": 6000}))
    add_cmd("op_status", "Read status and paged output for a terminal operation.",
            ("--operation-id", {"type": str, "required": True}), ("--offset", {"type": int, "default": 0}), ("--limit", {"type": int, "default": 6000}))
    add_cmd("op_list", "List active and recent terminal operations.")
    add_cmd("op_cancel", "Cancel a running terminal operation tree.", ("--operation-id", {"type": str, "required": True}))
    add_cmd("file_read", "Safely read a UTF-8 file with paging and symlink protection.",
            ("--path", {"type": str, "required": True}), ("--base-dir", {"type": str, "default": None}),
            ("--offset", {"type": int, "default": 0}), ("--limit", {"type": int, "default": 65536}))
    add_cmd("file_write", "Atomically write a file with explicit overwrite protection.",
            ("--path", {"type": str, "required": True}), ("--content", {"type": str, "default": None}),
            ("--content-file", {"type": str, "default": None}), ("--base-dir", {"type": str, "default": None}),
            ("--overwrite", {"action": "store_true"}), ("--mkdirs", {"action": "store_true"}))
    add_cmd("file_copy", "Safely copy a file with explicit overwrite protection.",
            ("--src", {"type": str, "required": True}), ("--dst", {"type": str, "required": True}),
            ("--base-dir", {"type": str, "default": None}), ("--overwrite", {"action": "store_true"}))
    add_cmd("file_move", "Safely move a file with explicit overwrite protection.",
            ("--src", {"type": str, "required": True}), ("--dst", {"type": str, "required": True}),
            ("--base-dir", {"type": str, "default": None}), ("--overwrite", {"action": "store_true"}))
    add_cmd("file_list", "Safely list directory entries without following symlinks.",
            ("--path", {"type": str, "default": "."}), ("--base-dir", {"type": str, "default": None}), ("--max-entries", {"type": int, "default": 200}))
    add_cmd("events", "Query integrity-scoped audit events.",
            ("--after-seq", {"type": int, "default": 0}), ("--limit", {"type": int, "default": 100}),
            ("--cmd", {"type": str, "default": None}), ("--ok", {"type": _parse_opt_bool, "default": None}), ("--filter-request-id", {"type": str, "default": None}))
    add_cmd("trace", "Trace all audit events for a specific request_id.", ("--target-request-id", {"type": str, "required": True}))
    add_cmd("stats", "Return integrity-scoped audit ledger statistics.")
    add_cmd("recall_context", "Page through an archived context handoff file.",
            ("--archive-id", {"type": str, "required": True}), ("--offset", {"type": int, "default": 0}), ("--limit", {"type": int, "default": 6000}))
    add_cmd("list_archives", "List archived context compaction bundles.")
    add_cmd("compact", "Archive recent audit events and produce a 5-section handoff.",
            ("--objective", {"type": str, "default": ""}), ("--summary-file", {"type": str, "default": None}), ("--max-events", {"type": int, "default": 200}))
    add_cmd("batch", "Execute a multi-step action pipeline in one call.",
            ("--steps", {"type": str, "default": None, "help": "JSON array string, @path/to/steps.json, or path to .json file."}),
            ("--steps-file", {"type": str, "default": None, "help": "Path to JSON file containing batch steps array."}),
            ("--continue-on-error", {"action": "store_true"}))
    add_cmd("hud", "Control optional click-through Visual Debug HUD.", ("action", {"choices": ["on", "off", "status", "demo"]}))
    add_cmd("windows", "List visible windows with category and integrity metadata.",
            ("--title", {"type": str, "default": None}), ("--process", {"type": str, "default": None}))
    add_cmd("launch", "Launch an application executable and optionally wait for its window.",
            ("--target", {"type": str, "required": True}), ("--args", {"type": str, "default": ""}),
            ("--wait-title", {"type": str, "default": None}), ("--timeout-ms", {"type": int, "default": 4000}))
    add_cmd("focus", "Focus and restore a window by title or hwnd.", ("--title", {"type": str, "default": None}), ("--hwnd", {"type": int, "default": None}))
    add_cmd("close", "Safely close a window (refuses protected OS/shell processes).", ("--title", {"type": str, "default": None}), ("--hwnd", {"type": int, "default": None}))
    add_cmd("wait", "Wait for window title, OCR text, browser selector, or URL substring.",
            ("--window", {"type": str, "default": None}), ("--text", {"type": str, "default": None}),
            ("--selector", {"type": str, "default": None}), ("--url", {"type": str, "default": None}),
            ("--monitor", {"type": int, "default": 0}), ("--timeout-ms", {"type": int, "default": 3000}))
    add_cmd("clipboard", "Read, write, or clear the Windows clipboard.", ("action", {"choices": ["get", "set", "clear"]}), ("--text", {"type": str, "default": ""}))
    return parser


def _emit(resp: dict[str, Any], t_start: float, *, compact: bool, request_id: str | None) -> int:
    out = _attach_cli_ms(resp, round((time.perf_counter() - t_start) * 1000.0, 2), request_id=request_id)
    print(_format_output(out, compact=compact))
    return exit_code_for(out)


def main(argv: list[str] | None = None) -> int:
    t_start = time.perf_counter()
    args = build_parser().parse_args(argv)
    debug, compact = bool(getattr(args, "debug", False)), bool(getattr(args, "compact", False))
    policy = str(getattr(args, "policy", "auto") or "auto")
    approve_tools = bool(getattr(args, "approve_tools", False))
    request_id = getattr(args, "request_id", None)

    if args.command == "mcp":
        from scripts.mcp_server import run_mcp_server

        return int(run_mcp_server(mode=args.mode, policy=policy, approve_tools=approve_tools))
    if args.command in ("daemon", "tray"):
        handler = _handle_daemon_cmd if args.command == "daemon" else _handle_tray_cmd
        return _emit(handler(args.action, request_id=request_id), t_start, compact=compact, request_id=request_id)

    cmd = args.command
    payload_args: dict[str, Any] = {k: v for k, v in vars(args).items() if k != "command" and k not in _GLOBAL_META_KEYS}
    for key, val in (
        ("policy", policy if policy != "auto" else None),
        ("approve_tools", True if approve_tools else None),
        ("idempotency_key", getattr(args, "idempotency_key", None)),
        ("state_id", getattr(args, "state_id", None)),
        ("request_id", request_id),
        ("include_cursor", True if getattr(args, "include_cursor", False) else None),
    ):
        if val is not None:
            payload_args[key] = val

    if cmd == "double_click":
        cmd, payload_args["clicks"] = "click", 2
    elif cmd == "right_click":
        cmd, payload_args["button"] = "click", "right"
    elif cmd == "batch":
        steps_list, err = _load_batch_steps(payload_args.pop("steps", None), payload_args.pop("steps_file", None))
        if err is not None:
            return _emit(err, t_start, compact=compact, request_id=request_id)
        payload_args["steps"] = steps_list
    elif cmd == "terminal_run":
        if (shell_cmd := payload_args.pop("shell_command", None)) is not None:
            payload_args["command"] = shell_cmd
    elif cmd == "file_write":
        content_file = payload_args.pop("content_file", None)
        if content_file:
            p = Path(content_file)
            if not p.is_file():
                return _emit(err_envelope("FILE_NOT_FOUND", f"Content file not found: {content_file}", request_id=request_id), t_start, compact=compact, request_id=request_id)
            try:
                payload_args["content"] = p.read_text(encoding="utf-8")
            except OSError as exc:
                return _emit(err_envelope("INVALID_PATH", f"Failed to read content file '{content_file}': {exc}", request_id=request_id), t_start, compact=compact, request_id=request_id)
        elif payload_args.get("content") is None:
            return _emit(err_envelope("INVALID_ACTION", "Provide --content or --content-file for file_write.", request_id=request_id), t_start, compact=compact, request_id=request_id)

    rpc_timeout = 30.0
    if cmd == "terminal_run" and payload_args.get("timeout_s") is not None:
        try:
            rpc_timeout = max(30.0, float(payload_args["timeout_s"]) + 10.0)
        except (TypeError, ValueError):
            pass
    return _emit(_send_rpc_with_autostart(cmd, payload_args, debug=debug, timeout=rpc_timeout), t_start, compact=compact, request_id=request_id)


if __name__ == "__main__":
    raise SystemExit(main())
