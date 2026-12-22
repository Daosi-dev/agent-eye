"""Persistent Warm Daemon over authenticated 127.0.0.1 TCP_NODELAY socket."""

from __future__ import annotations

import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
from typing import Any

from scripts.contracts import (
    SCHEMA_VERSION,
    err_envelope,
    new_request_id,
    normalize_to_v3,
    ok_envelope,
)
from scripts.win32_core import (
    enable_dpi_awareness,
    get_integrity_tag,
    get_process_integrity_level,
    get_state_dir,
)

enable_dpi_awareness()


def get_session_key_path(tag: str | None = None) -> Path:
    t = tag or get_integrity_tag()
    return get_state_dir() / f"session_{t}.key"


def get_daemon_info_path(tag: str | None = None) -> Path:
    t = tag or get_integrity_tag()
    return get_state_dir() / f"daemon_{t}.json"


def _attach_daemon_ms(resp: dict[str, Any], elapsed_ms: float) -> dict[str, Any]:
    out = normalize_to_v3(resp)
    if out.get("ok") is True:
        data = dict(out.get("data") or {})
        data["daemon_ms"] = elapsed_ms
        out["data"] = data
    else:
        err = dict(out.get("error") or {})
        details = dict(err.get("details") or {})
        details["daemon_ms"] = elapsed_ms
        err["details"] = details
        out["error"] = err
    return out


