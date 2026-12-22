"""CDP download lifecycle, isolated browser contexts, and strict clipboard ops."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any

_WILL_BEGIN = frozenset({"Browser.downloadWillBegin", "Page.downloadWillBegin"})
_PROGRESS = frozenset({"Browser.downloadProgress", "Page.downloadProgress"})
_ALLOWED_BEHAVIORS = frozenset({"allow", "allowAndName", "deny", "default"})


def _norm_dl_state(raw: Any) -> str:
    low = str(raw or "inProgress").strip().lower()
    if low == "completed":
        return "completed"
    return "canceled" if low in ("canceled", "cancelled") else "inProgress"


def _pct(received: int, total: int, state: str) -> float:
    if state == "completed":
        return 100.0
    return round(min(100.0, max(0.0, (received / total) * 100.0)), 2) if total > 0 else 0.0


def _non_neg_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


class DownloadTracker:
    """Thread-safe tracker for CDP Browser/Page download lifecycle events."""

    def __init__(self, max_entries: int = 500) -> None:
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._downloads: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._download_dir: str | None = None
        self._behavior = "allow"

    def set_download_dir(self, download_dir: str | None, behavior: str = "allow") -> None:
        with self._lock:
            self._download_dir = str(download_dir) if download_dir else None
            self._behavior = str(behavior or "allow")

    def get_download_dir(self) -> str | None:
        with self._lock:
            return self._download_dir

    def _target_path(
        self, guid: str, suggested: str, d_dir: str | None, explicit: str | None = None
    ) -> str | None:
        if explicit:
            return str(explicit)
        if not d_dir:
            return None
        name = guid if self._behavior == "allowAndName" else (Path(suggested).name if suggested else guid)
        return str(Path(d_dir) / (name or guid))

    def _evict_if_needed(self) -> None:
        while len(self._order) > self.max_entries:
            idx = next(
                (i for i, g in enumerate(self._order) if (self._downloads.get(g) or {}).get("state") != "inProgress"),
                0,
            )
            self._downloads.pop(self._order.pop(idx), None)

    def handle_cdp_event(self, method: str, params: dict[str, Any] | None) -> bool:
        """Process Browser/Page download events; return True if handled."""
        if method not in _WILL_BEGIN and method not in _PROGRESS:
            return False
        data = params if isinstance(params, dict) else {}
        guid = str(data.get("guid") or "").strip()
        if not guid:
            return False
        now = time.time()
        with self._lock:
            rec = self._downloads.get(guid)
            if method in _WILL_BEGIN:
                url = str(data.get("url") or (rec or {}).get("url") or "")
                suggested = str(data.get("suggestedFilename") or (rec or {}).get("suggested_filename") or "")
                d_dir = (rec or {}).get("download_dir") or self._download_dir
                t_path = self._target_path(guid, suggested, d_dir, data.get("filePath"))
                if rec is None:
                    self._downloads[guid] = {
                        "guid": guid, "url": url, "suggested_filename": suggested, "target_path": t_path,
                        "state": "inProgress", "received_bytes": 0, "total_bytes": 0, "progress_pct": 0.0,
                        "started_at": now, "updated_at": now, "download_dir": d_dir,
                    }
                    self._order.append(guid)
                    self._evict_if_needed()
                else:
                    rec.update(url=url, suggested_filename=suggested, download_dir=d_dir, updated_at=now)
                    if t_path:
                        rec["target_path"] = t_path
                return True

            recv, total = _non_neg_int(data.get("receivedBytes")), _non_neg_int(data.get("totalBytes"))
            state = _norm_dl_state(data.get("state"))
            explicit = data.get("filePath")
            if rec is None:
                d_dir = self._download_dir
                self._downloads[guid] = {
                    "guid": guid, "url": "", "suggested_filename": "",
                    "target_path": self._target_path(guid, "", d_dir, explicit),
                    "state": state, "received_bytes": recv, "total_bytes": total,
                    "progress_pct": _pct(recv, total, state), "started_at": now, "updated_at": now,
                    "download_dir": d_dir,
                }
                self._order.append(guid)
                self._evict_if_needed()
            else:
                eff_total = total if total > 0 else int(rec.get("total_bytes") or 0)
                rec.update(
                    received_bytes=recv, total_bytes=eff_total, state=state,
                    progress_pct=_pct(recv, eff_total, state), updated_at=now,
                )
                if explicit:
                    rec["target_path"] = str(explicit)
                elif not rec.get("target_path"):
                    rec["target_path"] = self._target_path(
                        guid, str(rec.get("suggested_filename") or ""), rec.get("download_dir") or self._download_dir
                    )
            return True

    def list_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._downloads[g]) for g in self._order if g in self._downloads]

    def get(self, guid: str) -> dict[str, Any] | None:
        key = str(guid or "").strip()
        if not key:
            return None
        with self._lock:
            rec = self._downloads.get(key)
            return dict(rec) if rec is not None else None

    def summary(self) -> dict[str, Any]:
        with self._lock:
            items = self.list_downloads()
            counts = {s: sum(1 for it in items if it["state"] == s) for s in ("inProgress", "completed", "canceled")}
            return {
                "download_dir": self._download_dir, "count": len(items),
                "in_progress": counts["inProgress"], "completed": counts["completed"], "canceled": counts["canceled"],
                "latest": items[-1] if items else None, "items": items,
            }

    def progress(self, guid: str | None = None) -> dict[str, Any]:
        with self._lock:
            if guid:
                key = str(guid).strip()
                rec = self._downloads.get(key)
                if rec is None:
                    return {"ok": False, "code": "DOWNLOAD_NOT_FOUND", "tier": "tier1_browser",
                            "guid": key, "error": f"No tracked download with guid '{key}'."}
                fields = ("guid", "state", "received_bytes", "total_bytes", "progress_pct", "target_path")
                return {"ok": True, "tier": "tier1_browser", **{k: rec[k] for k in fields}}

            fields = ("guid", "suggested_filename", "state", "received_bytes", "total_bytes", "progress_pct")
            items = [{k: self._downloads[g][k] for k in fields} for g in self._order if g in self._downloads]
            active_count = sum(1 for it in items if it["state"] == "inProgress")
            if not items:
                overall = 0.0
            else:
                unknown_active = any(it["state"] == "inProgress" and it["total_bytes"] <= 0 for it in items)
                total_all = sum(it["total_bytes"] for it in items if it["total_bytes"] > 0)
                recv_all = sum(it["received_bytes"] for it in items if it["total_bytes"] > 0)
                overall = (
                    round(min(100.0, max(0.0, (recv_all / total_all) * 100.0)), 2)
                    if total_all > 0 and not unknown_active
                    else round(sum(it["progress_pct"] for it in items) / len(items), 2)
                )
            return {"ok": True, "tier": "tier1_browser", "count": len(items),
                    "active_count": active_count, "overall_pct": overall, "items": items}

    def clear(self) -> None:
        with self._lock:
            self._downloads.clear()
            self._order.clear()
            self._download_dir = None
            self._behavior = "allow"


class BrowserContextTracker:
    """Thread-safe tracker for CDP isolated browser contexts and their targets."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._contexts: dict[str, dict[str, Any]] = {}
        self._target_to_context: dict[str, str] = {}

    def _copy(self, rec: dict[str, Any]) -> dict[str, Any]:
        return {**rec, "target_ids": list(rec["target_ids"])}

    def add(self, context_id: str, *, dispose_on_detach: bool = False, proxy_server: str | None = None) -> dict[str, Any]:
        cid = str(context_id).strip()
        with self._lock:
            rec = {"context_id": cid, "dispose_on_detach": bool(dispose_on_detach),
                   "proxy_server": str(proxy_server) if proxy_server else None,
                   "created_at": time.time(), "target_ids": []}
            self._contexts[cid] = rec
            return self._copy(rec)

    def attach_target(self, context_id: str, target_id: str) -> None:
        cid, tid = str(context_id or "").strip(), str(target_id or "").strip()
        if not cid or not tid:
            return
        with self._lock:
            rec = self._contexts.get(cid)
            if rec is None:
                rec = {"context_id": cid, "dispose_on_detach": False, "proxy_server": None,
                       "created_at": time.time(), "target_ids": []}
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
                self._contexts[cid]["target_ids"] = [t for t in self._contexts[cid]["target_ids"] if t != tid]

    def remove(self, context_id: str) -> dict[str, Any] | None:
        cid = str(context_id or "").strip()
        with self._lock:
            rec = self._contexts.pop(cid, None)
            if rec is None:
                return None
            for tid in rec.get("target_ids") or []:
                if self._target_to_context.get(tid) == cid:
                    self._target_to_context.pop(tid, None)
            return self._copy(rec)

    def reconcile(self, live_context_ids: list[str]) -> list[str]:
        """Drop tracked contexts absent from the browser; return remaining IDs."""
        live = {str(c).strip() for c in live_context_ids if str(c).strip()}
        with self._lock:
            for cid in [c for c in self._contexts if c not in live]:
                self.remove(cid)
            return list(self._contexts)

    def get(self, context_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._contexts.get(str(context_id or "").strip())
            return self._copy(rec) if rec is not None else None

    def target_ids(self, context_id: str) -> list[str]:
        with self._lock:
            rec = self._contexts.get(str(context_id or "").strip())
            return list(rec["target_ids"]) if rec else []

    def count(self) -> int:
        with self._lock:
            return len(self._contexts)

    def clear(self) -> None:
        with self._lock:
            self._contexts.clear()
            self._target_to_context.clear()


def _classify_clipboard_error(err_name: str, err_msg: str) -> str:
    low_n, low_m = str(err_name or "").lower(), str(err_msg or "").lower()
    if low_n in ("notallowederror", "securityerror") or any(k in low_m for k in ("permission", "denied", "not allowed")):
        return "CLIPBOARD_PERMISSION_DENIED"
    return "CLIPBOARD_ERROR"


def set_download_dir(
    download_dir: str,
    *,
    behavior: str = "allow",
    browser_context_id: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Configure CDP download directory and enable download lifecycle events."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()
    raw_dir = str(download_dir or "").strip()
    if not raw_dir:
        return _cp._err("MISSING_DOWNLOAD_DIR", "Provide a download directory path.")
    if "\x00" in raw_dir:
        return _cp._err("INVALID_DOWNLOAD_DIR", "Download directory path contains null byte.")
    eff_behavior = str(behavior or "allow").strip()
    if eff_behavior not in _ALLOWED_BEHAVIORS:
        return _cp._err("INVALID_BEHAVIOR", f"Unsupported download behavior '{eff_behavior}'. Use allow, allowAndName, deny, or default.")

    resolved = Path(raw_dir).expanduser().resolve()
    allow = eff_behavior in ("allow", "allowAndName")
    if allow:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return _cp._err("INVALID_DOWNLOAD_DIR", str(exc), download_dir=str(resolved))
    ctx_id = str(browser_context_id).strip() if browser_context_id else None

    def _op(cdp: Any, _tid: str | None, _ws: str) -> dict[str, Any]:
        params: dict[str, Any] = {"behavior": eff_behavior, "eventsEnabled": allow}
        if allow:
            params["downloadPath"] = str(resolved)
        if ctx_id:
            params["browserContextId"] = ctx_id
        fallback = None
        try:
            cdp.call("Browser.setDownloadBehavior", params)
        except RuntimeError as primary_exc:
            p_params: dict[str, Any] = {"behavior": eff_behavior}
            if allow:
                p_params["downloadPath"] = str(resolved)
            try:
                cdp.call("Page.setDownloadBehavior", p_params)
                fallback = "Page.setDownloadBehavior"
            except RuntimeError:
                raise primary_exc
        _cp.DOWNLOAD_TRACKER.set_download_dir(str(resolved) if allow else None, behavior=eff_behavior)
        extra = {k: v for k, v in (("fallback", fallback), ("browser_context_id", ctx_id)) if v}
        return _cp._ok(download_dir=str(resolved), behavior=eff_behavior, events_enabled=allow,
                       elapsed_ms=_cp._elapsed_ms(t0), **extra)

    return _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def list_downloads() -> dict[str, Any]:
    """Return all tracked downloads after draining pending CDP download events."""
    from . import cdp_pool as _cp

    _cp.CDP_POOL.pump_events()
    items = _cp.DOWNLOAD_TRACKER.list_downloads()
    return _cp._ok(download_dir=_cp.DOWNLOAD_TRACKER.get_download_dir(), count=len(items), items=items)


def download_status(guid: str | None = None) -> dict[str, Any]:
    """Return status for a single download guid or a summary across all tracked downloads."""
    from . import cdp_pool as _cp

    _cp.CDP_POOL.pump_events()
    if guid is not None and str(guid).strip():
        key = str(guid).strip()
        rec = _cp.DOWNLOAD_TRACKER.get(key)
        if rec is None:
            return _cp._err("DOWNLOAD_NOT_FOUND", f"No tracked download with guid '{key}'.", guid=key)
        return _cp._ok(**rec)
    return _cp._ok(**_cp.DOWNLOAD_TRACKER.summary())


def download_progress(guid: str | None = None) -> dict[str, Any]:
    """Return a lightweight progress percentage snapshot for one or all downloads."""
    from . import cdp_pool as _cp

    _cp.CDP_POOL.pump_events()
    return _cp.DOWNLOAD_TRACKER.progress(guid=guid)


def create_browser_context(
    *,
    dispose_on_detach: bool = False,
    proxy_server: str | None = None,
    url: str | None = None,
    cdp_port: int | None = None,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """Create an isolated CDP browser context via Target.createBrowserContext."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()
    proxy = str(proxy_server).strip() if proxy_server else None
    target_url = _cp._normalize_url(url) if url and str(url).strip() else None

    def _op(cdp: Any, _tid: str | None, _ws: str) -> dict[str, Any]:
        params: dict[str, Any] = {"disposeOnDetach": bool(dispose_on_detach)}
        if proxy:
            params["proxyServer"] = proxy
        ctx_id = str(cdp.call("Target.createBrowserContext", params).get("browserContextId") or "").strip()
        if not ctx_id:
            return _cp._err("CONTEXT_CREATE_FAILED", "CDP did not return a browserContextId.")
        _cp.CONTEXT_TRACKER.add(ctx_id, dispose_on_detach=bool(dispose_on_detach), proxy_server=proxy)
        extra: dict[str, Any] = {}
        if target_url:
            try:
                t_res = cdp.call("Target.createTarget", {"url": target_url, "browserContextId": ctx_id})
            except RuntimeError as exc:
                return _cp._err("NEW_TAB_FAILED", str(exc), context_id=ctx_id, browser_context_id=ctx_id)
            new_tid = str(t_res.get("targetId") or "").strip() or None
            if new_tid:
                _cp.CONTEXT_TRACKER.attach_target(ctx_id, new_tid)
            extra = {"target_id": new_tid, "url": target_url}
        return _cp._ok(context_id=ctx_id, browser_context_id=ctx_id, dispose_on_detach=bool(dispose_on_detach),
                       proxy_server=proxy, elapsed_ms=_cp._elapsed_ms(t0), **extra)

    return _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def list_browser_contexts(*, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """List active CDP browser contexts and reconcile locally tracked context metadata."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()

    def _op(cdp: Any, _tid: str | None, _ws: str) -> dict[str, Any]:
        raw_ids = [str(c) for c in (cdp.call("Target.getBrowserContexts").get("browserContextIds") or []) if str(c).strip()]
        tracked_ids = _cp.CONTEXT_TRACKER.reconcile(raw_ids)
        contexts = [
            ({**meta, "tracked": True} if (meta := _cp.CONTEXT_TRACKER.get(cid)) is not None else {
                "context_id": cid, "tracked": False, "dispose_on_detach": None,
                "proxy_server": None, "created_at": None, "target_ids": [],
            })
            for cid in raw_ids
        ]
        return _cp._ok(count=len(contexts), tracked_count=len(tracked_ids),
                       context_ids=raw_ids, contexts=contexts, elapsed_ms=_cp._elapsed_ms(t0))

    return _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def close_browser_context(
    context_id: str, *, cdp_port: int | None = None, cdp_url: str | None = None
) -> dict[str, Any]:
    """Dispose an isolated CDP browser context and evict any tracked targets inside it."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()
    cid = str(context_id or "").strip()
    if not cid:
        return _cp._err("MISSING_CONTEXT_ID", "Provide a browser context_id to close.")
    tracked = _cp.CONTEXT_TRACKER.target_ids(cid)
    with _cp.CDP_POOL._lock:
        exclude_ws = next((_cp.CDP_POOL._target_to_ws[t] for t in tracked if t in _cp.CDP_POOL._target_to_ws), None)
    preferred_ws = _cp.CDP_POOL.any_open_ws(exclude_ws=exclude_ws) if exclude_ws else None

    def _op(cdp: Any, _t: str | None, _w: str) -> dict[str, Any]:
        cdp.call("Target.disposeBrowserContext", {"browserContextId": cid})
        return {"ok": True}

    res = _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, preferred_ws_url=preferred_ws, timeout=4.0)
    if not res.get("ok"):
        return res
    from .dom import DOM_REF_CACHE

    removed = _cp.CONTEXT_TRACKER.remove(cid)
    closed_tids = list(removed.get("target_ids") or []) if removed else list(tracked)
    for tid in closed_tids:
        with _cp.CDP_POOL._lock:
            ws_url = _cp.CDP_POOL._target_to_ws.get(tid)
        _cp.CDP_POOL.evict(ws_url=ws_url, target_id=tid)
        DOM_REF_CACHE.invalidate_target(tid)
        _cp._drop_nav_generation(tid, ws_url)
        _cp.clear_active_if_target(tid)
    return _cp._ok(context_id=cid, was_tracked=removed is not None,
                   closed_target_ids=closed_tids, elapsed_ms=_cp._elapsed_ms(t0))


def _eval_clipboard(
    op_label: str, js: str, t0: float, *, extra: dict[str, Any], on_ok: Any, cdp: Any
) -> dict[str, Any]:
    from . import cdp_pool as _cp

    try:
        res = cdp.eval_js(js, await_promise=True, timeout=4.0)
    except RuntimeError as exc:
        msg = str(exc)
        return _cp._err(_classify_clipboard_error("", msg), msg, elapsed_ms=_cp._elapsed_ms(t0), **extra)
    if isinstance(res, dict) and res.get("ok") is False:
        msg = str(res.get("error") or f"Clipboard {op_label} denied.")
        code = str(res.get("code") or _classify_clipboard_error(str(res.get("error_name") or ""), msg))
        return _cp._err(code, msg, elapsed_ms=_cp._elapsed_ms(t0), **extra)
    ok_res = on_ok(res)
    if ok_res is not None:
        return _cp._ok(elapsed_ms=_cp._elapsed_ms(t0), **extra, **ok_res)
    return _cp._err("CLIPBOARD_ERROR", f"Unexpected response from navigator.clipboard.{op_label}Text().",
                    elapsed_ms=_cp._elapsed_ms(t0), **extra)


def cdp_clipboard_get(*, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Read browser clipboard text via CDP Runtime.evaluate navigator.clipboard.readText()."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()
    js = """(async () => {
        if (!navigator.clipboard || typeof navigator.clipboard.readText !== 'function')
            return {ok: false, code: 'CLIPBOARD_UNAVAILABLE', error: 'Clipboard API unavailable on this origin.'};
        try { return {ok: true, text: String(await navigator.clipboard.readText() ?? '')}; }
        catch (err) { return {ok: false, error_name: String((err && err.name) || ''), error: String((err && err.message) || err)}; }
    })()"""

    def _op(cdp: Any, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := _cp.check_page_gate(cdp)):
            return gate
        def _ok_val(res: Any) -> dict[str, Any] | None:
            if isinstance(res, str):
                return {"text": res, "length": len(res)}
            if isinstance(res, dict) and res.get("ok"):
                val = str(res.get("text") or "")
                return {"text": val, "length": len(val)}
            return None
        return _eval_clipboard("read", js, t0, extra={}, on_ok=_ok_val, cdp=cdp)

    return _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def cdp_clipboard_set(text: str, *, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Write browser clipboard text via CDP after best-effort Browser.grantPermissions."""
    from . import cdp_pool as _cp

    t0 = time.perf_counter()
    payload = str(text if text is not None else "")

    def _op(cdp: Any, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := _cp.check_page_gate(cdp)):
            return gate
        origin, granted = "", False
        try:
            raw_o = cdp.eval_js("location.origin", await_promise=False, timeout=2.0)
            origin = raw_o.strip() if isinstance(raw_o, str) else ""
        except Exception:
            origin = ""
        if origin.startswith(("http://", "https://")):
            try:
                cdp.call("Browser.grantPermissions", {
                    "permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"], "origin": origin,
                })
                granted = True
            except Exception:
                granted = False
        js = f"""(async () => {{
            if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function')
                return {{ok: false, code: 'CLIPBOARD_UNAVAILABLE', error: 'Clipboard API unavailable on this origin.'}};
            try {{ await navigator.clipboard.writeText({json.dumps(payload)}); return {{ok: true}}; }}
            catch (err) {{ return {{ok: false, error_name: String((err && err.name) || ''), error: String((err && err.message) || err)}}; }}
        }})()"""
        return _eval_clipboard(
            "write", js, t0, extra={"permission_granted": granted, "origin": origin or None},
            on_ok=lambda r: {"length": len(payload)} if isinstance(r, dict) and r.get("ok") else None,
            cdp=cdp,
        )

    return _cp._run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)
