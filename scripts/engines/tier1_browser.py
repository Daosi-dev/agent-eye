"""Tier 1: Raw CDP Hybrid Engine with Persistent WebSocket Pooling & Autonomous Browser Toolkit."""

from __future__ import annotations

import base64
import errno
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.parse
import urllib.request
import winreg

from websockets.sync.client import connect as ws_connect

from scripts.win32_core import get_state_dir

GATE_MARKERS: tuple[str, ...] = (
    "verify you are human",
    "just a moment...",
    "attention required! | cloudflare",
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
    "security check",
    "are you a robot",
)

DEFAULT_CDP_PORTS: tuple[int, ...] = (9222, 9229, 9333)
NEGATIVE_PROBE_TTL_S: float = 2.0
PORT_PROBE_TIMEOUT_S: float = 0.04
DOM_REF_TTL_S: float = 120.0

_EXCLUDED_PAGE_PREFIXES: tuple[str, ...] = (
    "devtools://",
    "chrome-extension://",
    "edge-extension://",
    "chrome-untrusted://",
)

_CACHE_LOCK = threading.RLock()
_BROWSERS_CACHE: dict[str, str] | None = None
_NEGATIVE_PROBE_CACHE: dict[str, float] = {}

_ACTIVE_LOCK = threading.RLock()
_ACTIVE_TARGET_ID: str | None = None
_ACTIVE_TARGET_WS: str | None = None
_ACTIVE_ENDPOINT_META: dict[str, Any] | None = None

_NAV_GEN_LOCK = threading.RLock()
_NAV_GENERATIONS: dict[str, int] = {}


def discover_browsers(refresh: bool = False) -> dict[str, str]:
    """Dynamically locate Chrome, Edge, and Brave executables via Registry & standard dirs (cached)."""
    global _BROWSERS_CACHE
    with _CACHE_LOCK:
        if _BROWSERS_CACHE is not None and not refresh:
            return dict(_BROWSERS_CACHE)

    found: dict[str, str] = {}
    candidates = {
        "chrome": [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        ],
        "edge": [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        ],
        "brave": [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\brave.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\brave.exe"),
        ],
    }

    for name, reg_paths in candidates.items():
        for root, subkey in reg_paths:
            try:
                with winreg.OpenKey(root, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, None)
                    if val and Path(val).exists():
                        found[name] = val
                        break
            except OSError:
                continue

    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    lad = os.environ.get("LOCALAPPDATA", "")
    fallback_paths = {
        "chrome": [
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(lad) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ],
        "edge": [
            Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ],
        "brave": [
            Path(pf) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            Path(lad) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        ],
    }
    for name, paths in fallback_paths.items():
        if name in found:
            continue
        for p in paths:
            if p.exists():
                found[name] = str(p)
                break

    with _CACHE_LOCK:
        _BROWSERS_CACHE = dict(found)
    return found


def invalidate_cdp_cache() -> None:
    """Clear negative port-probe cache and active-endpoint hint."""
    global _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE.clear()
    with _ACTIVE_LOCK:
        _ACTIVE_TARGET_WS = None
        _ACTIVE_ENDPOINT_META = None


def _probe_open_ports(
    ports: list[int],
    host: str = "127.0.0.1",
    timeout_s: float = PORT_PROBE_TIMEOUT_S,
) -> list[int]:
    """Probe multiple TCP ports in parallel with non-blocking sockets within a strict timeout."""
    if not ports:
        return []

    pending: dict[socket.socket, int] = {}
    open_set: set[int] = set()
    in_progress_codes = {
        errno.EINPROGRESS,
        errno.EWOULDBLOCK,
        10035,  # WSAEWOULDBLOCK
        10036,  # WSAEINPROGRESS
        10022,  # WSAEINVAL (transient on some stacks)
    }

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
            elif err in in_progress_codes:
                pending[sock] = int(port)
            else:
                sock.close()

        deadline = time.perf_counter() + max(0.005, float(timeout_s))
        while pending:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            socks = list(pending.keys())
            try:
                _, writable, exceptional = select.select([], socks, socks, remaining)
            except OSError:
                break
            if not writable and not exceptional:
                break
            for s in writable:
                port = pending.pop(s, None)
                try:
                    so_err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if so_err == 0 and port is not None:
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
        for s in list(pending.keys()):
            try:
                s.close()
            except OSError:
                pass
        pending.clear()

    return [p for p in ports if p in open_set]


def _probe_cdp_http(port: int, timeout: float = 0.15, host: str = "127.0.0.1", scheme: str = "http") -> list[dict[str, Any]] | None:
    try:
        req = urllib.request.Request(f"{scheme}://{host}:{port}/json/list")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list):
                return data
    except Exception:
        return None
    return None


def _http_cdp_action(
    host: str,
    port: int,
    path: str,
    *,
    method: str = "GET",
    timeout: float = 1.0,
    scheme: str = "http",
) -> Any:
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
    """Filter CDP targets to real visible user page tabs (excluding devtools & extension background pages)."""
    all_pages = [
        t
        for t in targets
        if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")
    ]
    if not all_pages:
        return []
    clean = [
        t
        for t in all_pages
        if not str(t.get("url", "")).lower().startswith(_EXCLUDED_PAGE_PREFIXES)
    ]
    if clean:
        return clean
    non_devtools = [
        t for t in all_pages if not str(t.get("url", "")).lower().startswith("devtools://")
    ]
    return non_devtools or all_pages


