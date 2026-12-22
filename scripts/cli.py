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
    from scripts.contracts import (
        err_envelope,
        exit_code_for,
        is_v3_envelope,
        normalize_to_v3,
    )
except ImportError:
    _repo = str(Path(__file__).resolve().parent.parent)
    if _repo not in sys.path:
        sys.path.insert(0, _repo)
    from scripts.contracts import (
        err_envelope,
        exit_code_for,
        is_v3_envelope,
        normalize_to_v3,
    )

_CACHED_INTEGRITY_TAG: str | None = None
_KERNEL32: Any | None = None

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_RPC_CONNECT_TIMEOUT_S = 0.35

_COMPACT_DROP_KEYS = frozenset({"monitors", "desktop_environment", "cdp_pool", "browsers_installed"})
_REQUIRED_CORE_KEYS = frozenset(
    {
        "ok",
        "request_id",
        "warnings",
        "tier",
        "elapsed_ms",
        "code",
        "error",
        "state_id",
        "process_generation",
        "screen_hash",
        "operation_id",
        "archive_id",
    }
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
            # ERROR_ACCESS_DENIED (5) means process exists at a higher privilege boundary
            return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return True


def _integrity_tag() -> str:
    global _CACHED_INTEGRITY_TAG
    if _CACHED_INTEGRITY_TAG is not None:
        return _CACHED_INTEGRITY_TAG
    try:
        _CACHED_INTEGRITY_TAG = "high" if ctypes.windll.shell32.IsUserAnAdmin() != 0 else "medium"
    except Exception:
        _CACHED_INTEGRITY_TAG = "medium"
    return _CACHED_INTEGRITY_TAG


def _state_dir() -> Path:
    override = os.environ.get("AGY_CONTROL_HOME")
    if override:
        p = Path(override)
    else:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(local) / "AntigravityControl"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _python_for_daemon() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return str(exe)


def _daemon_info_path(tag: str | None = None) -> Path:
    t = tag or _integrity_tag()
    return _state_dir() / f"daemon_{t}.json"


def _read_daemon_info(tag: str | None = None) -> dict[str, Any] | None:
    p = _daemon_info_path(tag)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _cleanup_stale_daemon_info(tag: str, expected_pid: int | None = None) -> bool:
    p = _daemon_info_path(tag)
    if not p.exists():
        return False
    if expected_pid is not None:
        cur = _read_daemon_info(tag)
        if cur is not None:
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
    t = tag or _integrity_tag()
    p = _state_dir() / f"session_{t}.key"
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8-sig").strip()


def _send_rpc(
    cmd: str,
    args: dict[str, Any],
    debug: bool = False,
    timeout: float = 30.0,
    *,
    connect_timeout: float = _RPC_CONNECT_TIMEOUT_S,
) -> dict[str, Any]:
    tag = _integrity_tag()
    info = _read_daemon_info(tag)
    key = _read_session_key(tag)
    if not info or not key:
        raise ConnectionError("Daemon not initialized.")
    raw_pid = info.get("pid")
    if raw_pid is not None:
        try:
            daemon_pid = int(raw_pid)
        except (TypeError, ValueError):
            daemon_pid = 0
        if daemon_pid > 0 and not _is_pid_alive(daemon_pid):
            _cleanup_stale_daemon_info(tag, expected_pid=daemon_pid)
            raise ConnectionError(f"Stale daemon state (PID {daemon_pid} is not running).")
    host = str(info.get("host", "127.0.0.1"))
    port = int(info["port"])
    eff_connect_timeout = min(float(timeout), float(connect_timeout)) if timeout and timeout > 0 else float(connect_timeout)
    with socket.create_connection((host, port), timeout=eff_connect_timeout) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        payload = json.dumps({"key": key, "cmd": cmd, "args": args, "debug": debug}, ensure_ascii=False, separators=(",", ":")) + "\n"
        sock.sendall(payload.encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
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
        data = dict(out.get("data") or {})
        data["cli_total_ms"] = elapsed_ms
        out["data"] = data
    else:
        err = dict(out.get("error") or {})
        details = dict(err.get("details") or {})
        details["cli_total_ms"] = elapsed_ms
        err["details"] = details
        out["error"] = err
    return out


def _ensure_daemon_running() -> dict[str, Any] | None:
    try:
        resp = _send_rpc("ping", {}, timeout=1.0)
        if resp.get("ok"):
            return resp
    except Exception:
        pass

    env = os.environ.copy()
    repo = str(_repo_root())
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo}{os.pathsep}{existing_pp}" if existing_pp else repo

    popen_kwargs: dict[str, Any] = {
        "cwd": repo,
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen([_python_for_daemon(), "-m", "scripts.bridge_daemon"], **popen_kwargs)

    deadline = time.perf_counter() + 8.0
    while time.perf_counter() < deadline:
        try:
            resp = _send_rpc("ping", {}, timeout=0.4)
            if resp.get("ok"):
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
            return err_envelope(
                "DAEMON_UNAVAILABLE",
                "Could not start or reach bridge_daemon.",
                request_id=req_id,
            )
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
        resp = _ensure_daemon_running()
        if not resp:
            return err_envelope(
                "DAEMON_START_FAILED",
                "Timed out starting bridge_daemon.",
                request_id=request_id,
            )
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

    if action == "start":
        return normalize_to_v3(tray_start(), request_id=request_id)
    if action == "stop":
        return normalize_to_v3(tray_stop(), request_id=request_id)
    if action == "status":
        return normalize_to_v3(tray_status(), request_id=request_id)
    return err_envelope("INVALID_ACTION", f"Unknown tray action: {action}", request_id=request_id)


def _load_batch_steps(steps_arg: str | None, steps_file: str | None) -> tuple[list[Any] | None, dict[str, Any] | None]:
    """Parse batch steps from --steps-file, @path/to/steps.json, existing file path, or inline JSON string."""
    if steps_file:
        p = Path(steps_file)
        if not p.exists() or not p.is_file():
            return None, {"ok": False, "code": "STEPS_FILE_NOT_FOUND", "error": f"Steps file not found: {steps_file}"}
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": f"Invalid JSON in '{steps_file}': {exc}"}
        if not isinstance(data, list):
            return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": "Batch steps JSON must be a list."}
        return data, None

    if not steps_arg:
        return None, {"ok": False, "code": "MISSING_STEPS", "error": "Provide --steps '<json>' (or @file.json) or --steps-file <path>."}

    raw = str(steps_arg).strip()
    if raw.startswith("@"):
        fpath = raw[1:].strip()
        p = Path(fpath)
        if not p.exists() or not p.is_file():
            return None, {"ok": False, "code": "STEPS_FILE_NOT_FOUND", "error": f"Steps file not found: {fpath}"}
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": f"Invalid JSON in '{fpath}': {exc}"}
        if not isinstance(data, list):
            return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": "Batch steps JSON must be a list."}
        return data, None

    # Support legacy plain file path passed via --steps path/to/steps.json
    if not raw.startswith("[") and not raw.startswith("{"):
        p = Path(raw)
        if p.exists() and p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": f"Invalid JSON in '{raw}': {exc}"}
            if not isinstance(data, list):
                return None, {"ok": False, "code": "INVALID_STEPS_JSON", "error": "Batch steps JSON must be a list."}
            return data, None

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
    payload = out
    if compact:
        if is_v3_envelope(out):
            if out.get("ok") is True:
                raw_data = out.get("data") or {}
                compacted_data = {
                    k: v
                    for k, v in raw_data.items()
                    if k in _REQUIRED_CORE_KEYS or (k not in _COMPACT_DROP_KEYS and v is not None)
                }
                payload = {
                    "ok": True,
                    "request_id": out["request_id"],
                    "data": compacted_data,
                    "warnings": list(out.get("warnings") or []),
                }
            else:
                payload = dict(out)
        else:
            payload = {
                k: v
                for k, v in out.items()
                if k in _REQUIRED_CORE_KEYS or (k not in _COMPACT_DROP_KEYS and v is not None)
            }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_parser() -> argparse.ArgumentParser:
    # Subparser shared flags use SUPPRESS so flags placed before OR after the subcommand never overwrite each other
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--debug", action="store_true", default=argparse.SUPPRESS, help="Enable HUD telemetry for this command.")
    common.add_argument("--cdp-port", type=int, default=argparse.SUPPRESS, help="Explicit browser CDP debugging port.")
    common.add_argument("--cdp-url", type=str, default=argparse.SUPPRESS, help="Explicit browser CDP HTTP or WebSocket URL.")
    common.add_argument("--compact", action="store_true", default=argparse.SUPPRESS, help="Emit compact concise JSON output.")
    common.add_argument("--policy", choices=["auto", "strict"], default=argparse.SUPPRESS, help="Execution policy gate ('auto' or 'strict').")
    common.add_argument("--approve-tools", action="store_true", default=argparse.SUPPRESS, help="Approve mutating/uncertain tools under strict policy.")
    common.add_argument("--idempotency-key", type=str, default=argparse.SUPPRESS, help="Caller-supplied idempotency key for safe replay.")
    common.add_argument("--state-id", type=str, default=argparse.SUPPRESS, help="Snapshot state_id for stale-state verification.")
    common.add_argument("--request-id", type=str, default=argparse.SUPPRESS, help="Caller-supplied request_id for tracing.")
    common.add_argument("--include-cursor", action="store_true", default=argparse.SUPPRESS, help="Composite cursor onto vision snapshots.")

    parser = argparse.ArgumentParser(
        prog="antigravity-control",
        description="Fast hybrid Windows & Browser control CLI backed by a Warm Daemon.",
    )
    parser.add_argument("--debug", action="store_true", default=False, help="Enable HUD telemetry for this command.")
    parser.add_argument("--cdp-port", type=int, default=None, help="Explicit browser CDP debugging port.")
    parser.add_argument("--cdp-url", type=str, default=None, help="Explicit browser CDP HTTP or WebSocket URL.")
    parser.add_argument("--compact", action="store_true", default=False, help="Emit compact concise JSON output.")
    parser.add_argument("--policy", choices=["auto", "strict"], default="auto", help="Execution policy gate ('auto' or 'strict').")
    parser.add_argument("--approve-tools", action="store_true", default=False, help="Approve mutating/uncertain tools under strict policy.")
    parser.add_argument("--idempotency-key", type=str, default=None, help="Caller-supplied idempotency key for safe replay.")
    parser.add_argument("--state-id", type=str, default=None, help="Snapshot state_id for stale-state verification.")
    parser.add_argument("--request-id", type=str, default=None, help="Caller-supplied request_id for tracing.")
    parser.add_argument("--include-cursor", action="store_true", default=False, help="Composite cursor onto vision snapshots.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", parents=[common], help="Inspect DPI, monitors, browsers, OCR, UIA, and daemon latency.")

    p_mcp = sub.add_parser("mcp", parents=[common], help="Run Agent-Eye pure-stdlib JSON-RPC 2.0 MCP server over stdio.")
    p_mcp.add_argument("--mode", choices=["full", "lazy"], default="full", help="Tool disclosure mode ('full' or 'lazy').")

    p_daemon = sub.add_parser("daemon", parents=[common], help="Manage background Warm Daemon.")
    p_daemon.add_argument("action", choices=["start", "stop", "status", "restart"])

    p_tray = sub.add_parser("tray", parents=[common], help="Manage lightweight native Windows System Tray companion.")
    p_tray.add_argument("action", choices=["start", "stop", "status"])

    p_snap = sub.add_parser("snapshot", parents=[common], help="Capture DOM refs (dom), UIA tree (tree), Vision screenshot, or smart auto.")
    p_snap.add_argument("--monitor", type=int, default=0)
    p_snap.add_argument("--window", type=str, default=None)
    p_snap.add_argument("--mode", choices=["auto", "dom", "tree", "vision"], default="vision")
    p_snap.add_argument("--no-grid", action="store_true")
    p_snap.add_argument("--save-raw", action="store_true")
    p_snap.add_argument("--max-elements", type=int, default=150)
    p_snap.add_argument("--max-depth", type=int, default=8)
    p_snap.add_argument("--out", type=str, default=None)

    def _add_click_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--ref", type=str, default=None, help="Cached snapshot element ref (e.g. b1 or e1).")
        p.add_argument("--text", type=str, default=None)
        p.add_argument("--selector", type=str, default=None)
        p.add_argument("--title", type=str, default=None)
        p.add_argument("--x", type=float, default=None)
        p.add_argument("--y", type=float, default=None)
        p.add_argument("--monitor", type=int, default=0)
        p.add_argument("--button", choices=["left", "right", "middle"], default="left")
        p.add_argument("--clicks", type=int, default=1)
        p.add_argument("--human", action="store_true")
        p.add_argument("--no-restore-cursor", action="store_true")
        p.add_argument("--no-snapshot-on-fail", action="store_true")

    p_click = sub.add_parser("click", parents=[common], help="Click via smart capability routing (Ref/CDP/UIA/OCR/Vision).")
    _add_click_args(p_click)

    p_dclick = sub.add_parser("double_click", parents=[common], help="Double-click via smart routing.")
    _add_click_args(p_dclick)

    p_rclick = sub.add_parser("right_click", parents=[common], help="Right-click via smart routing.")
    _add_click_args(p_rclick)

    p_drag = sub.add_parser("drag", parents=[common], help="Single-stroke Bezier drag with verify & micro-correction.")
    p_drag.add_argument("--x1", type=float, required=True)
    p_drag.add_argument("--y1", type=float, required=True)
    p_drag.add_argument("--x2", type=float, required=True)
    p_drag.add_argument("--y2", type=float, required=True)
    p_drag.add_argument("--monitor", type=int, default=0)
    p_drag.add_argument("--turbo", action="store_true")
    p_drag.add_argument("--human", action="store_true")
    p_drag.add_argument("--no-verify", action="store_true")

    p_type = sub.add_parser("type", parents=[common], help="Input Unicode/Vietnamese text cleanly.")
    p_type.add_argument("--text", type=str, required=True)
    p_type.add_argument("--ref", type=str, default=None)
    p_type.add_argument("--selector", type=str, default=None)
    p_type.add_argument("--title", type=str, default=None)
    p_type.add_argument("--human", action="store_true")
    p_type.add_argument("--no-clipboard", action="store_true")
    p_type.add_argument("--enter", action="store_true")

    p_fill = sub.add_parser("fill", parents=[common], help="Clear and fill an input/textarea via CDP (React/Vue/Angular compatible) or UIA ref.")
    p_fill.add_argument("--selector", type=str, default=None)
    p_fill.add_argument("--ref", type=str, default=None)
    p_fill.add_argument("--text", type=str, required=True)
    p_fill.add_argument("--no-clear", action="store_true")
    p_fill.add_argument("--enter", action="store_true")
    p_fill.add_argument("--title", type=str, default=None)

    p_hover = sub.add_parser("hover", parents=[common], help="Hover over an element (--ref/--selector) or coordinates (--x/--y).")
    p_hover.add_argument("--selector", type=str, default=None)
    p_hover.add_argument("--ref", type=str, default=None)
    p_hover.add_argument("--x", type=float, default=None)
    p_hover.add_argument("--y", type=float, default=None)
    p_hover.add_argument("--monitor", type=int, default=0)
    p_hover.add_argument("--title", type=str, default=None)

    p_select = sub.add_parser("select", parents=[common], help="Select an option in a browser <select> by --value or --label.")
    p_select.add_argument("--selector", type=str, default=None)
    p_select.add_argument("--ref", type=str, default=None)
    p_select.add_argument("--value", type=str, default=None)
    p_select.add_argument("--label", type=str, default=None)

    p_press = sub.add_parser("press", parents=[common], help="Press a key or key combo (e.g. Enter, Escape, Tab, Control+a).")
    p_press.add_argument("--key", type=str, required=True)
    p_press.add_argument("--title", type=str, default=None)
    p_press.add_argument("--force", action="store_true")

    p_hotkey = sub.add_parser("hotkey", parents=[common], help="Send hardware scan-code hotkey combination.")
    p_hotkey.add_argument("--keys", type=str, required=True)
    p_hotkey.add_argument("--title", type=str, default=None)
    p_hotkey.add_argument("--force", action="store_true")

    p_scroll = sub.add_parser("scroll", parents=[common], help="Scroll horizontally or vertically (supports --ref / --selector).")
    p_scroll.add_argument("--dy", type=int, default=None)
    p_scroll.add_argument("--dx", type=int, default=None)
    p_scroll.add_argument("--delta-y", type=int, default=None)
    p_scroll.add_argument("--delta-x", type=int, default=None)
    p_scroll.add_argument("--x", type=float, default=None)
    p_scroll.add_argument("--y", type=float, default=None)
    p_scroll.add_argument("--monitor", type=int, default=0)
    p_scroll.add_argument("--ref", type=str, default=None)
    p_scroll.add_argument("--selector", type=str, default=None)
    p_scroll.add_argument("--title", type=str, default=None)

    p_extract = sub.add_parser("extract", parents=[common], help="Extract DOM text, UIA text, or WinRT OCR lines.")
    p_extract.add_argument("--ref", type=str, default=None)
    p_extract.add_argument("--selector", type=str, default=None)
    p_extract.add_argument("--title", type=str, default=None)
    p_extract.add_argument("--monitor", type=int, default=0)
    p_extract.add_argument("--ocr", action="store_true")
    p_extract.add_argument("--image", type=str, default=None)

    p_uia = sub.add_parser("uia_action", parents=[common], help="Execute a pattern-authorized Windows UIA control action.")
    p_uia.add_argument("--ref", type=str, required=True)
    p_uia.add_argument("--op", type=str, required=True)
    p_uia.add_argument("--value", type=str, default=None)
    p_uia.add_argument("--title", type=str, default=None)
    p_uia.add_argument("--hwnd", type=int, default=None)

    p_browser = sub.add_parser("open_browser", parents=[common], help="Launch Chrome/Edge/Brave with persistent automation profile & CDP.")
    p_browser.add_argument("--url", type=str, default="about:blank")
    p_browser.add_argument("--browser", choices=["chrome", "edge", "brave", "auto"], default="auto")
    p_browser.add_argument("--port", type=int, default=9222)
    p_browser.add_argument("--headless", action="store_true")

    p_nav = sub.add_parser("navigate", parents=[common], help="Navigate active browser tab to URL via CDP.")
    p_nav.add_argument("--url", type=str, required=True)
    p_nav.add_argument("--wait-until", choices=["load", "domcontentloaded", "none"], default="load")
    p_nav.add_argument("--timeout-ms", type=int, default=10000)

    sub.add_parser("back", parents=[common], help="Navigate backward in active browser tab.")
    sub.add_parser("forward", parents=[common], help="Navigate forward in active browser tab.")

    p_reload = sub.add_parser("reload", parents=[common], help="Reload active browser tab.")
    p_reload.add_argument("--ignore-cache", action="store_true")
    p_reload.add_argument("--wait-until", choices=["load", "domcontentloaded", "none"], default="load")
    p_reload.add_argument("--timeout-ms", type=int, default=10000)

    p_tabs = sub.add_parser("tabs", parents=[common], help="List, create, switch, or close browser tabs via CDP.")
    p_tabs.add_argument("--new", type=str, nargs="?", const="about:blank", default=None, help="Open a new tab with optional URL.")
    p_tabs.add_argument("--switch", type=str, default=None, help="Switch active tab by target ID, 0-based index, or title/URL query.")
    p_tabs.add_argument("--close", type=str, nargs="?", const="", default=None, help="Close tab by ID/index/query (or active tab if omitted).")

    p_dl = sub.add_parser("downloads", parents=[common], help="Inspect CDP downloads or configure download directory.")
    p_dl.add_argument("action", choices=["list", "status", "progress", "set_dir"])
    p_dl.add_argument("--guid", type=str, default=None)
    p_dl.add_argument("--dir", type=str, default=None)

    p_ctx = sub.add_parser("context", parents=[common], help="Create, list, or close isolated CDP browser contexts.")
    p_ctx.add_argument("action", choices=["create", "list", "close"])
    p_ctx.add_argument("--context-id", type=str, default=None)
    p_ctx.add_argument("--proxy", type=str, default=None)
    p_ctx.add_argument("--url", type=str, default=None)
    p_ctx.add_argument("--dispose-on-detach", action="store_true")

    p_cclip = sub.add_parser("cdp_clipboard", parents=[common], help="Read or write browser clipboard via CDP.")
    p_cclip.add_argument("action", choices=["get", "set"])
    p_cclip.add_argument("--text", type=str, default="")

    p_eval = sub.add_parser("eval", parents=[common], help="Evaluate JavaScript expression in active browser tab via CDP.")
    p_eval.add_argument("--expr", type=str, required=True)

    p_bshot = sub.add_parser("browser_screenshot", parents=[common], help="Capture background-safe browser PNG via CDP Page.captureScreenshot.")
    p_bshot.add_argument("--out", type=str, default=None)
    p_bshot.add_argument("--full-page", action="store_true")

    p_term = sub.add_parser("terminal_run", parents=[common], help="Run managed shell/process commands or inspect/cancel operations.")
    p_term.add_argument("--command", dest="shell_command", type=str, default=None)
    p_term.add_argument("--cwd", type=str, default=None)
    p_term.add_argument("--shell", action="store_true")
    p_term.add_argument("--timeout-s", type=float, default=None)
    p_term.add_argument("--background", action="store_true")
    p_term.add_argument("--action", choices=["run", "status", "list", "cancel"], default="run")
    p_term.add_argument("--operation-id", type=str, default=None)
    p_term.add_argument("--offset", type=int, default=0)
    p_term.add_argument("--limit", type=int, default=6000)

    p_opst = sub.add_parser("op_status", parents=[common], help="Read status and paged output for a terminal operation.")
    p_opst.add_argument("--operation-id", type=str, required=True)
    p_opst.add_argument("--offset", type=int, default=0)
    p_opst.add_argument("--limit", type=int, default=6000)

    sub.add_parser("op_list", parents=[common], help="List active and recent terminal operations.")

    p_opcx = sub.add_parser("op_cancel", parents=[common], help="Cancel a running terminal operation tree.")
    p_opcx.add_argument("--operation-id", type=str, required=True)

    p_fread = sub.add_parser("file_read", parents=[common], help="Safely read a UTF-8 file with paging and symlink protection.")
    p_fread.add_argument("--path", type=str, required=True)
    p_fread.add_argument("--base-dir", type=str, default=None)
    p_fread.add_argument("--offset", type=int, default=0)
    p_fread.add_argument("--limit", type=int, default=65536)

    p_fwrite = sub.add_parser("file_write", parents=[common], help="Atomically write a file with explicit overwrite protection.")
    p_fwrite.add_argument("--path", type=str, required=True)
    p_fwrite.add_argument("--content", type=str, default=None)
    p_fwrite.add_argument("--content-file", type=str, default=None)
    p_fwrite.add_argument("--base-dir", type=str, default=None)
    p_fwrite.add_argument("--overwrite", action="store_true")
    p_fwrite.add_argument("--mkdirs", action="store_true")

    p_fcopy = sub.add_parser("file_copy", parents=[common], help="Safely copy a file with explicit overwrite protection.")
    p_fcopy.add_argument("--src", type=str, required=True)
    p_fcopy.add_argument("--dst", type=str, required=True)
    p_fcopy.add_argument("--base-dir", type=str, default=None)
    p_fcopy.add_argument("--overwrite", action="store_true")

    p_fmove = sub.add_parser("file_move", parents=[common], help="Safely move a file with explicit overwrite protection.")
    p_fmove.add_argument("--src", type=str, required=True)
    p_fmove.add_argument("--dst", type=str, required=True)
    p_fmove.add_argument("--base-dir", type=str, default=None)
    p_fmove.add_argument("--overwrite", action="store_true")

    p_flist = sub.add_parser("file_list", parents=[common], help="Safely list directory entries without following symlinks.")
    p_flist.add_argument("--path", type=str, default=".")
    p_flist.add_argument("--base-dir", type=str, default=None)
    p_flist.add_argument("--max-entries", type=int, default=200)

    p_ev = sub.add_parser("events", parents=[common], help="Query integrity-scoped audit events.")
    p_ev.add_argument("--after-seq", type=int, default=0)
    p_ev.add_argument("--limit", type=int, default=100)
    p_ev.add_argument("--cmd", type=str, default=None)
    p_ev.add_argument("--ok", type=_parse_opt_bool, default=None)
    p_ev.add_argument("--filter-request-id", type=str, default=None)

    p_tr = sub.add_parser("trace", parents=[common], help="Trace all audit events for a specific request_id.")
    p_tr.add_argument("--target-request-id", type=str, required=True)

    sub.add_parser("stats", parents=[common], help="Return integrity-scoped audit ledger statistics.")

    p_rec = sub.add_parser("recall_context", parents=[common], help="Page through an archived context handoff file.")
    p_rec.add_argument("--archive-id", type=str, required=True)
    p_rec.add_argument("--offset", type=int, default=0)
    p_rec.add_argument("--limit", type=int, default=6000)

    sub.add_parser("list_archives", parents=[common], help="List archived context compaction bundles.")

    p_cmp = sub.add_parser("compact", parents=[common], help="Archive recent audit events and produce a 5-section handoff.")
    p_cmp.add_argument("--objective", type=str, default="")
    p_cmp.add_argument("--summary-file", type=str, default=None)
    p_cmp.add_argument("--max-events", type=int, default=200)

    p_batch = sub.add_parser("batch", parents=[common], help="Execute a multi-step action pipeline in one call.")
    p_batch.add_argument("--steps", type=str, default=None, help="JSON array string, @path/to/steps.json, or path to .json file.")
    p_batch.add_argument("--steps-file", type=str, default=None, help="Path to JSON file containing batch steps array.")
    p_batch.add_argument("--continue-on-error", action="store_true")

    p_hud = sub.add_parser("hud", parents=[common], help="Control optional click-through Visual Debug HUD.")
    p_hud.add_argument("action", choices=["on", "off", "status", "demo"])

    p_wins = sub.add_parser("windows", parents=[common], help="List visible windows with category and integrity metadata.")
    p_wins.add_argument("--title", type=str, default=None)
    p_wins.add_argument("--process", type=str, default=None)

    p_launch = sub.add_parser("launch", parents=[common], help="Launch an application executable and optionally wait for its window.")
    p_launch.add_argument("--target", type=str, required=True)
    p_launch.add_argument("--args", type=str, default="")
    p_launch.add_argument("--wait-title", type=str, default=None)
    p_launch.add_argument("--timeout-ms", type=int, default=4000)

    p_focus = sub.add_parser("focus", parents=[common], help="Focus and restore a window by title or hwnd.")
    p_focus.add_argument("--title", type=str, default=None)
    p_focus.add_argument("--hwnd", type=int, default=None)

    p_close = sub.add_parser("close", parents=[common], help="Safely close a window (refuses protected OS/shell processes).")
    p_close.add_argument("--title", type=str, default=None)
    p_close.add_argument("--hwnd", type=int, default=None)

    p_wait = sub.add_parser("wait", parents=[common], help="Wait for window title, OCR text, browser selector, or URL substring.")
    p_wait.add_argument("--window", type=str, default=None)
    p_wait.add_argument("--text", type=str, default=None)
    p_wait.add_argument("--selector", type=str, default=None)
    p_wait.add_argument("--url", type=str, default=None)
    p_wait.add_argument("--monitor", type=int, default=0)
    p_wait.add_argument("--timeout-ms", type=int, default=3000)

    p_clip = sub.add_parser("clipboard", parents=[common], help="Read, write, or clear the Windows clipboard.")
    p_clip.add_argument("action", choices=["get", "set", "clear"])
    p_clip.add_argument("--text", type=str, default="")

    return parser


def main(argv: list[str] | None = None) -> int:
    t_start = time.perf_counter()
    parser = build_parser()
    args = parser.parse_args(argv)
    debug = bool(getattr(args, "debug", False))
    compact = bool(getattr(args, "compact", False))
    policy = str(getattr(args, "policy", "auto") or "auto")
    approve_tools = bool(getattr(args, "approve_tools", False))
    idempotency_key = getattr(args, "idempotency_key", None)
    state_id = getattr(args, "state_id", None)
    request_id = getattr(args, "request_id", None)
    include_cursor = bool(getattr(args, "include_cursor", False))

    if args.command == "mcp":
        from scripts.mcp_server import run_mcp_server

        return int(
            run_mcp_server(
                mode=args.mode,
                policy=policy,
                approve_tools=approve_tools,
            )
        )

    if args.command == "daemon":
        out = _handle_daemon_cmd(args.action, request_id=request_id)
        out = _attach_cli_ms(out, round((time.perf_counter() - t_start) * 1000.0, 2), request_id=request_id)
        print(_format_output(out, compact=compact))
        return exit_code_for(out)

    if args.command == "tray":
        out = _handle_tray_cmd(args.action, request_id=request_id)
        out = _attach_cli_ms(out, round((time.perf_counter() - t_start) * 1000.0, 2), request_id=request_id)
        print(_format_output(out, compact=compact))
        return exit_code_for(out)

    cmd = args.command
    payload_args: dict[str, Any] = vars(args).copy()
    payload_args.pop("command", None)
    payload_args.pop("debug", None)
    payload_args.pop("compact", None)
    payload_args.pop("policy", None)
    payload_args.pop("approve_tools", None)
    payload_args.pop("idempotency_key", None)
    payload_args.pop("state_id", None)
    payload_args.pop("request_id", None)
    payload_args.pop("include_cursor", None)

    if policy != "auto":
        payload_args["policy"] = policy
    if approve_tools:
        payload_args["approve_tools"] = True
    if idempotency_key is not None:
        payload_args["idempotency_key"] = idempotency_key
    if state_id is not None:
        payload_args["state_id"] = state_id
    if request_id is not None:
        payload_args["request_id"] = request_id
    if include_cursor:
        payload_args["include_cursor"] = True

    if cmd == "double_click":
        cmd = "click"
        payload_args["clicks"] = 2
    elif cmd == "right_click":
        cmd = "click"
        payload_args["button"] = "right"
    elif cmd == "batch":
        steps_list, err = _load_batch_steps(payload_args.pop("steps", None), payload_args.pop("steps_file", None))
        if err is not None:
            out = _attach_cli_ms(err, round((time.perf_counter() - t_start) * 1000.0, 2), request_id=request_id)
            print(_format_output(out, compact=compact))
            return exit_code_for(out)
        payload_args["steps"] = steps_list
    elif cmd == "terminal_run":
        shell_cmd = payload_args.pop("shell_command", None)
        if shell_cmd is not None:
            payload_args["command"] = shell_cmd
    elif cmd == "file_write":
        content_file = payload_args.pop("content_file", None)
        content_val = payload_args.get("content")
        if content_file:
            p = Path(content_file)
            if not p.exists() or not p.is_file():
                out = _attach_cli_ms(
                    err_envelope("FILE_NOT_FOUND", f"Content file not found: {content_file}", request_id=request_id),
                    round((time.perf_counter() - t_start) * 1000.0, 2),
                    request_id=request_id,
                )
                print(_format_output(out, compact=compact))
                return exit_code_for(out)
            try:
                payload_args["content"] = p.read_text(encoding="utf-8")
            except OSError as exc:
                out = _attach_cli_ms(
                    err_envelope("INVALID_PATH", f"Failed to read content file '{content_file}': {exc}", request_id=request_id),
                    round((time.perf_counter() - t_start) * 1000.0, 2),
                    request_id=request_id,
                )
                print(_format_output(out, compact=compact))
                return exit_code_for(out)
        elif content_val is None:
            out = _attach_cli_ms(
                err_envelope("INVALID_ACTION", "Provide --content or --content-file for file_write.", request_id=request_id),
                round((time.perf_counter() - t_start) * 1000.0, 2),
                request_id=request_id,
            )
            print(_format_output(out, compact=compact))
            return exit_code_for(out)

    rpc_timeout = 30.0
    if cmd == "terminal_run" and payload_args.get("timeout_s") is not None:
        try:
            rpc_timeout = max(30.0, float(payload_args["timeout_s"]) + 10.0)
        except (TypeError, ValueError):
            pass

    # Direct RPC first — avoids pre-flight ping TCP handshake on every warm call
    out = _send_rpc_with_autostart(cmd, payload_args, debug=debug, timeout=rpc_timeout)
    out = _attach_cli_ms(out, round((time.perf_counter() - t_start) * 1000.0, 2), request_id=request_id)
    print(_format_output(out, compact=compact))
    return exit_code_for(out)


if __name__ == "__main__":
    raise SystemExit(main())
