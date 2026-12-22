"""Tier 1 CDP endpoint discovery, persistent WebSocket pooling, and nav generations."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import select
import socket
import sys
import threading
import time
from typing import Any, Callable
import urllib.parse
import urllib.request

try:
    from websockets.sync.client import connect as ws_connect
except ImportError:
    ws_connect = None  # type: ignore[assignment]

from scripts.win32_core import get_state_dir
from .extras import BrowserContextTracker, DownloadTracker

GATE_MARKERS: tuple[str, ...] = (
    "verify you are human", "just a moment...", "attention required! | cloudflare",
    "g-recaptcha", "h-captcha", "cf-turnstile", "security check", "are you a robot",
)
DEFAULT_CDP_PORTS: tuple[int, ...] = (9222, 9229, 9333)
NEGATIVE_PROBE_TTL_S: float = 2.0
PORT_PROBE_TIMEOUT_S: float = 0.04
DOM_REF_TTL_S: float = 120.0
_EXCLUDED_PAGE_PREFIXES = ("devtools://", "chrome-extension://", "edge-extension://", "chrome-untrusted://")
_LOCAL_SCHEMES = ("about:", "data:", "chrome:", "edge:", "file:")

_CACHE_LOCK = threading.RLock()
_NEGATIVE_PROBE_CACHE: dict[str, float] = {}
_ACTIVE_LOCK = threading.RLock()
_ACTIVE_TARGET_ID: str | None = None
_ACTIVE_TARGET_WS: str | None = None
_ACTIVE_ENDPOINT_META: dict[str, Any] | None = None
_NAV_GEN_LOCK = threading.RLock()
_NAV_GENERATIONS: dict[str, int] = {}


def _facade_attr(name: str, default: Any) -> Any:
    """Resolve via scripts.engines.tier1_browser if loaded so unittest patches apply."""
    mod = sys.modules.get("scripts.engines.tier1_browser")
    return getattr(mod, name, default) if mod is not None else default


def _ok(**kw: Any) -> dict[str, Any]:
    return {"ok": True, "tier": "tier1_browser", **kw}


def _err(code: str, error: str, **kw: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "tier": "tier1_browser", "error": error, **kw}


def _elapsed_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 2)


def _normalize_url(url: str | None, default: str = "") -> str:
    target = str(url or "").strip() or default
    return f"https://{target}" if target and "://" not in target and not target.startswith(_LOCAL_SCHEMES) else target


def set_active(target_id: str | None, ws_url: str | None, meta: dict[str, Any] | None = None, *, update_meta: bool = True) -> None:
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    with _ACTIVE_LOCK:
        _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS = target_id, ws_url
        if update_meta:
            _ACTIVE_ENDPOINT_META = meta


def clear_active_if_target(target_id: str) -> None:
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    with _ACTIVE_LOCK:
        if _ACTIVE_TARGET_ID == target_id:
            _ACTIVE_TARGET_ID = _ACTIVE_TARGET_WS = _ACTIVE_ENDPOINT_META = None


def invalidate_cdp_cache() -> None:
    """Clear negative port-probe cache and active-endpoint hint."""
    global _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE.clear()
    with _ACTIVE_LOCK:
        _ACTIVE_TARGET_WS = _ACTIVE_ENDPOINT_META = None


def _probe_open_ports(ports: list[int], host: str = "127.0.0.1", timeout_s: float = PORT_PROBE_TIMEOUT_S) -> list[int]:
    """Probe TCP ports in parallel with non-blocking sockets within timeout_s."""
    if not ports:
        return []
    pending: dict[socket.socket, int] = {}
    open_set: set[int] = set()
    in_progress = {errno.EINPROGRESS, errno.EWOULDBLOCK, 10035, 10036, 10022}
    try:
        for port in ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setblocking(False)
            try:
                err = sock.connect_ex((host, int(port)))
            except OSError:
                sock.close()
                continue
            if err == 0:
                open_set.add(int(port))
                sock.close()
            elif err in in_progress:
                pending[sock] = int(port)
            else:
                sock.close()
        deadline = time.perf_counter() + max(0.005, float(timeout_s))
        while pending and (remaining := deadline - time.perf_counter()) > 0:
            try:
                _, writable, exceptional = select.select([], list(pending), list(pending), remaining)
            except OSError:
                break
            if not writable and not exceptional:
                break
            for s in writable:
                port = pending.pop(s, None)
                try:
                    if s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0 and port is not None:
                        open_set.add(port)
                except OSError:
                    pass
                finally:
                    s.close()
            for s in exceptional:
                pending.pop(s, None)
                try:
                    s.close()
                except OSError:
                    pass
    finally:
        for s in list(pending):
            try:
                s.close()
            except OSError:
                pass
    return [p for p in ports if p in open_set]


def _probe_cdp_http(port: int, timeout: float = 0.15, host: str = "127.0.0.1", scheme: str = "http") -> list[dict[str, Any]] | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{scheme}://{host}:{port}/json/list"), timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, list) else None
    except Exception:
        return None


def _http_cdp_action(host: str, port: int, path: str, *, method: str = "GET", timeout: float = 1.0, scheme: str = "http") -> Any:
    req = urllib.request.Request(f"{scheme}://{host}:{port}{path}", method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return raw


def _filter_page_targets(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter CDP targets to visible user page tabs (excluding devtools & extensions)."""
    pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    if not pages:
        return []
    clean = [t for t in pages if not str(t.get("url", "")).lower().startswith(_EXCLUDED_PAGE_PREFIXES)]
    return clean or [t for t in pages if not str(t.get("url", "")).lower().startswith("devtools://")] or pages