def _select_active_page(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Choose tracked active tab if still present; otherwise fall back to first visible page."""
    global _ACTIVE_TARGET_ID
    with _ACTIVE_LOCK:
        if _ACTIVE_TARGET_ID:
            for p in pages:
                if p.get("id") == _ACTIVE_TARGET_ID:
                    return p
        chosen = pages[0]
        _ACTIVE_TARGET_ID = str(chosen.get("id") or "") or None
        return chosen


def _collect_candidate_ports(cdp_port: int | None = None) -> list[int]:
    candidate_ports: list[int] = []
    if cdp_port is not None:
        try:
            p_custom = int(cdp_port)
            if p_custom > 0:
                candidate_ports.append(p_custom)
                return candidate_ports
        except (TypeError, ValueError):
            pass

    lad = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    profile_dir = get_state_dir() / "BrowserProfile"
    active_port_files = [
        profile_dir / "DevToolsActivePort",
        Path(lad) / "Google" / "Chrome" / "User Data" / "DevToolsActivePort",
        Path(lad) / "Microsoft" / "Edge" / "User Data" / "DevToolsActivePort",
        Path(lad) / "BraveSoftware" / "Brave-Browser" / "User Data" / "DevToolsActivePort",
    ]
    for f in active_port_files:
        if f.exists():
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
                if lines:
                    p = int(lines[0].strip())
                    if p > 0 and p not in candidate_ports:
                        candidate_ports.append(p)
            except Exception:
                pass
    for p in DEFAULT_CDP_PORTS:
        if p not in candidate_ports:
            candidate_ports.append(p)
    return candidate_ports


def _parse_cdp_url(cdp_url: str) -> dict[str, Any]:
    raw = cdp_url.strip()
    if "://" not in raw:
        if raw.isdigit():
            return {"kind": "http", "scheme": "http", "host": "127.0.0.1", "port": int(raw)}
        raw = f"http://{raw}"
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "http").lower()
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if scheme in ("https", "wss") else 80)
    if scheme in ("ws", "wss"):
        return {"kind": "ws", "scheme": scheme, "host": host, "port": port, "ws_url": raw}
    return {"kind": "http", "scheme": scheme, "host": host, "port": port}


def find_cdp_endpoint(
    cdp_port: int | None = None,
    cdp_url: str | None = None,
    bypass_cache: bool = False,
) -> dict[str, Any] | None:
    """Discover an active CDP WebSocket page endpoint using parallel non-blocking probes + 2s negative cache."""
    if cdp_url:
        parsed = _parse_cdp_url(str(cdp_url))
        if parsed["kind"] == "ws":
            ws_url = parsed["ws_url"]
            page = {"id": "direct", "type": "page", "url": "", "title": "", "webSocketDebuggerUrl": ws_url}
            return {
                "port": parsed["port"],
                "host": parsed["host"],
                "ws_url": ws_url,
                "page": page,
                "pages": [page],
            }
        host = str(parsed["host"])
        scheme = str(parsed["scheme"])
        candidate_ports = [int(parsed["port"])]
        cache_key = f"{scheme}://{host}:{candidate_ports[0]}"
    else:
        host = "127.0.0.1"
        scheme = "http"
        candidate_ports = _collect_candidate_ports(cdp_port)
        cache_key = f"{host}:{','.join(str(p) for p in candidate_ports)}"

    now = time.monotonic()
    if not bypass_cache:
        with _CACHE_LOCK:
            neg_until = _NEGATIVE_PROBE_CACHE.get(cache_key, 0.0)
            if now < neg_until:
                return None

    open_ports = _probe_open_ports(candidate_ports, host=host, timeout_s=PORT_PROBE_TIMEOUT_S)
    for port in open_ports:
        targets = _probe_cdp_http(port, timeout=0.45, host=host, scheme=scheme)
        if not targets:
            continue
        pages = _filter_page_targets(targets)
        if pages:
            active_page = _select_active_page(pages)
            with _CACHE_LOCK:
                _NEGATIVE_PROBE_CACHE.pop(cache_key, None)
            ep = {
                "port": port,
                "host": host,
                "scheme": scheme,
                "ws_url": active_page["webSocketDebuggerUrl"],
                "page": active_page,
                "pages": pages,
            }
            with _ACTIVE_LOCK:
                global _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
                _ACTIVE_TARGET_WS = str(active_page["webSocketDebuggerUrl"])
                _ACTIVE_ENDPOINT_META = {
                    "port": port,
                    "host": host,
                    "scheme": scheme,
                    "target_id": active_page.get("id"),
                    "ws_url": active_page["webSocketDebuggerUrl"],
                    "custom_port": cdp_port,
                    "custom_url": cdp_url,
                }
            return ep

    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE[cache_key] = time.monotonic() + NEGATIVE_PROBE_TTL_S
    return None


def _normalize_download_state(raw_state: Any) -> str:
    low = str(raw_state or "inProgress").strip().lower()
    if low == "completed":
        return "completed"
    if low in ("canceled", "cancelled"):
        return "canceled"
    return "inProgress"


def _compute_progress_pct(received_bytes: int, total_bytes: int, state: str) -> float:
    if state == "completed":
        return 100.0
    if total_bytes > 0:
        return round(min(100.0, max(0.0, (received_bytes / total_bytes) * 100.0)), 2)
    return 0.0


class DownloadTracker:
    """Thread-safe tracker for CDP Browser/Page download lifecycle events."""

    _WILL_BEGIN_EVENTS: frozenset[str] = frozenset(
        {"Browser.downloadWillBegin", "Page.downloadWillBegin"}
    )
    _PROGRESS_EVENTS: frozenset[str] = frozenset(
        {"Browser.downloadProgress", "Page.downloadProgress"}
    )

    def __init__(self, max_entries: int = 500) -> None:
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._downloads: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._download_dir: str | None = None
        self._behavior: str = "allow"

    def set_download_dir(self, download_dir: str | None, behavior: str = "allow") -> None:
        with self._lock:
            self._download_dir = str(download_dir) if download_dir else None
            self._behavior = str(behavior or "allow")

    def get_download_dir(self) -> str | None:
        with self._lock:
            return self._download_dir

    def _compute_target_path(
        self,
        *,
        guid: str,
        suggested_filename: str,
        download_dir: str | None,
        behavior: str,
        explicit_path: str | None = None,
    ) -> str | None:
        if explicit_path:
            return str(explicit_path)
        if not download_dir:
            return None
        base = Path(download_dir)
        if behavior == "allowAndName":
            return str(base / guid)
        safe_name = Path(suggested_filename).name if suggested_filename else ""
        return str(base / (safe_name or guid))

    def _evict_if_needed(self) -> None:
        while len(self._order) > self.max_entries:
            victim_idx: int | None = None
            for idx, gid in enumerate(self._order):
                rec = self._downloads.get(gid)
                if rec and rec.get("state") != "inProgress":
                    victim_idx = idx
                    break
            if victim_idx is None:
                victim_idx = 0
            victim_guid = self._order.pop(victim_idx)
            self._downloads.pop(victim_guid, None)

    def handle_cdp_event(self, method: str, params: dict[str, Any] | None) -> bool:
        """Process Browser/Page download events. Returns True if handled."""
        if method not in self._WILL_BEGIN_EVENTS and method not in self._PROGRESS_EVENTS:
            return False
        data = params if isinstance(params, dict) else {}
        guid = str(data.get("guid") or "").strip()
        if not guid:
            return False
        now = time.time()

        with self._lock:
            existing = self._downloads.get(guid)
            if method in self._WILL_BEGIN_EVENTS:
                url = str(data.get("url") or (existing.get("url") if existing else "") or "")
                suggested = str(
                    data.get("suggestedFilename")
                    or (existing.get("suggested_filename") if existing else "")
                    or ""
                )
                d_dir = (existing.get("download_dir") if existing else None) or self._download_dir
                target_path = self._compute_target_path(
                    guid=guid,
                    suggested_filename=suggested,
                    download_dir=d_dir,
                    behavior=self._behavior,
                    explicit_path=data.get("filePath"),
                )
                if existing is None:
                    self._downloads[guid] = {
                        "guid": guid,
                        "url": url,
                        "suggested_filename": suggested,
                        "target_path": target_path,
                        "state": "inProgress",
                        "received_bytes": 0,
                        "total_bytes": 0,
                        "progress_pct": 0.0,
                        "started_at": now,
                        "updated_at": now,
                        "download_dir": d_dir,
                    }
                    self._order.append(guid)
                    self._evict_if_needed()
                else:
                    existing["url"] = url
                    existing["suggested_filename"] = suggested
                    existing["download_dir"] = d_dir
                    if target_path:
                        existing["target_path"] = target_path
                    existing["updated_at"] = now
                return True

            # downloadProgress
            try:
                received = max(0, int(data.get("receivedBytes") or 0))
            except (TypeError, ValueError):
                received = 0
            try:
                total = max(0, int(data.get("totalBytes") or 0))
            except (TypeError, ValueError):
                total = 0
            state = _normalize_download_state(data.get("state"))
            pct = _compute_progress_pct(received, total, state)
            explicit_path = data.get("filePath")

            if existing is None:
                d_dir = self._download_dir
                target_path = self._compute_target_path(
                    guid=guid,
                    suggested_filename="",
                    download_dir=d_dir,
                    behavior=self._behavior,
                    explicit_path=explicit_path,
                )
                self._downloads[guid] = {
                    "guid": guid,
                    "url": "",
                    "suggested_filename": "",
                    "target_path": target_path,
                    "state": state,
                    "received_bytes": received,
                    "total_bytes": total,
                    "progress_pct": pct,
                    "started_at": now,
                    "updated_at": now,
                    "download_dir": d_dir,
                }
                self._order.append(guid)
                self._evict_if_needed()
            else:
                existing["received_bytes"] = received
                existing["total_bytes"] = total if total > 0 else int(existing.get("total_bytes") or 0)
                existing["state"] = state
                existing["progress_pct"] = _compute_progress_pct(
                    existing["received_bytes"], existing["total_bytes"], state
                )
                if explicit_path:
                    existing["target_path"] = str(explicit_path)
                elif not existing.get("target_path"):
                    existing["target_path"] = self._compute_target_path(
                        guid=guid,
                        suggested_filename=str(existing.get("suggested_filename") or ""),
                        download_dir=existing.get("download_dir") or self._download_dir,
                        behavior=self._behavior,
                    )
                existing["updated_at"] = now
            return True

    def list_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._downloads[gid]) for gid in self._order if gid in self._downloads]

    def get(self, guid: str) -> dict[str, Any] | None:
        key = str(guid or "").strip()
        if not key:
            return None
        with self._lock:
            rec = self._downloads.get(key)
            return dict(rec) if rec is not None else None

    def summary(self) -> dict[str, Any]:
        with self._lock:
            items = [dict(self._downloads[gid]) for gid in self._order if gid in self._downloads]
            in_progress = sum(1 for it in items if it["state"] == "inProgress")
            completed = sum(1 for it in items if it["state"] == "completed")
            canceled = sum(1 for it in items if it["state"] == "canceled")
            return {
                "download_dir": self._download_dir,
                "count": len(items),
                "in_progress": in_progress,
                "completed": completed,
                "canceled": canceled,
                "latest": items[-1] if items else None,
                "items": items,
            }

    def progress(self, guid: str | None = None) -> dict[str, Any]:
        with self._lock:
            if guid:
                key = str(guid).strip()
                rec = self._downloads.get(key)
                if rec is None:
                    return {
                        "ok": False,
                        "code": "DOWNLOAD_NOT_FOUND",
                        "tier": "tier1_browser",
                        "guid": key,
                        "error": f"No tracked download with guid '{key}'.",
                    }
                return {
                    "ok": True,
                    "tier": "tier1_browser",
                    "guid": rec["guid"],
                    "state": rec["state"],
                    "received_bytes": rec["received_bytes"],
                    "total_bytes": rec["total_bytes"],
                    "progress_pct": rec["progress_pct"],
                    "target_path": rec["target_path"],
                }

            items = [
                {
                    "guid": self._downloads[gid]["guid"],
                    "suggested_filename": self._downloads[gid]["suggested_filename"],
                    "state": self._downloads[gid]["state"],
                    "received_bytes": self._downloads[gid]["received_bytes"],
                    "total_bytes": self._downloads[gid]["total_bytes"],
                    "progress_pct": self._downloads[gid]["progress_pct"],
                }
                for gid in self._order
                if gid in self._downloads
            ]
            active_count = sum(1 for it in items if it["state"] == "inProgress")
            if not items:
                overall_pct = 0.0
            else:
                has_unknown_active = any(
                    it["state"] == "inProgress" and it["total_bytes"] <= 0 for it in items
                )
                total_all = sum(it["total_bytes"] for it in items if it["total_bytes"] > 0)
                recv_all = sum(it["received_bytes"] for it in items if it["total_bytes"] > 0)
                if total_all > 0 and not has_unknown_active:
                    overall_pct = round(min(100.0, max(0.0, (recv_all / total_all) * 100.0)), 2)
                else:
                    overall_pct = round(sum(it["progress_pct"] for it in items) / len(items), 2)
            return {
                "ok": True,
                "tier": "tier1_browser",
                "count": len(items),
                "active_count": active_count,
                "overall_pct": overall_pct,
                "items": items,
            }

    def clear(self) -> None:
        with self._lock:
            self._downloads.clear()
            self._order.clear()
            self._download_dir = None
            self._behavior = "allow"


class BrowserContextTracker:
    """Thread-safe tracker for CDP isolated browser contexts and their associated targets."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._contexts: dict[str, dict[str, Any]] = {}
        self._target_to_context: dict[str, str] = {}

    def add(
        self,
        context_id: str,
        *,
        dispose_on_detach: bool = False,
        proxy_server: str | None = None,
    ) -> dict[str, Any]:
        cid = str(context_id).strip()
        with self._lock:
            rec = {
                "context_id": cid,
                "dispose_on_detach": bool(dispose_on_detach),
                "proxy_server": str(proxy_server) if proxy_server else None,
                "created_at": time.time(),
                "target_ids": [],
            }
            self._contexts[cid] = rec
            return {**rec, "target_ids": list(rec["target_ids"])}

    def attach_target(self, context_id: str, target_id: str) -> None:
        cid = str(context_id or "").strip()
        tid = str(target_id or "").strip()
        if not cid or not tid:
            return
        with self._lock:
            rec = self._contexts.get(cid)
            if rec is None:
                rec = {
                    "context_id": cid,
                    "dispose_on_detach": False,
                    "proxy_server": None,
                    "created_at": time.time(),
                    "target_ids": [],
                }
                self._contexts[cid] = rec
            if tid not in rec["target_ids"]:
                rec["target_ids"].append(tid)
            self._target_to_context[tid] = cid

    def remove_target(self, target_id: str) -> None:
        tid = str(target_id or "").strip()
        if not tid:
            return
        with self._lock:
            cid = self._target_to_context.pop(tid, None)
            if cid and cid in self._contexts:
                self._contexts[cid]["target_ids"] = [
                    t for t in self._contexts[cid]["target_ids"] if t != tid
                ]

    def remove(self, context_id: str) -> dict[str, Any] | None:
        cid = str(context_id or "").strip()
        with self._lock:
            rec = self._contexts.pop(cid, None)
            if rec is None:
                return None
            tids = list(rec.get("target_ids") or [])
            for tid in tids:
                if self._target_to_context.get(tid) == cid:
                    self._target_to_context.pop(tid, None)
            return {**rec, "target_ids": tids}

    def reconcile(self, live_context_ids: list[str]) -> list[str]:
        """Drop tracked contexts no longer present on the browser and return remaining tracked IDs."""
        live_set = {str(c).strip() for c in live_context_ids if str(c).strip()}
        with self._lock:
            for cid in list(self._contexts.keys()):
                if cid not in live_set:
                    self.remove(cid)
            return list(self._contexts.keys())

    def get(self, context_id: str) -> dict[str, Any] | None:
        cid = str(context_id or "").strip()
        with self._lock:
            rec = self._contexts.get(cid)
            if rec is None:
                return None
            return {**rec, "target_ids": list(rec["target_ids"])}

    def target_ids(self, context_id: str) -> list[str]:
        cid = str(context_id or "").strip()
        with self._lock:
            rec = self._contexts.get(cid)
            return list(rec["target_ids"]) if rec else []

    def count(self) -> int:
        with self._lock:
            return len(self._contexts)

    def clear(self) -> None:
        with self._lock:
            self._contexts.clear()
            self._target_to_context.clear()


def _bump_nav_generation(*keys: str | None) -> int:
    norm_keys: list[str] = []
    for k in keys:
        s = str(k or "").strip()
        if not s or s == "direct" or s in norm_keys:
            continue
        norm_keys.append(s)
    with _NAV_GEN_LOCK:
        if not norm_keys:
            return 0
        next_gen = max((_NAV_GENERATIONS.get(k, 0) for k in norm_keys), default=0) + 1
        for k in norm_keys:
            _NAV_GENERATIONS[k] = next_gen
        return next_gen


def _drop_nav_generation(*keys: str | None) -> None:
    with _NAV_GEN_LOCK:
        for k in keys:
            s = str(k or "").strip()
            if s and s != "direct":
                _NAV_GENERATIONS.pop(s, None)


def get_nav_generation(cdp_url_or_target: str | None = None) -> int:
    """Return the monotonic navigation/ref generation for a CDP WebSocket URL or target ID."""
    key = str(cdp_url_or_target or "").strip()
    if not key:
        with _ACTIVE_LOCK:
            candidates = [_ACTIVE_TARGET_WS, _ACTIVE_TARGET_ID]
        with _NAV_GEN_LOCK:
            vals = [
                _NAV_GENERATIONS.get(str(c), 0)
                for c in candidates
                if c and str(c) != "direct"
            ]
            return max(vals, default=0)
    with _NAV_GEN_LOCK:
        return int(_NAV_GENERATIONS.get(key, 0))


class CDPClient:
    """Thread-safe synchronous CDP WebSocket client (supports both pooled reuse and context-manager usage)."""

    def __init__(
        self,
        ws_url: str,
        timeout: float = 4.0,
        target_id: str | None = None,
        event_handler: Callable[[str, dict[str, Any]], None] | None = None,
    ):
        self.ws_url = ws_url
        self.timeout = timeout
        self.target_id = target_id
        self._msg_id = 0
        self._ws: Any = None
        self._lock = threading.RLock()
        self._event_handler = event_handler
        self.events_received: int = 0
        self.last_used: float = time.monotonic()

    @property
    def is_open(self) -> bool:
        return self._ws is not None

    def connect(self) -> "CDPClient":
        with self._lock:
            if self._ws is None:
                self._ws = ws_connect(self.ws_url, open_timeout=self.timeout, close_timeout=1.0)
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
        params = msg.get("params")
        payload = params if isinstance(params, dict) else {}
        self.events_received += 1
        handler = self._event_handler
        if handler is not None:
            try:
                handler(method, payload)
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
            limit = max(1, int(max_events))
            first_wait = max(0.001, float(timeout))
            next_wait = min(first_wait, 0.005)
            for idx in range(limit):
                wait_s = first_wait if idx == 0 else next_wait
                try:
                    raw = self._ws.recv(timeout=wait_s)
                except (TimeoutError, IndexError):
                    break
                except (ConnectionError, OSError):
                    self.close()
                    break
                except Exception as exc:
                    exc_name = type(exc).__name__.lower()
                    if "closed" in exc_name:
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
            req_id = self._msg_id
            effective_timeout = float(timeout if timeout is not None else self.timeout)
            try:
                self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
                deadline = time.perf_counter() + effective_timeout
                while time.perf_counter() < deadline:
                    raw = self._ws.recv(timeout=max(0.05, deadline - time.perf_counter()))
                    msg = json.loads(raw)
                    if isinstance(msg, dict) and msg.get("id") == req_id:
                        self.last_used = time.monotonic()
                        if "error" in msg:
                            raise RuntimeError(msg["error"].get("message", "CDP error"))
                        return msg.get("result", {})
                    if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                        self._dispatch_event(msg)
                raise TimeoutError(f"CDP call '{method}' timed out.")
            except TimeoutError:
                raise
            except RuntimeError:
                raise
            except Exception as exc:
                self.close()
                raise ConnectionError(f"CDP WebSocket disconnected during '{method}': {exc}") from exc

    def eval_js(self, expr: str, await_promise: bool = True, timeout: float | None = None) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": bool(await_promise)},
            timeout=timeout,
        )
        exc = res.get("exceptionDetails")
        if exc:
            desc = (exc.get("exception") or {}).get("description") or exc.get("text") or "JS exception"
            raise RuntimeError(str(desc))
        return res.get("result", {}).get("value")