def ensure_session_key(tag: str | None = None) -> str:
    t = tag or get_integrity_tag()
    key_path = get_session_key_path(t)
    if key_path.exists():
        val = key_path.read_text(encoding="utf-8-sig").strip()
        if len(val) >= 32:
            return val
    val = secrets.token_hex(32)
    key_path.write_text(val, encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return val
    # Restrict ACL strictly by integrity level
    try:
        if t == "high":
            # Administrators (*S-1-5-32-544) & SYSTEM (*S-1-5-18) only; Medium processes cannot read
            subprocess.run(
                [
                    "icacls",
                    str(key_path),
                    "/inheritance:r",
                    "/grant:r",
                    "*S-1-5-32-544:(R,W)",
                    "/grant:r",
                    "*S-1-5-18:(F)",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=0x08000000,
            )
        else:
            username = os.environ.get("USERNAME", "")
            if username:
                subprocess.run(
                    ["icacls", str(key_path), "/inheritance:r", "/grant:r", f"{username}:(R,W)"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    creationflags=0x08000000,
                )
    except Exception:
        pass
    return val


class _DaemonServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: Any,
        router: Any,
        session_key: str,
        integrity_tag: str = "medium",
    ):
        self.router = router
        self.session_key = session_key
        self.integrity_tag = integrity_tag
        self.started_at = time.time()
        self.shutdown_event = threading.Event()
        super().__init__(server_address, handler_cls)


class _RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        while True:
            raw = self.rfile.readline(4 * 1024 * 1024)
            if not raw:
                break
            t0 = time.perf_counter()
            try:
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValueError("Request payload must be a JSON object.")
            except Exception as exc:
                self._send(
                    _attach_daemon_ms(
                        err_envelope("INVALID_JSON", str(exc)),
                        round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                )
                continue

            req_args = req.get("args") if isinstance(req.get("args"), dict) else {}
            req_id = str(req.get("request_id") or req_args.get("request_id") or "").strip() or new_request_id()

            key = str(req.get("key", ""))
            if not hmac.compare_digest(key.encode("utf-8"), self.server.session_key.encode("utf-8")):
                self._send(
                    _attach_daemon_ms(
                        err_envelope("AUTH_FAILED", "Invalid session key.", request_id=req_id),
                        round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                )
                continue

            cmd = str(req.get("cmd", ""))
            args = dict(req_args)
            if "request_id" not in args and req.get("request_id"):
                args["request_id"] = req_id
            debug = bool(req.get("debug", False))

            if cmd == "ping":
                rid, label = get_process_integrity_level(None)
                resp: dict[str, Any] = ok_envelope(
                    {
                        "pid": os.getpid(),
                        "uptime_s": round(time.time() - self.server.started_at, 2),
                        "integrity": label,
                        "integrity_rid": rid,
                        "integrity_tag": self.server.integrity_tag,
                        "schema_version": SCHEMA_VERSION,
                    },
                    request_id=req_id,
                )
            elif cmd == "shutdown":
                resp = _attach_daemon_ms(
                    ok_envelope({"message": "Daemon shutting down."}, request_id=req_id),
                    round((time.perf_counter() - t0) * 1000.0, 2),
                )
                self._send(resp)
                self.server.shutdown_event.set()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            else:
                try:
                    if hasattr(self.server.router, "execute"):
                        resp = self.server.router.execute(cmd, args, debug=debug)
                    else:
                        resp = self.server.router.dispatch(cmd, args, debug=debug)
                except Exception as exc:
                    resp = err_envelope(
                        "INTERNAL_ERROR",
                        str(exc),
                        request_id=req_id,
                        details={"exception_type": type(exc).__name__},
                    )

            resp = _attach_daemon_ms(resp, round((time.perf_counter() - t0) * 1000.0, 2))
            self._send(resp)

    def _send(self, payload: dict[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.wfile.write(data)
        self.wfile.flush()


def _prewarm_engines(shutdown_event: threading.Event | None = None) -> dict[str, bool]:
    """Warm UIA COM client and persistent WinRT OCR worker cleanly in the background."""
    warmed = {"uia": False, "ocr": False}
    if shutdown_event is not None and shutdown_event.is_set():
        return warmed

    try:
        from scripts.engines import tier2_uia

        warm_uia = getattr(tier2_uia, "warm_uia_client", None)
        if callable(warm_uia):
            warmed["uia"] = bool(warm_uia())
    except Exception:
        pass

    if shutdown_event is not None and shutdown_event.is_set():
        return warmed

    try:
        from scripts.engines import tier25_ocr

        warm_ocr = getattr(tier25_ocr, "warm_ocr_worker", None)
        if callable(warm_ocr):
            warmed["ocr"] = bool(warm_ocr())
    except Exception:
        pass

    return warmed


def _start_prewarm_thread(shutdown_event: threading.Event | None = None) -> threading.Thread:
    """Spawn a non-blocking daemon thread to pre-warm UIA and WinRT OCR engines."""
    t = threading.Thread(
        target=_prewarm_engines,
        args=(shutdown_event,),
        name="daemon-prewarm",
        daemon=True,
    )
    t.start()
    return t


def run_daemon(port: int = 0) -> None:
    try:
        from scripts.engines import tier1_browser
    except ImportError:
        tier1_browser = None  # type: ignore[assignment]
    from scripts.fallback_router import FallbackRouter

    tag = get_integrity_tag()
    state_dir = get_state_dir()
    session_key = ensure_session_key(tag)
    router = FallbackRouter(integrity_tag=tag, state_dir=state_dir)
    server = _DaemonServer(("127.0.0.1", port), _RequestHandler, router, session_key, integrity_tag=tag)
    actual_port = int(server.server_address[1])

    info_path = get_daemon_info_path(tag)
    info_path.write_text(
        json.dumps(
            {
                "host": "127.0.0.1",
                "port": actual_port,
                "pid": os.getpid(),
                "integrity_tag": tag,
                "schema_version": SCHEMA_VERSION,
                "python": sys.executable,
                "started_at": time.time(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Non-blocking pre-warm right after socket bind so CLI ping returns immediately
    _start_prewarm_thread(server.shutdown_event)

    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.shutdown_event.set()
        try:
            if hasattr(router, "shutdown"):
                router.shutdown()
            else:
                router.close()
        except Exception:
            pass
        try:
            if tier1_browser is not None:
                close_pool = getattr(tier1_browser, "close_cdp_pool", None)
                if callable(close_pool):
                    close_pool()
        except Exception:
            pass
        try:
            if info_path.exists():
                cur = json.loads(info_path.read_text(encoding="utf-8"))
                if cur.get("pid") == os.getpid():
                    info_path.unlink(missing_ok=True)
        except Exception:
            pass
        server.server_close()


if __name__ == "__main__":
    p = int(os.environ.get("AGY_DAEMON_PORT", "0"))
    run_daemon(p)