def _select_active_page(pages: list[dict[str, Any]]) -> dict[str, Any]:
    global _ACTIVE_TARGET_ID
    with _ACTIVE_LOCK:
        if _ACTIVE_TARGET_ID and (hit := next((p for p in pages if p.get("id") == _ACTIVE_TARGET_ID), None)):
            return hit
        chosen = pages[0]
        _ACTIVE_TARGET_ID = str(chosen.get("id") or "") or None
        return chosen


def _collect_candidate_ports(cdp_port: int | None = None) -> list[int]:
    if cdp_port is not None:
        try:
            if (p := int(cdp_port)) > 0:
                return [p]
        except (TypeError, ValueError):
            pass
    ports: list[int] = []
    lad = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    for f in (
        get_state_dir() / "BrowserProfile" / "DevToolsActivePort",
        Path(lad) / "Google/Chrome/User Data/DevToolsActivePort",
        Path(lad) / "Microsoft/Edge/User Data/DevToolsActivePort",
        Path(lad) / "BraveSoftware/Brave-Browser/User Data/DevToolsActivePort",
    ):
        if f.exists():
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
                p = int(lines[0].strip()) if lines else 0
                if p > 0 and p not in ports:
                    ports.append(p)
            except Exception:
                pass
    return ports + [p for p in DEFAULT_CDP_PORTS if p not in ports]


def _parse_cdp_url(cdp_url: str) -> dict[str, Any]:
    raw = cdp_url.strip()
    if "://" not in raw:
        if raw.isdigit():
            return {"kind": "http", "scheme": "http", "host": "127.0.0.1", "port": int(raw)}
        raw = f"http://{raw}"
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "http").lower()
    kind = "ws" if scheme in ("ws", "wss") else "http"
    out: dict[str, Any] = {"kind": kind, "scheme": scheme, "host": parsed.hostname or "127.0.0.1", "port": parsed.port or (443 if scheme in ("https", "wss") else 80)}
    if kind == "ws":
        out["ws_url"] = raw
    return out