class CDPSessionPool:
    """Thread-safe persistent pool of CDPClient WebSockets keyed by ws_url / target_id."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, CDPClient] = {}
        self._target_to_ws: dict[str, str] = {}
        self.downloads = DownloadTracker()
        self.contexts = BrowserContextTracker()
        self._event_handlers: list[Callable[[str, dict[str, Any]], None]] = [
            self.downloads.handle_cdp_event
        ]
        self.connect_count: int = 0
        self.reuse_count: int = 0

    def register_event_handler(self, handler: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if handler not in self._event_handlers:
                self._event_handlers.append(handler)

    def _dispatch_event(self, method: str, params: dict[str, Any]) -> None:
        with self._lock:
            handlers = list(self._event_handlers)
        for handler in handlers:
            try:
                handler(method, params)
            except Exception:
                pass

    def acquire(self, ws_url: str, target_id: str | None = None, timeout: float = 4.0) -> tuple[CDPClient, bool]:
        """Return (client, was_reused). Reuses open pooled session or connects a fresh one."""
        with self._lock:
            existing = self._sessions.get(ws_url)
            if existing is not None and existing.is_open:
                self.reuse_count += 1
                if target_id:
                    existing.target_id = target_id
                    self._target_to_ws[target_id] = ws_url
                return existing, True

            client = CDPClient(
                ws_url,
                timeout=timeout,
                target_id=target_id,
                event_handler=self._dispatch_event,
            )
            client.connect()
            self._sessions[ws_url] = client
            if target_id:
                self._target_to_ws[target_id] = ws_url
            self.connect_count += 1
            return client, False

    def pump_events(self, timeout: float = 0.01, max_events: int = 64) -> int:
        """Drain buffered CDP events from all currently open pooled sessions."""
        with self._lock:
            clients = [(url, client) for url, client in self._sessions.items() if client.is_open]
        total = 0
        closed_urls: list[str] = []
        for url, client in clients:
            total += client.pump_events(timeout=timeout, max_events=max_events)
            if not client.is_open:
                closed_urls.append(url)
        for url in closed_urls:
            self.evict(ws_url=url)
        return total

    def evict(self, ws_url: str | None = None, target_id: str | None = None) -> None:
        with self._lock:
            if target_id and not ws_url:
                ws_url = self._target_to_ws.pop(target_id, None)
            if ws_url:
                client = self._sessions.pop(ws_url, None)
                if client is not None:
                    client.close()
                for tid, url in list(self._target_to_ws.items()):
                    if url == ws_url:
                        self._target_to_ws.pop(tid, None)

    def has_open(self, ws_url: str) -> bool:
        with self._lock:
            c = self._sessions.get(ws_url)
            return c is not None and c.is_open

    def any_open_ws(self, exclude_ws: str | None = None) -> str | None:
        with self._lock:
            for url, client in self._sessions.items():
                if client.is_open and url != exclude_ws:
                    return url
            if exclude_ws and self.has_open(exclude_ws):
                return exclude_ws
            return None

    def close_all(self) -> None:
        with self._lock:
            for client in list(self._sessions.values()):
                client.close()
            self._sessions.clear()
            self._target_to_ws.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_sessions": sum(1 for c in self._sessions.values() if c.is_open),
                "connect_count": self.connect_count,
                "reuse_count": self.reuse_count,
                "downloads_count": len(self.downloads.list_downloads()),
                "tracked_contexts": self.contexts.count(),
            }


CDP_POOL = CDPSessionPool()
DOWNLOAD_TRACKER = CDP_POOL.downloads
CONTEXT_TRACKER = CDP_POOL.contexts


def close_cdp_pool() -> None:
    """Close all pooled CDP WebSocket sessions cleanly (called on daemon shutdown)."""
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    CDP_POOL.close_all()
    DOM_REF_CACHE.clear()
    DOWNLOAD_TRACKER.clear()
    CONTEXT_TRACKER.clear()
    with _NAV_GEN_LOCK:
        _NAV_GENERATIONS.clear()
    with _ACTIVE_LOCK:
        _ACTIVE_TARGET_ID = None
        _ACTIVE_TARGET_WS = None
        _ACTIVE_ENDPOINT_META = None
    with _CACHE_LOCK:
        _NEGATIVE_PROBE_CACHE.clear()


class DomRefCache:
    """Thread-safe TTL cache storing DOM interactive snapshot refs (b1, b2, ...) for fast follow-up actions."""

    def __init__(self, ttl_s: float = DOM_REF_TTL_S) -> None:
        self.ttl_s = float(ttl_s)
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._generation: int = 0

    def store(
        self,
        elements: list[dict[str, Any]],
        *,
        target_id: str | None = None,
        ws_url: str | None = None,
        url: str = "",
        title: str = "",
    ) -> int:
        now = time.monotonic()
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._entries.clear()
            for el in elements:
                ref = str(el.get("ref", "")).strip().lower()
                if not ref:
                    continue
                self._entries[ref] = {
                    **el,
                    "target_id": target_id,
                    "ws_url": ws_url,
                    "page_url": url,
                    "page_title": title,
                    "_ts": now,
                    "_gen": gen,
                }
            return gen

    def get(self, ref: str) -> dict[str, Any] | None:
        key = str(ref or "").strip().lower()
        if not key:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if (now - float(entry.get("_ts", 0.0))) > self.ttl_s:
                self._entries.pop(key, None)
                return None
            return {k: v for k, v in entry.items() if not k.startswith("_")}

    def invalidate_target(self, target_id: str | None = None) -> None:
        with self._lock:
            if target_id is None:
                self._entries.clear()
                return
            for ref, entry in list(self._entries.items()):
                if entry.get("target_id") == target_id:
                    self._entries.pop(ref, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


DOM_REF_CACHE = DomRefCache(ttl_s=DOM_REF_TTL_S)


def resolve_dom_ref(ref: str) -> dict[str, Any] | None:
    """Resolve a cached DOM snapshot ref (e.g. 'b1') to its metadata dict, or None if expired/missing."""
    return DOM_REF_CACHE.get(ref)


def _resolve_session_target(
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
    preferred_ws_url: str | None = None,
    preferred_target_id: str | None = None,
    bypass_cache: bool = False,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """Return (ws_url, target_id, endpoint_meta), preferring an already-pooled live socket."""
    if preferred_ws_url and CDP_POOL.has_open(preferred_ws_url):
        return preferred_ws_url, preferred_target_id, None

    if not bypass_cache:
        with _ACTIVE_LOCK:
            meta = _ACTIVE_ENDPOINT_META
            if (
                meta
                and _ACTIVE_TARGET_WS
                and CDP_POOL.has_open(_ACTIVE_TARGET_WS)
                and meta.get("custom_port") == cdp_port
                and meta.get("custom_url") == cdp_url
            ):
                return _ACTIVE_TARGET_WS, meta.get("target_id"), meta

    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=bypass_cache)
    if not ep:
        return None, None, None
    page = ep["page"]
    return str(page["webSocketDebuggerUrl"]), page.get("id"), ep


def _run_cdp(
    fn: Callable[[CDPClient, str | None, str], dict[str, Any]],
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
    preferred_ws_url: str | None = None,
    preferred_target_id: str | None = None,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Execute a CDP operation over the persistent session pool with 1 automatic reconnect on dropped sockets."""
    ws_url, target_id, _ = _resolve_session_target(
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=preferred_ws_url,
        preferred_target_id=preferred_target_id,
    )
    if not ws_url:
        return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}

    for attempt in range(2):
        client: CDPClient | None = None
        was_reused = False
        try:
            client, was_reused = CDP_POOL.acquire(ws_url, target_id=target_id, timeout=timeout)
            with client._lock:
                return fn(client, target_id, ws_url)
        except (ConnectionError, OSError) as exc:
            CDP_POOL.evict(ws_url=ws_url, target_id=target_id)
            if attempt == 0:
                invalidate_cdp_cache()
                ws_url, target_id, _ = _resolve_session_target(
                    cdp_port=cdp_port,
                    cdp_url=cdp_url,
                    bypass_cache=True,
                )
                if ws_url:
                    continue
            return {
                "ok": False,
                "code": "CDP_CONNECTION_ERROR",
                "tier": "tier1_browser",
                "reused_failed": was_reused,
                "error": str(exc),
            }
        except TimeoutError as exc:
            return {"ok": False, "code": "CDP_TIMEOUT", "tier": "tier1_browser", "error": str(exc)}
        except RuntimeError as exc:
            return {"ok": False, "code": "CDP_ERROR", "tier": "tier1_browser", "error": str(exc)}

    return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}


