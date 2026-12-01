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

_CACHED_INTEGRITY_TAG: str | None = None
_KERNEL32: Any | None = None

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_RPC_CONNECT_TIMEOUT_S = 0.35

_COMPACT_DROP_KEYS = frozenset({"monitors", "desktop_environment", "cdp_pool", "browsers_installed"})
_REQUIRED_CORE_KEYS = frozenset({"ok", "tier", "elapsed_ms", "code", "error"})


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

    creation_flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [_python_for_daemon(), "-m", "scripts.bridge_daemon"],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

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
    try:
        return _send_rpc(cmd, args, debug=debug, timeout=timeout)
    except (ConnectionError, OSError):
        if not _ensure_daemon_running():
            return {"ok": False, "code": "DAEMON_UNAVAILABLE", "error": "Could not start or reach bridge_daemon."}
        try:
            return _send_rpc(cmd, args, debug=debug, timeout=timeout)
        except Exception as exc:
            return {"ok": False, "code": "RPC_ERROR", "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "code": "RPC_ERROR", "error": str(exc)}


def _handle_daemon_cmd(action: str) -> dict[str, Any]:
    if action == "status":
        try:
            t0 = time.perf_counter()
            resp = _send_rpc("ping", {}, timeout=1.0)
            resp["ipc_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            resp["running"] = True
            return resp
        except Exception:
            return {"ok": True, "running": False}
    if action == "start":
        t0 = time.perf_counter()
        resp = _ensure_daemon_running()
        if not resp:
            return {"ok": False, "code": "DAEMON_START_FAILED", "error": "Timed out starting bridge_daemon."}
        resp["running"] = True
        resp["start_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return resp
    if action == "stop":
        try:
            return _send_rpc("shutdown", {}, timeout=2.0)
        except Exception:
            return {"ok": True, "message": "Daemon was not running."}
    if action == "restart":
        _handle_daemon_cmd("stop")
        time.sleep(0.1)
        return _handle_daemon_cmd("start")
    return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown daemon action: {action}"}


def _handle_tray_cmd(action: str) -> dict[str, Any]:
    """Lazily wire `cli.py tray start|stop|status` to scripts.tray_icon."""
    from scripts.tray_icon import tray_start, tray_status, tray_stop

    if action == "start":
        return tray_start()
    if action == "stop":
        return tray_stop()
    if action == "status":
        return tray_status()
    return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown tray action: {action}"}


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


def _format_output(out: dict[str, Any], compact: bool = False) -> str:
    payload = out
    if compact:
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

    parser = argparse.ArgumentParser(
        prog="antigravity-control",
        description="Fast hybrid Windows & Browser control CLI backed by a Warm Daemon.",
    )
    parser.add_argument("--debug", action="store_true", default=False, help="Enable HUD telemetry for this command.")
    parser.add_argument("--cdp-port", type=int, default=None, help="Explicit browser CDP debugging port.")
    parser.add_argument("--cdp-url", type=str, default=None, help="Explicit browser CDP HTTP or WebSocket URL.")
    parser.add_argument("--compact", action="store_true", default=False, help="Emit compact concise JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", parents=[common], help="Inspect DPI, monitors, browsers, OCR, UIA, and daemon latency.")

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

    p_eval = sub.add_parser("eval", parents=[common], help="Evaluate JavaScript expression in active browser tab via CDP.")
    p_eval.add_argument("--expr", type=str, required=True)

    p_bshot = sub.add_parser("browser_screenshot", parents=[common], help="Capture background-safe browser PNG via CDP Page.captureScreenshot.")
    p_bshot.add_argument("--out", type=str, default=None)
    p_bshot.add_argument("--full-page", action="store_true")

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

    if args.command == "daemon":
        out = _handle_daemon_cmd(args.action)
        out["cli_total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
        print(_format_output(out, compact=compact))
        return 0 if out.get("ok") else 1

    if args.command == "tray":
        out = _handle_tray_cmd(args.action)
        out["cli_total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
        print(_format_output(out, compact=compact))
        return 0 if out.get("ok") else 1

    cmd = args.command
    payload_args: dict[str, Any] = vars(args).copy()
    payload_args.pop("command", None)
    payload_args.pop("debug", None)
    payload_args.pop("compact", None)

    if cmd == "double_click":
        cmd = "click"
        payload_args["clicks"] = 2
    elif cmd == "right_click":
        cmd = "click"
        payload_args["button"] = "right"
    elif cmd == "batch":
        steps_list, err = _load_batch_steps(payload_args.pop("steps", None), payload_args.pop("steps_file", None))
        if err is not None:
            err["cli_total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
            print(_format_output(err, compact=compact))
            return 1
        payload_args["steps"] = steps_list

    # Direct RPC first — avoids pre-flight ping TCP handshake on every warm call
    out = _send_rpc_with_autostart(cmd, payload_args, debug=debug)
    out["cli_total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
    print(_format_output(out, compact=compact))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