def find_cdp_endpoint(cdp_port: int | None = None, cdp_url: str | None = None, bypass_cache: bool = False) -> dict[str, Any] | None:
    """Discover an active CDP page endpoint via parallel non-blocking probes + 2s negative cache."""
    if cdp_url:
        parsed = _parse_cdp_url(str(cdp_url))
        if parsed["kind"] == "ws":
            ws_url = parsed["ws_url"]
            page = {"id": "direct", "type": "page", "url": "", "title": "", "webSocketDebuggerUrl": ws_url}
            return {"port": parsed["port"], "host": parsed["host"], "ws_url": ws_url, "page": page, "pages": [page]}
        host, scheme, ports = str(parsed["host"]), str(parsed["scheme"]), [int(parsed["port"])]
        cache_key = f"{scheme}://{host}:{ports[0]}"
    else:
        host, scheme, ports = "127.0.0.1", "http", _collect_candidate_ports(cdp_port)
        cache_key = f"{host}:{','.join(str(p) for p in ports)}"
    if not bypass_cache:
        with _CACHE_LOCK:
            if time.monotonic() < _NEGATIVE_PROBE_CACHE.get(cache_key, 0.0):
                return None

    probe_ports = _facade_attr("_probe_open_ports", _probe_open_ports)
    probe_http = _facade_attr("_probe_cdp_http", _probe_cdp_http)
    for port in probe_ports(ports, host=host, timeout_s=PORT_PROBE_TIMEOUT_S):
        targets = probe_http(port, timeout=0.45, host=host, scheme=scheme)
        pages = _filter_page_targets(targets) if targets else []
        if not pages:
            continue
        active = _select_active_page(pages)
        ws_url = str(active["webSocketDebuggerUrl"])
        with _CACHE_LOCK:
            _NEGATIVE_PROBE_CACHE.pop(cache_key, None)
        set_active(active.get("id"), ws_url, {
            "port": port, "host": host, "scheme": scheme, "target_id": active.get("id"),
            "ws_url": ws_url, "custom_port": cdp_port, "custom_url": cdp_url,
        })
        return {"port": port, "host": host, "scheme": scheme, "ws_url": ws_url, "page": active, "pages": pages}
    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE[cache_key] = time.monotonic() + NEGATIVE_PROBE_TTL_S
    return None


def _bump_nav_generation(*keys: str | None) -> int:
    norm = list(dict.fromkeys(s for k in keys if (s := str(k or "").strip()) and s != "direct"))
    with _NAV_GEN_LOCK:
        if not norm:
            return 0
        next_gen = max((_NAV_GENERATIONS.get(k, 0) for k in norm), default=0) + 1
        for k in norm:
            _NAV_GENERATIONS[k] = next_gen
        return next_gen


def _drop_nav_generation(*keys: str | None) -> None:
    with _NAV_GEN_LOCK:
        for k in keys:
            if (s := str(k or "").strip()) and s != "direct":
                _NAV_GENERATIONS.pop(s, None)


def get_nav_generation(cdp_url_or_target: str | None = None) -> int:
    """Return monotonic navigation/ref generation for a CDP WebSocket URL or target ID."""
    key = str(cdp_url_or_target or "").strip()
    if not key:
        with _ACTIVE_LOCK:
            cands = [_ACTIVE_TARGET_WS, _ACTIVE_TARGET_ID]
        with _NAV_GEN_LOCK:
            return max((_NAV_GENERATIONS.get(str(c), 0) for c in cands if c and str(c) != "direct"), default=0)
    with _NAV_GEN_LOCK:
        return int(_NAV_GENERATIONS.get(key, 0))