def open_browser(
    url: str = "about:blank",
    browser: str = "auto",
    port: int = 9222,
    headless: bool = False,
) -> dict[str, Any]:
    """Launch user's native Chrome/Edge/Brave with persistent automation profile & CDP."""
    t0 = time.perf_counter()
    installed = discover_browsers()
    if not installed:
        return {"ok": False, "code": "NO_BROWSER_FOUND", "error": "No Chrome, Edge, or Brave binary found."}

    chosen_name = browser if browser in installed else next(
        (b for b in ("chrome", "edge", "brave") if b in installed), ""
    )
    exe = installed[chosen_name]

    # Clear negative cache so we see any recently started browser
    invalidate_cdp_cache()

    # Reuse existing CDP browser if already running
    existing = find_cdp_endpoint(cdp_port=port if port != 9222 else None, bypass_cache=True)
    if existing:
        try:
            ws_url = existing["page"]["webSocketDebuggerUrl"]
            target_id = existing["page"].get("id")
            client, _ = CDP_POOL.acquire(ws_url, target_id=target_id, timeout=4.0)
            if url and url != "about:blank":
                client.call("Page.navigate", {"url": url})
            return {
                "ok": True,
                "tier": "tier1_browser",
                "reused": True,
                "browser": chosen_name,
                "port": existing["port"],
                "target_id": target_id,
                "url": url,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception:
            CDP_POOL.evict(ws_url=existing["page"]["webSocketDebuggerUrl"])

    profile_dir = get_state_dir() / "BrowserProfile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if headless:
        cmd.append("--headless=new")
    cmd.append(url)

    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x00000200,  # CREATE_NEW_PROCESS_GROUP
    )

    deadline = time.perf_counter() + 4.0
    while time.perf_counter() < deadline:
        ep = find_cdp_endpoint(cdp_port=port, bypass_cache=True)
        if ep:
            return {
                "ok": True,
                "tier": "tier1_browser",
                "reused": False,
                "browser": chosen_name,
                "executable": exe,
                "port": ep["port"],
                "target_id": ep["page"].get("id"),
                "profile_dir": str(profile_dir),
                "url": ep["page"].get("url", url),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        time.sleep(0.08)

    return {"ok": False, "code": "CDP_START_TIMEOUT", "error": "Browser launched but CDP port did not respond."}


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
    haystack = " ".join(
        [
            str(info.get("title", "")),
            str(info.get("body", "")),
            str(info.get("iframes", "")),
        ]
    )
    if info.get("hasWidget") or any(m in haystack for m in GATE_MARKERS):
        return {
            "ok": False,
            "code": "HUMAN_HANDOFF_REQUIRED",
            "tier": "tier1_browser",
            "url": info.get("url", ""),
            "error": "Human verification / CAPTCHA gate detected on page. Please complete verification directly in the browser.",
        }
    return None


def _js_query_helper() -> str:
    """Reusable JS helper that resolves element by window.__agyRefs[ref], selector (incl. open Shadow DOM)."""
    return """
    const __findDeep = (root, sel) => {
        if (!root || !sel) return null;
        try {
            const direct = root.querySelector(sel);
            if (direct) return direct;
        } catch (e) {}
        const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
        for (const node of all) {
            if (node.shadowRoot) {
                const hit = __findDeep(node.shadowRoot, sel);
                if (hit) return hit;
            }
            if (node.tagName === 'IFRAME') {
                try {
                    const idoc = node.contentDocument;
                    if (idoc) {
                        const hit = __findDeep(idoc, sel);
                        if (hit) return hit;
                    }
                } catch (e) {}
            }
        }
        return null;
    };
    const __resolveEl = (refKey, sel) => {
        if (refKey && window.__agyRefs && window.__agyRefs[refKey]) {
            const cached = window.__agyRefs[refKey];
            if (cached && cached.isConnected) return cached;
        }
        if (sel) return __findDeep(document, sel);
        return null;
    };
    const __viewportCenter = (el) => {
        el.scrollIntoView({block: 'center', inline: 'center'});
        const r = el.getBoundingClientRect();
        let ox = 0, oy = 0;
        let win = el.ownerDocument && el.ownerDocument.defaultView;
        while (win && win !== window && win.frameElement) {
            const fr = win.frameElement.getBoundingClientRect();
            ox += fr.left;
            oy += fr.top;
            win = win.parent;
        }
        return {
            visible: r.width > 0 && r.height > 0,
            x: ox + r.left + r.width / 2,
            y: oy + r.top + r.height / 2,
            bbox: [Math.round(ox + r.left), Math.round(oy + r.top), Math.round(r.width), Math.round(r.height)]
        };
    };
    """


def _resolve_ref_args(
    selector: str | None,
    ref: str | None,
) -> tuple[str | None, str | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve optional DOM ref into (effective_selector, normalized_ref, ref_entry, error_dict)."""
    if not ref:
        return selector, None, None, None
    norm_ref = str(ref).strip().lower()
    entry = DOM_REF_CACHE.get(norm_ref)
    if entry is None:
        return (
            selector,
            norm_ref,
            None,
            {
                "ok": False,
                "code": "REF_NOT_FOUND",
                "tier": "tier1_browser",
                "ref": norm_ref,
                "error": f"Browser DOM ref '{norm_ref}' not found or expired. Run snapshot --mode dom first.",
            },
        )
    eff_selector = selector or entry.get("selector")
    return eff_selector, norm_ref, entry, None


def snapshot_dom(
    max_elements: int = 150,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Single-shot JS DOM extraction returning compact interactive refs (b1..bN) stored in DOM_REF_CACHE."""
    t0 = time.perf_counter()
    limit = max(1, min(500, int(max_elements)))

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        js = f"""(() => {{
            const MAX_EL = {limit};
            const INTERACTIVE_SEL = [
                'a[href]',
                'button',
                'input:not([type="hidden"])',
                'textarea',
                'select',
                'summary',
                '[contenteditable="true"]',
                '[contenteditable=""]',
                '[role="button"]',
                '[role="link"]',
                '[role="textbox"]',
                '[role="searchbox"]',
                '[role="combobox"]',
                '[role="checkbox"]',
                '[role="radio"]',
                '[role="switch"]',
                '[role="tab"]',
                '[role="menuitem"]',
                '[role="option"]',
                '[tabindex]:not([tabindex="-1"])'
            ].join(',');

            const cssEscape = (s) => {{
                if (window.CSS && CSS.escape) return CSS.escape(s);
                return String(s).replace(/([^a-zA-Z0-9_-])/g, '\\\\$1');
            }};

            const buildSelector = (el) => {{
                const doc = el.ownerDocument || document;
                if (el.id) {{
                    const idSel = '#' + cssEscape(el.id);
                    try {{
                        if (doc.querySelectorAll(idSel).length === 1) return idSel;
                    }} catch (e) {{}}
                }}
                const testId = el.getAttribute('data-testid');
                if (testId) {{
                    const s = `[data-testid="${{testId.replace(/"/g, '\\\\"')}}"]`;
                    try {{
                        if (doc.querySelectorAll(s).length === 1) return s;
                    }} catch (e) {{}}
                }}
                const tag = el.tagName.toLowerCase();
                const nameAttr = el.getAttribute('name');
                if (nameAttr && (tag === 'input' || tag === 'textarea' || tag === 'select' || tag === 'button')) {{
                    const s = `${{tag}}[name="${{nameAttr.replace(/"/g, '\\\\"')}}"]`;
                    try {{
                        if (doc.querySelectorAll(s).length === 1) return s;
                    }} catch (e) {{}}
                }}
                const parts = [];
                let cur = el;
                let depth = 0;
                while (cur && cur.nodeType === 1 && depth < 5) {{
                    const ctag = cur.tagName.toLowerCase();
                    if (cur.id) {{
                        parts.unshift('#' + cssEscape(cur.id));
                        break;
                    }}
                    let nth = 1;
                    let sib = cur.previousElementSibling;
                    while (sib) {{
                        if (sib.tagName === cur.tagName) nth++;
                        sib = sib.previousElementSibling;
                    }}
                    parts.unshift(nth > 1 ? `${{ctag}}:nth-of-type(${{nth}})` : ctag);
                    cur = cur.parentElement;
                    depth++;
                }}
                return parts.join(' > ') || tag;
            }};

            const getLabel = (el) => {{
                const aria = (el.getAttribute('aria-label') || '').trim();
                if (aria) return aria;
                const doc = el.ownerDocument || document;
                const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
                if (labelledBy) {{
                    const lbl = labelledBy.split(/\\s+/).map(id => {{
                        const n = doc.getElementById(id);
                        return n ? (n.innerText || n.textContent || '').trim() : '';
                    }}).filter(Boolean).join(' ');
                    if (lbl) return lbl;
                }}
                if (el.id) {{
                    try {{
                        const l = doc.querySelector(`label[for="${{cssEscape(el.id)}}"]`);
                        if (l) {{
                            const lt = (l.innerText || l.textContent || '').trim();
                            if (lt) return lt;
                        }}
                    }} catch (e) {{}}
                }}
                const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                if (txt) return txt;
                return (
                    el.getAttribute('placeholder') ||
                    el.getAttribute('title') ||
                    el.getAttribute('alt') ||
                    el.getAttribute('name') ||
                    (el.tagName === 'INPUT' && el.type !== 'password' ? (el.value || '') : '') ||
                    ''
                ).trim();
            }};

            const inferRole = (el) => {{
                const explicit = (el.getAttribute('role') || '').trim().toLowerCase();
                if (explicit) return explicit;
                const tag = el.tagName.toLowerCase();
                if (tag === 'a') return 'link';
                if (tag === 'button' || tag === 'summary') return 'button';
                if (tag === 'select') return 'combobox';
                if (tag === 'textarea') return 'textbox';
                if (tag === 'input') {{
                    const t = (el.type || 'text').toLowerCase();
                    if (t === 'submit' || t === 'button' || t === 'reset') return 'button';
                    if (t === 'checkbox') return 'checkbox';
                    if (t === 'radio') return 'radio';
                    if (t === 'search') return 'searchbox';
                    return 'textbox';
                }}
                if (el.isContentEditable) return 'textbox';
                return tag;
            }};

            const collected = [];
            const seen = new Set();
            const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
            const vh = window.innerHeight || document.documentElement.clientHeight || 800;

            const collectRoot = (root, ox, oy) => {{
                if (!root || !root.querySelectorAll) return;
                const nodes = root.querySelectorAll(INTERACTIVE_SEL);
                for (const el of nodes) {{
                    if (seen.has(el)) continue;
                    seen.add(el);
                    if (el.disabled || el.getAttribute('aria-hidden') === 'true') continue;
                    const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
                    const st = win.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 1 || r.height <= 1) continue;
                    const left = ox + r.left;
                    const top = oy + r.top;
                    const cx = Math.round((left + r.width / 2) * 10) / 10;
                    const cy = Math.round((top + r.height / 2) * 10) / 10;
                    const inViewport = (left + r.width) >= 0 && (top + r.height) >= 0 && left <= vw && top <= vh;
                    collected.push({{
                        el,
                        inViewport,
                        top,
                        left,
                        bbox: [Math.round(left), Math.round(top), Math.round(r.width), Math.round(r.height)],
                        x: cx,
                        y: cy
                    }});
                }}
                const all = root.querySelectorAll('*');
                for (const node of all) {{
                    if (node.shadowRoot) {{
                        collectRoot(node.shadowRoot, ox, oy);
                    }}
                    if (node.tagName === 'IFRAME') {{
                        try {{
                            const idoc = node.contentDocument;
                            if (idoc) {{
                                const fr = node.getBoundingClientRect();
                                if (fr.width > 0 && fr.height > 0) {{
                                    collectRoot(idoc, ox + fr.left, oy + fr.top);
                                }}
                            }}
                        }} catch (e) {{}}
                    }}
                }}
            }};

            collectRoot(document, 0, 0);
            collected.sort((a, b) => {{
                if (a.inViewport !== b.inViewport) return a.inViewport ? -1 : 1;
                if (Math.abs(a.top - b.top) > 6) return a.top - b.top;
                return a.left - b.left;
            }});

            const trimmed = collected.slice(0, MAX_EL);
            window.__agyRefs = Object.create(null);
            const elements = [];
            for (let i = 0; i < trimmed.length; i++) {{
                const item = trimmed[i];
                const el = item.el;
                const ref = 'b' + (i + 1);
                window.__agyRefs[ref] = el;
                const tag = el.tagName.toLowerCase();
                const entry = {{
                    ref,
                    tag,
                    role: inferRole(el),
                    name: getLabel(el).slice(0, 120),
                    selector: buildSelector(el),
                    bbox: item.bbox,
                    x: item.x,
                    y: item.y,
                    in_viewport: item.inViewport
                }};
                if (tag === 'input') {{
                    const itype = (el.type || 'text').toLowerCase();
                    entry.type = itype;
                    if (itype !== 'password' && el.value) {{
                        entry.value = String(el.value).slice(0, 120);
                    }}
                }} else if (tag === 'textarea' || tag === 'select') {{
                    if (el.value) entry.value = String(el.value).slice(0, 120);
                }}
                elements.push(entry);
            }}

            return {{
                url: location.href,
                title: document.title || '',
                total_found: collected.length,
                elements
            }};
        }})()"""

        data = cdp.eval_js(js) or {}
        elements = list(data.get("elements") or [])
        page_url = str(data.get("url", ""))
        page_title = str(data.get("title", ""))

        DOM_REF_CACHE.store(
            elements,
            target_id=target_id,
            ws_url=ws_url,
            url=page_url,
            title=page_title,
        )
        nav_gen = _bump_nav_generation(target_id, ws_url)

        return {
            "ok": True,
            "tier": "tier1_browser",
            "mode": "dom",
            "url": page_url,
            "title": page_title,
            "target_id": target_id,
            "nav_generation": nav_gen,
            "count": len(elements),
            "total_found": int(data.get("total_found", len(elements))),
            "elements": elements,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def navigate(
    url: str,
    wait_until: str = "load",
    timeout_ms: int = 10000,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Navigate active tab to URL and wait until load/domcontentloaded/none."""
    t0 = time.perf_counter()
    target_url = str(url or "").strip()
    if not target_url:
        return {"ok": False, "code": "MISSING_URL", "tier": "tier1_browser", "error": "Provide --url to navigate."}
    if "://" not in target_url and not target_url.startswith(("about:", "data:", "chrome:", "edge:", "file:")):
        target_url = f"https://{target_url}"

    wait_mode = str(wait_until or "load").lower()
    timeout_s = max(0.5, int(timeout_ms) / 1000.0)

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        nav_res = cdp.call("Page.navigate", {"url": target_url}, timeout=max(4.0, timeout_s))
        if nav_res.get("errorText"):
            return {
                "ok": False,
                "code": "NAVIGATION_FAILED",
                "tier": "tier1_browser",
                "url": target_url,
                "error": str(nav_res["errorText"]),
            }

        DOM_REF_CACHE.invalidate_target(target_id)
        nav_gen = _bump_nav_generation(target_id, ws_url)

        if wait_mode != "none":
            deadline = time.perf_counter() + timeout_s
            while time.perf_counter() < deadline:
                try:
                    state = cdp.eval_js("document.readyState", await_promise=False, timeout=1.5)
                    if wait_mode == "domcontentloaded" and state in ("interactive", "complete"):
                        break
                    if state == "complete":
                        break
                except Exception:
                    pass
                time.sleep(0.05)

        gate = check_page_gate(cdp)
        if gate:
            return gate

        meta = cdp.eval_js("({url: location.href, title: document.title || ''})", await_promise=False) or {}
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "url": meta.get("url", target_url),
            "title": meta.get("title", ""),
            "wait_until": wait_mode,
            "nav_generation": nav_gen,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s))


def back(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Navigate backward in browser history."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        hist = cdp.call("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex", 0))
        entries = hist.get("entries") or []
        if idx > 0 and idx - 1 < len(entries):
            cdp.call("Page.navigateToHistoryEntry", {"entryId": entries[idx - 1]["id"]})
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)
            time.sleep(0.08)
        else:
            cdp.eval_js("history.back()", await_promise=False)
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)

        gate = check_page_gate(cdp)
        if gate:
            return gate
        meta = cdp.eval_js("({url: location.href, title: document.title || ''})", await_promise=False) or {}
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "url": meta.get("url", ""),
            "title": meta.get("title", ""),
            "nav_generation": nav_gen,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url)


def forward(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Navigate forward in browser history."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        hist = cdp.call("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex", 0))
        entries = hist.get("entries") or []
        if idx + 1 < len(entries):
            cdp.call("Page.navigateToHistoryEntry", {"entryId": entries[idx + 1]["id"]})
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)
            time.sleep(0.08)
        else:
            cdp.eval_js("history.forward()", await_promise=False)
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)

        gate = check_page_gate(cdp)
        if gate:
            return gate
        meta = cdp.eval_js("({url: location.href, title: document.title || ''})", await_promise=False) or {}
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "url": meta.get("url", ""),
            "title": meta.get("title", ""),
            "nav_generation": nav_gen,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url)


def reload(
    ignore_cache: bool = False,
    wait_until: str = "load",
    timeout_ms: int = 10000,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Reload current active tab."""
    t0 = time.perf_counter()
    wait_mode = str(wait_until or "load").lower()
    timeout_s = max(0.5, int(timeout_ms) / 1000.0)

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        cdp.call("Page.reload", {"ignoreCache": bool(ignore_cache)})
        DOM_REF_CACHE.invalidate_target(target_id)
        nav_gen = _bump_nav_generation(target_id, ws_url)
        if wait_mode != "none":
            time.sleep(0.05)
            deadline = time.perf_counter() + timeout_s
            while time.perf_counter() < deadline:
                try:
                    state = cdp.eval_js("document.readyState", await_promise=False, timeout=1.5)
                    if wait_mode == "domcontentloaded" and state in ("interactive", "complete"):
                        break
                    if state == "complete":
                        break
                except Exception:
                    pass
                time.sleep(0.05)

        gate = check_page_gate(cdp)
        if gate:
            return gate
        meta = cdp.eval_js("({url: location.href, title: document.title || ''})", await_promise=False) or {}
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "url": meta.get("url", ""),
            "title": meta.get("title", ""),
            "nav_generation": nav_gen,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s))


def list_tabs(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """List open visible page tabs (filtering out devtools:// and extension background pages)."""
    t0 = time.perf_counter()
    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}

    pages = ep.get("pages") or []
    active_id = ep["page"].get("id")
    tabs = [
        {
            "index": idx,
            "id": str(p.get("id", "")),
            "title": str(p.get("title", "")),
            "url": str(p.get("url", "")),
            "active": p.get("id") == active_id,
        }
        for idx, p in enumerate(pages)
    ]
    return {
        "ok": True,
        "tier": "tier1_browser",
        "port": ep.get("port"),
        "active_target_id": active_id,
        "count": len(tabs),
        "tabs": tabs,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def new_tab(
    url: str = "about:blank",
    cdp_port: int | None = None,
    cdp_url: str | None = None,
    browser_context_id: str | None = None,
) -> dict[str, Any]:
    """Open a new browser tab (optionally in an isolated browser context) and set it as the active target."""
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS
    t0 = time.perf_counter()
    target_url = str(url or "about:blank").strip() or "about:blank"
    if "://" not in target_url and not target_url.startswith(("about:", "data:", "chrome:", "edge:", "file:")):
        target_url = f"https://{target_url}"
    ctx_id = str(browser_context_id).strip() if browser_context_id else None

    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}

    new_id: str | None = None
    new_ws: str | None = None

    create_params: dict[str, Any] = {"url": target_url}
    if ctx_id:
        create_params["browserContextId"] = ctx_id

    # Prefer CDP Target.createTarget over pooled WS; fallback to HTTP /json/new (default context only)
    create_err: str | None = None
    try:
        res = _run_cdp(
            lambda cdp, _tid, _ws: {"ok": True, "res": cdp.call("Target.createTarget", create_params)},
            cdp_port=cdp_port,
            cdp_url=cdp_url,
            preferred_ws_url=ep["page"]["webSocketDebuggerUrl"],
            preferred_target_id=ep["page"].get("id"),
        )
        if res.get("ok"):
            new_id = str((res.get("res") or {}).get("targetId") or "") or None
        else:
            create_err = str(res.get("error") or "")
    except Exception as exc:
        new_id = None
        create_err = str(exc)

    if not new_id and ctx_id:
        return {
            "ok": False,
            "code": "NEW_TAB_FAILED",
            "tier": "tier1_browser",
            "browser_context_id": ctx_id,
            "error": create_err or f"Failed to create target in browser context '{ctx_id}'.",
        }

    if not new_id and ep.get("port"):
        try:
            q_url = urllib.parse.quote(target_url, safe=":/?&=#")
            created = _http_cdp_action(
                str(ep.get("host", "127.0.0.1")),
                int(ep["port"]),
                f"/json/new?{q_url}",
                method="PUT",
                scheme=str(ep.get("scheme", "http")),
            )
            if isinstance(created, dict):
                new_id = created.get("id")
                new_ws = created.get("webSocketDebuggerUrl")
        except Exception as exc:
            return {"ok": False, "code": "NEW_TAB_FAILED", "tier": "tier1_browser", "error": str(exc)}

    if new_id:
        if ctx_id:
            CONTEXT_TRACKER.attach_target(ctx_id, new_id)
        with _ACTIVE_LOCK:
            _ACTIVE_TARGET_ID = new_id
            _ACTIVE_TARGET_WS = new_ws
        # Re-discover to get the new tab's WS URL cleanly
        refreshed = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
        if refreshed and refreshed["page"].get("id") == new_id:
            new_ws = refreshed["page"].get("webSocketDebuggerUrl")

    out: dict[str, Any] = {
        "ok": True,
        "tier": "tier1_browser",
        "target_id": new_id,
        "ws_url": new_ws,
        "url": target_url,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
    if ctx_id:
        out["browser_context_id"] = ctx_id
    return out


def _match_tab(pages: list[dict[str, Any]], query: str | int) -> tuple[int, dict[str, Any]] | None:
    if isinstance(query, int):
        if 0 <= query < len(pages):
            return query, pages[query]
        return None

    q = str(query).strip()
    if not q:
        return None
    # Exact target ID match
    for idx, p in enumerate(pages):
        if str(p.get("id", "")) == q:
            return idx, p
    # Numeric index match
    if q.isdigit():
        idx = int(q)
        if 0 <= idx < len(pages):
            return idx, pages[idx]
    # Substring match on title or URL
    q_low = q.lower()
    for idx, p in enumerate(pages):
        hay = f"{p.get('title', '')} {p.get('url', '')}".lower()
        if q_low in hay:
            return idx, p
    return None


def switch_tab(
    target_id_or_index_or_query: str | int,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Activate and track a browser tab by target ID, 0-based index, or title/URL substring."""
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    t0 = time.perf_counter()
    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}

    pages = ep.get("pages") or []
    matched = _match_tab(pages, target_id_or_index_or_query)
    if not matched:
        return {
            "ok": False,
            "code": "TAB_NOT_FOUND",
            "tier": "tier1_browser",
            "error": f"No tab matching '{target_id_or_index_or_query}'.",
            "available_count": len(pages),
        }

    idx, page = matched
    target_id = str(page.get("id", ""))
    ws_url = str(page.get("webSocketDebuggerUrl", ""))

    # Activate tab via CDP Target.activateTarget or HTTP /json/activate/{id}
    activated = False
    try:
        res = _run_cdp(
            lambda cdp, _tid, _ws: {"ok": True, "res": cdp.call("Target.activateTarget", {"targetId": target_id})},
            cdp_port=cdp_port,
            cdp_url=cdp_url,
            preferred_ws_url=ws_url,
            preferred_target_id=target_id,
        )
        activated = bool(res.get("ok"))
    except Exception:
        activated = False

    if not activated and ep.get("port") and target_id:
        try:
            _http_cdp_action(
                str(ep.get("host", "127.0.0.1")),
                int(ep["port"]),
                f"/json/activate/{target_id}",
                scheme=str(ep.get("scheme", "http")),
            )
        except Exception:
            pass

    with _ACTIVE_LOCK:
        _ACTIVE_TARGET_ID = target_id
        _ACTIVE_TARGET_WS = ws_url
        _ACTIVE_ENDPOINT_META = {
            "port": ep.get("port"),
            "host": ep.get("host", "127.0.0.1"),
            "scheme": ep.get("scheme", "http"),
            "target_id": target_id,
            "ws_url": ws_url,
            "custom_port": cdp_port,
            "custom_url": cdp_url,
        }

    return {
        "ok": True,
        "tier": "tier1_browser",
        "index": idx,
        "target_id": target_id,
        "title": str(page.get("title", "")),
        "url": str(page.get("url", "")),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def close_tab(
    target_id_or_index: str | int | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Close a tab by ID/index/query (or the current active tab if omitted) and evict its pooled socket."""
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    t0 = time.perf_counter()
    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return {"ok": False, "code": "NO_CDP_ENDPOINT", "tier": "tier1_browser", "error": "No active CDP browser endpoint."}

    pages = ep.get("pages") or []
    if target_id_or_index is None or target_id_or_index == "":
        page = ep["page"]
    else:
        matched = _match_tab(pages, target_id_or_index)
        if not matched:
            return {
                "ok": False,
                "code": "TAB_NOT_FOUND",
                "tier": "tier1_browser",
                "error": f"No tab matching '{target_id_or_index}'.",
            }
        _, page = matched

    target_id = str(page.get("id", ""))
    ws_url = str(page.get("webSocketDebuggerUrl", ""))

    closed = False
    control_ws = CDP_POOL.any_open_ws(exclude_ws=ws_url) or ws_url
    try:
        res = _run_cdp(
            lambda cdp, _tid, _ws: {"ok": True, "res": cdp.call("Target.closeTarget", {"targetId": target_id})},
            cdp_port=cdp_port,
            cdp_url=cdp_url,
            preferred_ws_url=control_ws,
            preferred_target_id=target_id if control_ws == ws_url else None,
        )
        closed = bool(res.get("ok"))
    except Exception:
        closed = False

    if not closed and ep.get("port") and target_id:
        try:
            _http_cdp_action(
                str(ep.get("host", "127.0.0.1")),
                int(ep["port"]),
                f"/json/close/{target_id}",
                scheme=str(ep.get("scheme", "http")),
            )
            closed = True
        except Exception as exc:
            return {"ok": False, "code": "CLOSE_TAB_FAILED", "tier": "tier1_browser", "error": str(exc)}

    CDP_POOL.evict(ws_url=ws_url, target_id=target_id)
    DOM_REF_CACHE.invalidate_target(target_id)
    CONTEXT_TRACKER.remove_target(target_id)
    _drop_nav_generation(target_id, ws_url)
    with _ACTIVE_LOCK:
        if _ACTIVE_TARGET_ID == target_id:
            _ACTIVE_TARGET_ID = None
            _ACTIVE_TARGET_WS = None
            _ACTIVE_ENDPOINT_META = None

    return {
        "ok": True,
        "tier": "tier1_browser",
        "closed_target_id": target_id,
        "title": str(page.get("title", "")),
        "url": str(page.get("url", "")),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def click_browser(
    selector: str | None = None,
    text: str | None = None,
    ref: str | None = None,
    button: str = "left",
    clicks: int = 1,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Click a browser DOM element via pooled CDP WebSocket using --ref, --selector, or --text."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_selector and not text and not norm_ref:
        return {"ok": False, "code": "MISSING_TARGET", "tier": "tier1_browser", "error": "Provide --ref, --selector, or --text for Tier 1 click."}

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        if norm_ref or eff_selector:
            js = f"""(() => {{
                {_js_query_helper()}
                const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
                if (!el) return {{found: false}};
                const pos = __viewportCenter(el);
                return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
            }})()"""
        else:
            js = f"""(() => {{
                {_js_query_helper()}
                const q = {json.dumps(str(text).lower())};
                const nodes = Array.from(document.querySelectorAll('a,button,input,select,textarea,[role="button"],[role="link"],[tabindex]'));
                for (const el of nodes) {{
                    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();
                    if (!txt || !txt.includes(q)) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const pos = __viewportCenter(el);
                    return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
                }}
                return {{found: false}};
            }})()"""

        target = cdp.eval_js(js)
        if not target or not target.get("found") or not target.get("visible"):
            return {"ok": False, "code": "ELEMENT_NOT_FOUND", "tier": "tier1_browser", "error": "Browser element not found or invisible."}

        cx = float(target["x"])
        cy = float(target["y"])
        btn = button if button in ("left", "right", "middle") else "left"
        click_count = max(1, int(clicks))

        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        for n in range(1, click_count + 1):
            cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": btn, "clickCount": n})
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": btn, "clickCount": n})

        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "button": btn,
            "clicks": click_count,
            "viewport_xy": [round(cx, 1), round(cy, 1)],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


def fill(
    selector: str | None = None,
    ref: str | None = None,
    text: str = "",
    clear: bool = True,
    enter: bool = False,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Set input/textarea/contenteditable value and dispatch input/change events (React/Vue/Angular safe)."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_selector and not norm_ref:
        return {"ok": False, "code": "MISSING_TARGET", "tier": "tier1_browser", "error": "Provide --selector or --ref for fill."}

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        js = f"""(() => {{
            {_js_query_helper()}
            const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
            if (!el) return {{found: false}};
            el.scrollIntoView({{block: 'center', inline: 'center'}});
            el.focus();
            const val = {json.dumps(str(text))};
            const doClear = {json.dumps(bool(clear))};
            const tag = el.tagName.toLowerCase();
            if (tag === 'input' || tag === 'textarea') {{
                const proto = tag === 'textarea' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                const nextVal = doClear ? val : ((el.value || '') + val);
                if (desc && desc.set) {{
                    desc.set.call(el, nextVal);
                }} else {{
                    el.value = nextVal;
                }}
                el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}}));
                return {{found: true, mode: tag, length: nextVal.length}};
            }}
            if (el.isContentEditable) {{
                if (doClear) el.textContent = '';
                el.textContent = (el.textContent || '') + val;
                el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}}));
                return {{found: true, mode: 'contenteditable', length: el.textContent.length}};
            }}
            if (tag === 'select') {{
                el.value = val;
                el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}}));
                return {{found: true, mode: 'select', length: val.length}};
            }}
            return {{found: true, mode: 'unsupported', tag}};
        }})()"""

        res = cdp.eval_js(js)
        if not res or not res.get("found"):
            return {
                "ok": False,
                "code": "ELEMENT_NOT_FOUND",
                "tier": "tier1_browser",
                "error": f"Element '{norm_ref or eff_selector}' not found.",
            }
        if res.get("mode") == "unsupported":
            return {
                "ok": False,
                "code": "ELEMENT_NOT_EDITABLE",
                "tier": "tier1_browser",
                "error": f"Element <{res.get('tag')}> is not editable.",
            }

        if enter:
            cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})

        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "cleared": bool(clear),
            "length": len(str(text)),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        if eff_selector:
            out["selector"] = eff_selector
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


def type_browser(
    selector: str | None = None,
    text: str = "",
    enter: bool = False,
    ref: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Focus element by selector/ref and insert text via CDP Input.insertText."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate
        if norm_ref or eff_selector:
            ok = cdp.eval_js(
                f"""(() => {{
                    {_js_query_helper()}
                    const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
                    if (!el) return false;
                    el.scrollIntoView({{block: 'center', inline: 'center'}});
                    el.focus();
                    return true;
                }})()"""
            )
            if not ok:
                return {
                    "ok": False,
                    "code": "ELEMENT_NOT_FOUND",
                    "tier": "tier1_browser",
                    "error": f"Selector '{norm_ref or eff_selector}' not found.",
                }

        cdp.call("Input.insertText", {"text": text})
        if enter:
            cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "length": len(text),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


def eval_js(
    expression: str,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Evaluate a JavaScript expression in the active tab and return JSON-serializable output."""
    t0 = time.perf_counter()
    expr = str(expression or "").strip()
    if not expr:
        return {"ok": False, "code": "MISSING_EXPRESSION", "tier": "tier1_browser", "error": "Provide --expr JavaScript expression."}

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate
        try:
            val = cdp.eval_js(expr, await_promise=True)
        except RuntimeError as exc:
            return {"ok": False, "code": "JS_EVAL_ERROR", "tier": "tier1_browser", "error": str(exc)}
        # Guarantee JSON serializability
        try:
            json.dumps(val)
            safe_val = val
        except TypeError:
            safe_val = repr(val)
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "result": safe_val,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=5.0)


def wait_for(
    selector: str | None = None,
    text: str | None = None,
    url_contains: str | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 50,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Wait until DOM selector appears, page text appears, and/or URL contains substring."""
    t0 = time.perf_counter()
    if not selector and not text and not url_contains:
        return {
            "ok": False,
            "code": "MISSING_TARGET",
            "tier": "tier1_browser",
            "error": "Provide --selector, --text, or --url for browser wait_for.",
        }

    timeout_s = max(0.05, int(timeout_ms) / 1000.0)
    sleep_s = max(0.015, int(poll_ms) / 1000.0)

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        deadline = time.perf_counter() + timeout_s
        probe_js = f"""(() => {{
            {_js_query_helper()}
            const sel = {json.dumps(selector)};
            const txt = {json.dumps(text.lower() if text else None)};
            const urlSub = {json.dumps(url_contains.lower() if url_contains else None)};
            const href = String(location.href || '');
            let urlOk = true;
            if (urlSub) urlOk = href.toLowerCase().includes(urlSub);
            let selOk = true;
            if (sel) {{
                const el = __findDeep(document, sel);
                if (!el) {{
                    selOk = false;
                }} else {{
                    const r = el.getBoundingClientRect();
                    selOk = (r.width > 0 && r.height > 0);
                }}
            }}
            let txtOk = true;
            if (txt) {{
                const bodyTxt = (document.body ? (document.body.innerText || document.body.textContent || '') : '').toLowerCase();
                txtOk = bodyTxt.includes(txt);
            }}
            return {{matched: urlOk && selOk && txtOk, url: href, urlOk, selOk, txtOk}};
        }})()"""

        while True:
            gate = check_page_gate(cdp)
            if gate:
                return gate
            state = cdp.eval_js(probe_js, await_promise=False) or {}
            if state.get("matched"):
                return {
                    "ok": True,
                    "tier": "tier1_browser",
                    "background": True,
                    "url": state.get("url", ""),
                    "selector": selector,
                    "text": text,
                    "url_contains": url_contains,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            if time.perf_counter() >= deadline:
                break
            time.sleep(min(sleep_s, max(0.005, deadline - time.perf_counter())))

        return {
            "ok": False,
            "code": "WAIT_TIMEOUT",
            "tier": "tier1_browser",
            "error": f"Timed out after {timeout_ms}ms waiting for browser condition.",
            "selector": selector,
            "text": text,
            "url_contains": url_contains,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s + 1.0))


def hover(
    selector: str | None = None,
    ref: str | None = None,
    x: float | None = None,
    y: float | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Hover over a DOM element (by --ref or --selector) or viewport coordinates via CDP mouseMoved."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_selector and not norm_ref and (x is None or y is None):
        return {"ok": False, "code": "MISSING_TARGET", "tier": "tier1_browser", "error": "Provide --ref, --selector, or --x/--y for hover."}

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        if norm_ref or eff_selector:
            js = f"""(() => {{
                {_js_query_helper()}
                const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
                if (!el) return {{found: false}};
                const pos = __viewportCenter(el);
                return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
            }})()"""
            target = cdp.eval_js(js)
            if not target or not target.get("found") or not target.get("visible"):
                return {"ok": False, "code": "ELEMENT_NOT_FOUND", "tier": "tier1_browser", "error": "Element to hover not found or invisible."}
            cx, cy = float(target["x"]), float(target["y"])
        else:
            cx, cy = float(x), float(y)

        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "viewport_xy": [round(cx, 1), round(cy, 1)],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


def select_option(
    selector: str | None = None,
    ref: str | None = None,
    value: str | None = None,
    label: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Select an option in an HTML <select> element by value or visible label."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_selector and not norm_ref:
        return {"ok": False, "code": "MISSING_TARGET", "tier": "tier1_browser", "error": "Provide --selector or --ref for select."}
    if value is None and label is None:
        return {"ok": False, "code": "MISSING_OPTION", "tier": "tier1_browser", "error": "Provide --value or --label for select."}

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        js = f"""(() => {{
            {_js_query_helper()}
            const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
            if (!el) return {{found: false}};
            if (el.tagName.toLowerCase() !== 'select') return {{found: true, isSelect: false, tag: el.tagName.toLowerCase()}};
            const wantVal = {json.dumps(value)};
            const wantLbl = {json.dumps(label)};
            let matched = null;
            for (const opt of Array.from(el.options)) {{
                if (wantVal !== null && opt.value === wantVal) {{
                    matched = opt;
                    break;
                }}
                if (wantLbl !== null) {{
                    const otxt = (opt.textContent || opt.label || '').trim();
                    if (otxt === wantLbl || otxt.toLowerCase() === wantLbl.toLowerCase()) {{
                        matched = opt;
                        break;
                    }}
                }}
            }}
            if (!matched) return {{found: true, isSelect: true, optionFound: false}};
            el.focus();
            matched.selected = true;
            el.value = matched.value;
            el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}}));
            el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}}));
            return {{
                found: true,
                isSelect: true,
                optionFound: true,
                value: matched.value,
                label: (matched.textContent || matched.label || '').trim()
            }};
        }})()"""
        res = cdp.eval_js(js)
        if not res or not res.get("found"):
            return {"ok": False, "code": "ELEMENT_NOT_FOUND", "tier": "tier1_browser", "error": "Select element not found."}
        if not res.get("isSelect"):
            return {"ok": False, "code": "INVALID_ELEMENT", "tier": "tier1_browser", "error": f"Target <{res.get('tag')}> is not a <select>."}
        if not res.get("optionFound"):
            return {"ok": False, "code": "OPTION_NOT_FOUND", "tier": "tier1_browser", "error": "Requested option value/label not found."}
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "selected_value": res.get("value", ""),
            "selected_label": res.get("label", ""),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


_CDP_KEY_SPECS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "del": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "),
    " ": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "down": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
    "insert": ("Insert", "Insert", 45, ""),
}
for _fn in range(1, 13):
    _CDP_KEY_SPECS[f"f{_fn}"] = (f"F{_fn}", f"F{_fn}", 111 + _fn, "")

_MODIFIER_BITS: dict[str, int] = {
    "alt": 1,
    "ctrl": 2,
    "control": 2,
    "meta": 4,
    "cmd": 4,
    "win": 4,
    "shift": 8,
}


def press_key(
    key: str,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Dispatch a keyboard key (or combo like Control+a / Enter / Escape) via CDP Input.dispatchKeyEvent."""
    t0 = time.perf_counter()
    raw = str(key or "").strip()
    if not raw:
        return {"ok": False, "code": "MISSING_KEY", "tier": "tier1_browser", "error": "Provide --key to press."}

    parts = [p.strip() for p in raw.split("+") if p.strip()]
    modifiers = 0
    main_key = parts[-1] if parts else raw
    for mod in parts[:-1]:
        modifiers |= _MODIFIER_BITS.get(mod.lower(), 0)

    spec = _CDP_KEY_SPECS.get(main_key.lower())
    if spec:
        key_name, code_name, vk, text_ch = spec
    elif len(main_key) == 1:
        key_name = main_key
        code_name = f"Key{main_key.upper()}" if main_key.isalpha() else (f"Digit{main_key}" if main_key.isdigit() else "")
        vk = ord(main_key.upper())
        text_ch = main_key if modifiers == 0 or modifiers == 8 else ""
    else:
        key_name = main_key
        code_name = main_key
        vk = 0
        text_ch = ""

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate
        down_params: dict[str, Any] = {
            "type": "keyDown",
            "key": key_name,
            "modifiers": modifiers,
        }
        if code_name:
            down_params["code"] = code_name
        if vk:
            down_params["windowsVirtualKeyCode"] = vk
            down_params["nativeVirtualKeyCode"] = vk
        if text_ch:
            down_params["text"] = text_ch
            down_params["unmodifiedText"] = text_ch

        up_params: dict[str, Any] = {
            "type": "keyUp",
            "key": key_name,
            "modifiers": modifiers,
        }
        if code_name:
            up_params["code"] = code_name
        if vk:
            up_params["windowsVirtualKeyCode"] = vk
            up_params["nativeVirtualKeyCode"] = vk

        cdp.call("Input.dispatchKeyEvent", down_params)
        cdp.call("Input.dispatchKeyEvent", up_params)
        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "key": raw,
            "modifiers": modifiers,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=3.0)


def scroll_browser(
    delta_y: int | None = None,
    delta_x: int | None = None,
    selector: str | None = None,
    ref: str | None = None,
    dy: int | None = None,
    dx: int | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Scroll viewport or inner-scroll container via CDP Input.dispatchMouseEvent(mouseWheel)."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err

    if delta_y is not None or delta_x is not None:
        wheel_dy = float(delta_y or 0)
        wheel_dx = float(delta_x or 0)
    elif dy is not None or dx is not None:
        # Legacy notch units: negative dy scrolls down -> positive CDP deltaY
        wheel_dy = float(-int(dy if dy is not None else -3) * 120)
        wheel_dx = float(-int(dx or 0) * 120)
    else:
        wheel_dy = 360.0
        wheel_dx = 0.0

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        if norm_ref or eff_selector:
            js = f"""(() => {{
                {_js_query_helper()}
                const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
                if (!el) return {{found: false}};
                const pos = __viewportCenter(el);
                return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
            }})()"""
            target = cdp.eval_js(js)
            if not target or not target.get("found") or not target.get("visible"):
                return {
                    "ok": False,
                    "code": "ELEMENT_NOT_FOUND",
                    "tier": "tier1_browser",
                    "error": f"Scroll target '{norm_ref or eff_selector}' not found or invisible.",
                }
            cx, cy = float(target["x"]), float(target["y"])
        else:
            vp = cdp.eval_js("({w: window.innerWidth || 800, h: window.innerHeight || 600})", await_promise=False) or {}
            cx = float(vp.get("w", 800)) / 2.0
            cy = float(vp.get("h", 600)) / 2.0

        cdp.call(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": cx,
                "y": cy,
                "deltaX": wheel_dx,
                "deltaY": wheel_dy,
            },
        )
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "viewport_xy": [round(cx, 1), round(cy, 1)],
            "delta_x": wheel_dx,
            "delta_y": wheel_dy,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if norm_ref:
            out["ref"] = norm_ref
        if eff_selector:
            out["selector"] = eff_selector
        return out

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


def screenshot_browser(
    out_path: str | None = None,
    full_page: bool = False,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Capture a background-safe PNG screenshot via CDP Page.captureScreenshot (works even when occluded/sandboxed)."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, target_id: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        params: dict[str, Any] = {"format": "png"}
        if full_page:
            params["captureBeyondViewport"] = True
            try:
                metrics = cdp.call("Page.getLayoutMetrics")
                content = metrics.get("cssContentSize") or metrics.get("contentSize")
                if isinstance(content, dict) and content.get("width") and content.get("height"):
                    params["clip"] = {
                        "x": 0,
                        "y": 0,
                        "width": float(content["width"]),
                        "height": float(content["height"]),
                        "scale": 1,
                    }
            except Exception:
                pass

        res = cdp.call("Page.captureScreenshot", params, timeout=6.0)
        b64 = res.get("data")
        if not b64:
            return {"ok": False, "code": "SCREENSHOT_FAILED", "tier": "tier1_browser", "error": "CDP returned empty screenshot."}

        raw_bytes = base64.b64decode(b64)
        if out_path:
            dest = Path(out_path)
        else:
            snap_dir = get_state_dir() / "snapshots"
            snap_dir.mkdir(parents=True, exist_ok=True)
            dest = snap_dir / f"browser_{int(time.time() * 1000)}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)

        return {
            "ok": True,
            "tier": "tier1_browser",
            "background": True,
            "image_path": str(dest),
            "full_page": bool(full_page),
            "target_id": target_id,
            "bytes": len(raw_bytes),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=6.0)


def extract_browser(
    selector: str = "body",
    ref: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Extract clean text content from the page or a specific DOM element via pooled CDP WebSocket."""
    t0 = time.perf_counter()
    eff_selector, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector or "body", ref)
    if ref_err:
        return ref_err

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate
        data = cdp.eval_js(
            f"""(() => {{
                {_js_query_helper()}
                const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector or "body")});
                return {{
                    url: location.href,
                    title: document.title,
                    text: el ? (el.innerText || el.textContent || '') : ''
                }};
            }})()"""
        ) or {}
        return {
            "ok": True,
            "tier": "tier1_browser",
            "url": data.get("url", ""),
            "title": data.get("title", ""),
            "text": str(data.get("text", ""))[:16000],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=ref_entry.get("ws_url") if ref_entry else None,
        preferred_target_id=ref_entry.get("target_id") if ref_entry else None,
        timeout=3.0,
    )


_ALLOWED_DOWNLOAD_BEHAVIORS: frozenset[str] = frozenset(
    {"allow", "allowAndName", "deny", "default"}
)


def set_download_dir(
    download_dir: str,
    *,
    behavior: str = "allow",
    browser_context_id: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Configure CDP download directory and enable download lifecycle events."""
    t0 = time.perf_counter()
    raw_dir = str(download_dir or "").strip()
    if not raw_dir:
        return {
            "ok": False,
            "code": "MISSING_DOWNLOAD_DIR",
            "tier": "tier1_browser",
            "error": "Provide a download directory path.",
        }
    if "\x00" in raw_dir:
        return {
            "ok": False,
            "code": "INVALID_DOWNLOAD_DIR",
            "tier": "tier1_browser",
            "error": "Download directory path contains null byte.",
        }
    eff_behavior = str(behavior or "allow").strip()
    if eff_behavior not in _ALLOWED_DOWNLOAD_BEHAVIORS:
        return {
            "ok": False,
            "code": "INVALID_BEHAVIOR",
            "tier": "tier1_browser",
            "error": f"Unsupported download behavior '{eff_behavior}'. Use allow, allowAndName, deny, or default.",
        }

    resolved_dir = Path(raw_dir).expanduser().resolve()
    allow_downloads = eff_behavior in ("allow", "allowAndName")
    if allow_downloads:
        try:
            resolved_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "ok": False,
                "code": "INVALID_DOWNLOAD_DIR",
                "tier": "tier1_browser",
                "download_dir": str(resolved_dir),
                "error": str(exc),
            }

    ctx_id = str(browser_context_id).strip() if browser_context_id else None

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        params: dict[str, Any] = {
            "behavior": eff_behavior,
            "eventsEnabled": allow_downloads,
        }
        if allow_downloads:
            params["downloadPath"] = str(resolved_dir)
        if ctx_id:
            params["browserContextId"] = ctx_id

        fallback_used: str | None = None
        try:
            cdp.call("Browser.setDownloadBehavior", params)
        except RuntimeError as primary_exc:
            page_params: dict[str, Any] = {"behavior": eff_behavior}
            if allow_downloads:
                page_params["downloadPath"] = str(resolved_dir)
            try:
                cdp.call("Page.setDownloadBehavior", page_params)
                fallback_used = "Page.setDownloadBehavior"
            except RuntimeError:
                raise primary_exc

        DOWNLOAD_TRACKER.set_download_dir(
            str(resolved_dir) if allow_downloads else None,
            behavior=eff_behavior,
        )
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "download_dir": str(resolved_dir),
            "behavior": eff_behavior,
            "events_enabled": allow_downloads,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if fallback_used:
            out["fallback"] = fallback_used
        if ctx_id:
            out["browser_context_id"] = ctx_id
        return out

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def list_downloads() -> dict[str, Any]:
    """Return all tracked downloads after draining pending CDP download events."""
    CDP_POOL.pump_events()
    items = DOWNLOAD_TRACKER.list_downloads()
    return {
        "ok": True,
        "tier": "tier1_browser",
        "download_dir": DOWNLOAD_TRACKER.get_download_dir(),
        "count": len(items),
        "items": items,
    }


def download_status(guid: str | None = None) -> dict[str, Any]:
    """Return status for a single download guid or a summary across all tracked downloads."""
    CDP_POOL.pump_events()
    if guid is not None and str(guid).strip():
        key = str(guid).strip()
        rec = DOWNLOAD_TRACKER.get(key)
        if rec is None:
            return {
                "ok": False,
                "code": "DOWNLOAD_NOT_FOUND",
                "tier": "tier1_browser",
                "guid": key,
                "error": f"No tracked download with guid '{key}'.",
            }
        return {"ok": True, "tier": "tier1_browser", **rec}
    return {"ok": True, "tier": "tier1_browser", **DOWNLOAD_TRACKER.summary()}


def download_progress(guid: str | None = None) -> dict[str, Any]:
    """Return a lightweight progress percentage snapshot for one or all downloads."""
    CDP_POOL.pump_events()
    return DOWNLOAD_TRACKER.progress(guid=guid)


def create_browser_context(
    *,
    dispose_on_detach: bool = False,
    proxy_server: str | None = None,
    url: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Create an isolated CDP browser context via Target.createBrowserContext."""
    t0 = time.perf_counter()
    proxy = str(proxy_server).strip() if proxy_server else None
    target_url = str(url).strip() if url else None
    if target_url and "://" not in target_url and not target_url.startswith(
        ("about:", "data:", "chrome:", "edge:", "file:")
    ):
        target_url = f"https://{target_url}"

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        params: dict[str, Any] = {"disposeOnDetach": bool(dispose_on_detach)}
        if proxy:
            params["proxyServer"] = proxy
        res = cdp.call("Target.createBrowserContext", params)
        ctx_id = str(res.get("browserContextId") or "").strip()
        if not ctx_id:
            return {
                "ok": False,
                "code": "CONTEXT_CREATE_FAILED",
                "tier": "tier1_browser",
                "error": "CDP did not return a browserContextId.",
            }

        CONTEXT_TRACKER.add(
            ctx_id,
            dispose_on_detach=bool(dispose_on_detach),
            proxy_server=proxy,
        )
        out: dict[str, Any] = {
            "ok": True,
            "tier": "tier1_browser",
            "context_id": ctx_id,
            "browser_context_id": ctx_id,
            "dispose_on_detach": bool(dispose_on_detach),
            "proxy_server": proxy,
        }
        if target_url:
            try:
                t_res = cdp.call(
                    "Target.createTarget",
                    {"url": target_url, "browserContextId": ctx_id},
                )
            except RuntimeError as exc:
                return {
                    "ok": False,
                    "code": "NEW_TAB_FAILED",
                    "tier": "tier1_browser",
                    "context_id": ctx_id,
                    "browser_context_id": ctx_id,
                    "error": str(exc),
                }
            new_tid = str(t_res.get("targetId") or "").strip() or None
            if new_tid:
                CONTEXT_TRACKER.attach_target(ctx_id, new_tid)
            out["target_id"] = new_tid
            out["url"] = target_url
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return out

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def list_browser_contexts(
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """List active CDP browser contexts and reconcile locally tracked context metadata."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        res = cdp.call("Target.getBrowserContexts")
        raw_ids = [str(cid) for cid in (res.get("browserContextIds") or []) if str(cid).strip()]
        tracked_ids = CONTEXT_TRACKER.reconcile(raw_ids)
        contexts: list[dict[str, Any]] = []
        for cid in raw_ids:
            meta = CONTEXT_TRACKER.get(cid)
            if meta is not None:
                contexts.append({**meta, "tracked": True})
            else:
                contexts.append(
                    {
                        "context_id": cid,
                        "tracked": False,
                        "dispose_on_detach": None,
                        "proxy_server": None,
                        "created_at": None,
                        "target_ids": [],
                    }
                )
        return {
            "ok": True,
            "tier": "tier1_browser",
            "count": len(contexts),
            "tracked_count": len(tracked_ids),
            "context_ids": raw_ids,
            "contexts": contexts,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def close_browser_context(
    context_id: str,
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Dispose an isolated CDP browser context and evict any tracked targets inside it."""
    global _ACTIVE_TARGET_ID, _ACTIVE_TARGET_WS, _ACTIVE_ENDPOINT_META
    t0 = time.perf_counter()
    cid = str(context_id or "").strip()
    if not cid:
        return {
            "ok": False,
            "code": "MISSING_CONTEXT_ID",
            "tier": "tier1_browser",
            "error": "Provide a browser context_id to close.",
        }

    tracked_targets = CONTEXT_TRACKER.target_ids(cid)
    exclude_ws: str | None = None
    if tracked_targets:
        with CDP_POOL._lock:
            for tid in tracked_targets:
                ws_candidate = CDP_POOL._target_to_ws.get(tid)
                if ws_candidate:
                    exclude_ws = ws_candidate
                    break
    preferred_ws = CDP_POOL.any_open_ws(exclude_ws=exclude_ws) if exclude_ws else None

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        cdp.call("Target.disposeBrowserContext", {"browserContextId": cid})
        return {"ok": True}

    res = _run_cdp(
        _op,
        cdp_port=cdp_port,
        cdp_url=cdp_url,
        preferred_ws_url=preferred_ws,
        timeout=4.0,
    )
    if not res.get("ok"):
        return res

    removed = CONTEXT_TRACKER.remove(cid)
    closed_targets = list(removed.get("target_ids") or []) if removed else list(tracked_targets)
    for tid in closed_targets:
        ws_url: str | None = None
        with CDP_POOL._lock:
            ws_url = CDP_POOL._target_to_ws.get(tid)
        CDP_POOL.evict(ws_url=ws_url, target_id=tid)
        DOM_REF_CACHE.invalidate_target(tid)
        _drop_nav_generation(tid, ws_url)
        with _ACTIVE_LOCK:
            if _ACTIVE_TARGET_ID == tid:
                _ACTIVE_TARGET_ID = None
                _ACTIVE_TARGET_WS = None
                _ACTIVE_ENDPOINT_META = None

    return {
        "ok": True,
        "tier": "tier1_browser",
        "context_id": cid,
        "was_tracked": removed is not None,
        "closed_target_ids": closed_targets,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _classify_clipboard_error(err_name: str, err_msg: str) -> str:
    low_name = str(err_name or "").lower()
    low_msg = str(err_msg or "").lower()
    if (
        low_name in ("notallowederror", "securityerror")
        or "permission" in low_msg
        or "denied" in low_msg
        or "not allowed" in low_msg
    ):
        return "CLIPBOARD_PERMISSION_DENIED"
    return "CLIPBOARD_ERROR"


def cdp_clipboard_get(
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Read browser clipboard text via CDP Runtime.evaluate navigator.clipboard.readText()."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        js = """(async () => {
            if (!navigator.clipboard || typeof navigator.clipboard.readText !== 'function') {
                return {ok: false, code: 'CLIPBOARD_UNAVAILABLE', error: 'Clipboard API unavailable on this origin.'};
            }
            try {
                const text = await navigator.clipboard.readText();
                return {ok: true, text: String(text ?? '')};
            } catch (err) {
                const name = (err && err.name) ? String(err.name) : '';
                const msg = (err && err.message) ? String(err.message) : String(err);
                return {ok: false, error_name: name, error: msg};
            }
        })()"""
        try:
            res = cdp.eval_js(js, await_promise=True, timeout=4.0)
        except RuntimeError as exc:
            msg = str(exc)
            return {
                "ok": False,
                "code": _classify_clipboard_error("", msg),
                "tier": "tier1_browser",
                "error": msg,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if isinstance(res, str):
            return {
                "ok": True,
                "tier": "tier1_browser",
                "text": res,
                "length": len(res),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if isinstance(res, dict) and res.get("ok"):
            text_val = str(res.get("text") or "")
            return {
                "ok": True,
                "tier": "tier1_browser",
                "text": text_val,
                "length": len(text_val),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if isinstance(res, dict) and res.get("ok") is False:
            err_msg = str(res.get("error") or "Clipboard read denied.")
            err_code = str(res.get("code") or _classify_clipboard_error(str(res.get("error_name") or ""), err_msg))
            return {
                "ok": False,
                "code": err_code,
                "tier": "tier1_browser",
                "error": err_msg,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        return {
            "ok": False,
            "code": "CLIPBOARD_ERROR",
            "tier": "tier1_browser",
            "error": "Unexpected response from navigator.clipboard.readText().",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def cdp_clipboard_set(
    text: str,
    *,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Write browser clipboard text via CDP after best-effort Browser.grantPermissions (strict semantics)."""
    t0 = time.perf_counter()
    payload_text = str(text if text is not None else "")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        gate = check_page_gate(cdp)
        if gate:
            return gate

        origin = ""
        permission_granted = False
        try:
            raw_origin = cdp.eval_js("location.origin", await_promise=False, timeout=2.0)
            if isinstance(raw_origin, str):
                origin = raw_origin.strip()
        except Exception:
            origin = ""

        if origin.startswith(("http://", "https://")):
            try:
                cdp.call(
                    "Browser.grantPermissions",
                    {
                        "permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"],
                        "origin": origin,
                    },
                )
                permission_granted = True
            except Exception:
                permission_granted = False

        js = f"""(async () => {{
            if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {{
                return {{ok: false, code: 'CLIPBOARD_UNAVAILABLE', error: 'Clipboard API unavailable on this origin.'}};
            }}
            try {{
                await navigator.clipboard.writeText({json.dumps(payload_text)});
                return {{ok: true}};
            }} catch (err) {{
                const name = (err && err.name) ? String(err.name) : '';
                const msg = (err && err.message) ? String(err.message) : String(err);
                return {{ok: false, error_name: name, error: msg}};
            }}
        }})()"""
        try:
            res = cdp.eval_js(js, await_promise=True, timeout=4.0)
        except RuntimeError as exc:
            msg = str(exc)
            return {
                "ok": False,
                "code": _classify_clipboard_error("", msg),
                "tier": "tier1_browser",
                "permission_granted": permission_granted,
                "origin": origin or None,
                "error": msg,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if isinstance(res, dict) and res.get("ok"):
            return {
                "ok": True,
                "tier": "tier1_browser",
                "length": len(payload_text),
                "permission_granted": permission_granted,
                "origin": origin or None,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if isinstance(res, dict) and res.get("ok") is False:
            err_msg = str(res.get("error") or "Clipboard write denied.")
            err_code = str(res.get("code") or _classify_clipboard_error(str(res.get("error_name") or ""), err_msg))
            return {
                "ok": False,
                "code": err_code,
                "tier": "tier1_browser",
                "permission_granted": permission_granted,
                "origin": origin or None,
                "error": err_msg,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        return {
            "ok": False,
            "code": "CLIPBOARD_ERROR",
            "tier": "tier1_browser",
            "permission_granted": permission_granted,
            "origin": origin or None,
            "error": "Unexpected response from navigator.clipboard.writeText().",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)