class CDPClient:
    """Thread-safe synchronous CDP WebSocket client."""

    def __init__(self, ws_url: str, timeout: float = 4.0, target_id: str | None = None,
                 event_handler: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.ws_url, self.timeout, self.target_id = ws_url, timeout, target_id
        self._msg_id, self._ws, self._lock = 0, None, threading.RLock()
        self._event_handler, self.events_received, self.last_used = event_handler, 0, time.monotonic()

    @property
    def is_open(self) -> bool:
        return self._ws is not None

    def connect(self) -> "CDPClient":
        with self._lock:
            if self._ws is None:
                connector = _facade_attr("ws_connect", ws_connect)
                if connector is None:
                    raise RuntimeError("websockets is not installed")
                self._ws = connector(self.ws_url, open_timeout=self.timeout, close_timeout=1.0)
                self.last_used = time.monotonic()
            return self

    def close(self) -> None:
        with self._lock:
            if self._ws is not None:
                try:
                    self._ws.close()
                except Exception:
                    pass
                self._ws = None

    def __enter__(self) -> "CDPClient":
        return self.connect()

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _dispatch_event(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return
        self.events_received += 1
        if self._event_handler is not None:
            try:
                self._event_handler(method, msg["params"] if isinstance(msg.get("params"), dict) else {})
            except Exception:
                pass

    def pump_events(self, timeout: float = 0.01, max_events: int = 64) -> int:
        """Non-blockingly drain buffered CDP events without disturbing active call() correlation."""
        if not self._lock.acquire(blocking=False):
            return 0
        drained = 0
        try:
            if self._ws is None:
                return 0
            first_w, next_w = max(0.001, float(timeout)), min(max(0.001, float(timeout)), 0.005)
            for idx in range(max(1, int(max_events))):
                try:
                    raw = self._ws.recv(timeout=first_w if idx == 0 else next_w)
                except (TimeoutError, IndexError):
                    break
                except (ConnectionError, OSError):
                    self.close()
                    break
                except Exception as exc:
                    if "closed" in type(exc).__name__.lower():
                        self.close()
                    break
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                    self._dispatch_event(msg)
                    drained += 1
                self.last_used = time.monotonic()
            return drained
        finally:
            self._lock.release()

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            if self._ws is None:
                raise ConnectionError("CDPClient not connected.")
            self._msg_id += 1
            req_id, eff_timeout = self._msg_id, float(timeout if timeout is not None else self.timeout)
            try:
                self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
                deadline = time.perf_counter() + eff_timeout
                while time.perf_counter() < deadline:
                    msg = json.loads(self._ws.recv(timeout=max(0.05, deadline - time.perf_counter())))
                    if isinstance(msg, dict) and msg.get("id") == req_id:
                        self.last_used = time.monotonic()
                        if "error" in msg:
                            raise RuntimeError(msg["error"].get("message", "CDP error"))
                        return msg.get("result", {})
                    if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                        self._dispatch_event(msg)
                raise TimeoutError(f"CDP call '{method}' timed out.")
            except (TimeoutError, RuntimeError):
                raise
            except Exception as exc:
                self.close()
                raise ConnectionError(f"CDP WebSocket disconnected during '{method}': {exc}") from exc

    def eval_js(self, expr: str, await_promise: bool = True, timeout: float | None = None) -> Any:
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": bool(await_promise)}, timeout=timeout)
        if (exc := res.get("exceptionDetails")):
            raise RuntimeError(str((exc.get("exception") or {}).get("description") or exc.get("text") or "JS exception"))
        return res.get("result", {}).get("value")


class CDPSessionPool:
    """Thread-safe persistent pool of CDPClient WebSockets keyed by ws_url / target_id."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, CDPClient] = {}
        self._target_to_ws: dict[str, str] = {}
        self.downloads = DownloadTracker()
        self.contexts = BrowserContextTracker()
        self._event_handlers: list[Callable[[str, dict[str, Any]], None]] = [self.downloads.handle_cdp_event]
        self.connect_count = self.reuse_count = 0

    def register_event_handler(self, handler: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if handler not in self._event_handlers:
                self._event_handlers.append(handler)

    def _dispatch_event(self, method: str, params: dict[str, Any]) -> None:
        with self._lock:
            handlers = list(self._event_handlers)
        for h in handlers:
            try:
                h(method, params)
            except Exception:
                pass

    def acquire(self, ws_url: str, target_id: str | None = None, timeout: float = 4.0) -> tuple[CDPClient, bool]:
        with self._lock:
            if (existing := self._sessions.get(ws_url)) is not None and existing.is_open:
                self.reuse_count += 1
                if target_id:
                    existing.target_id = target_id
                    self._target_to_ws[target_id] = ws_url
                return existing, True
            client = CDPClient(ws_url, timeout=timeout, target_id=target_id, event_handler=self._dispatch_event).connect()
            self._sessions[ws_url] = client
            if target_id:
                self._target_to_ws[target_id] = ws_url
            self.connect_count += 1
            return client, False

    def pump_events(self, timeout: float = 0.01, max_events: int = 64) -> int:
        with self._lock:
            clients = [(u, c) for u, c in self._sessions.items() if c.is_open]
        total, dead = 0, []
        for url, client in clients:
            total += client.pump_events(timeout=timeout, max_events=max_events)
            if not client.is_open:
                dead.append(url)
        for url in dead:
            self.evict(ws_url=url)
        return total

    def evict(self, ws_url: str | None = None, target_id: str | None = None) -> None:
        with self._lock:
            if target_id and not ws_url:
                ws_url = self._target_to_ws.pop(target_id, None)
            if ws_url:
                if (c := self._sessions.pop(ws_url, None)) is not None:
                    c.close()
                for tid in [t for t, u in self._target_to_ws.items() if u == ws_url]:
                    self._target_to_ws.pop(tid, None)

    def has_open(self, ws_url: str) -> bool:
        with self._lock:
            return (c := self._sessions.get(ws_url)) is not None and c.is_open

    def any_open_ws(self, exclude_ws: str | None = None) -> str | None:
        with self._lock:
            hit = next((u for u, c in self._sessions.items() if c.is_open and u != exclude_ws), None)
            return hit or (exclude_ws if exclude_ws and self.has_open(exclude_ws) else None)

    def close_all(self) -> None:
        with self._lock:
            for c in self._sessions.values():
                c.close()
            self._sessions.clear()
            self._target_to_ws.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {"active_sessions": sum(1 for c in self._sessions.values() if c.is_open),
                    "connect_count": self.connect_count, "reuse_count": self.reuse_count,
                    "downloads_count": len(self.downloads.list_downloads()), "tracked_contexts": self.contexts.count()}


CDP_POOL = CDPSessionPool()
DOWNLOAD_TRACKER = CDP_POOL.downloads
CONTEXT_TRACKER = CDP_POOL.contexts


def close_cdp_pool() -> None:
    """Close all pooled CDP WebSocket sessions and reset caches cleanly."""
    from .dom import DOM_REF_CACHE

    CDP_POOL.close_all()
    DOM_REF_CACHE.clear()
    DOWNLOAD_TRACKER.clear()
    CONTEXT_TRACKER.clear()
    with _NAV_GEN_LOCK:
        _NAV_GENERATIONS.clear()
    set_active(None, None, None)
    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE.clear()


def _resolve_session_target(
    *, cdp_port: int | None = None, cdp_url: str | None = None,
    preferred_ws_url: str | None = None, preferred_target_id: str | None = None, bypass_cache: bool = False,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    if preferred_ws_url and CDP_POOL.has_open(preferred_ws_url):
        return preferred_ws_url, preferred_target_id, None
    if not bypass_cache:
        with _ACTIVE_LOCK:
            meta, ws = _ACTIVE_ENDPOINT_META, _ACTIVE_TARGET_WS
            if meta and ws and CDP_POOL.has_open(ws) and meta.get("custom_port") == cdp_port and meta.get("custom_url") == cdp_url:
                return ws, meta.get("target_id"), meta
    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=bypass_cache)
    return (str(ep["page"]["webSocketDebuggerUrl"]), ep["page"].get("id"), ep) if ep else (None, None, None)


def _run_cdp(
    fn: Callable[[CDPClient, str | None, str], dict[str, Any]], *,
    cdp_port: int | None = None, cdp_url: str | None = None,
    preferred_ws_url: str | None = None, preferred_target_id: str | None = None, timeout: float = 4.0,
) -> dict[str, Any]:
    """Execute a CDP op over the pool with 1 automatic reconnect on dropped sockets."""
    ws_url, target_id, _ = _resolve_session_target(
        cdp_port=cdp_port, cdp_url=cdp_url, preferred_ws_url=preferred_ws_url, preferred_target_id=preferred_target_id,
    )
    if not ws_url:
        return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")
    for attempt in range(2):
        was_reused = False
        try:
            client, was_reused = CDP_POOL.acquire(ws_url, target_id=target_id, timeout=timeout)
            with client._lock:
                return fn(client, target_id, ws_url)
        except (ConnectionError, OSError) as exc:
            CDP_POOL.evict(ws_url=ws_url, target_id=target_id)
            if attempt == 0:
                invalidate_cdp_cache()
                ws_url, target_id, _ = _resolve_session_target(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
                if ws_url:
                    continue
            return _err("CDP_CONNECTION_ERROR", str(exc), reused_failed=was_reused)
        except TimeoutError as exc:
            return _err("CDP_TIMEOUT", str(exc))
        except RuntimeError as exc:
            return _err("CDP_ERROR", str(exc))
    return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")


def check_page_gate(cdp: CDPClient) -> dict[str, Any] | None:
    """Detect CAPTCHA / human verification gates without attempting any bypass."""
    js = """(() => {
        const title = (document.title || '').toLowerCase();
        const body = (document.body ? document.body.innerText : '').slice(0, 1800).toLowerCase();
        const iframes = Array.from(document.querySelectorAll('iframe')).map(f => (f.src || '') + ' ' + (f.title || '')).join(' ').toLowerCase();
        const hasWidget = !!document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]');
        return {title, body, iframes, hasWidget, url: location.href};
    })()"""
    info = cdp.eval_js(js) or {}
    if not isinstance(info, dict):
        return None
    haystack = " ".join(str(info.get(k, "")) for k in ("title", "body", "iframes"))
    if info.get("hasWidget") or any(m in haystack for m in GATE_MARKERS):
        return _err("HUMAN_HANDOFF_REQUIRED",
                    "Human verification / CAPTCHA gate detected on page. Please complete verification directly in the browser.",
                    url=info.get("url", ""))
    return None
