"""Browser launch, navigation, tabs, DOM interactions, and CDP screenshots."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.parse

try:
    import winreg  # type: ignore[import-not-found]
except ImportError:
    winreg = None  # type: ignore[assignment]

from scripts.win32_core import get_state_dir
from .cdp_pool import (
    CDPClient, CDP_POOL, CONTEXT_TRACKER, _bump_nav_generation, _drop_nav_generation,
    _elapsed_ms, _err, _http_cdp_action, _normalize_url, _ok, _run_cdp,
    check_page_gate, clear_active_if_target, find_cdp_endpoint, invalidate_cdp_cache, set_active,
)
from .dom import DOM_REF_CACHE, _js_query_helper, _locate_el, _ref_target_kw, _resolve_ref_args

_BROWSERS_LOCK = threading.RLock()
_BROWSERS_CACHE: dict[str, str] | None = None
_CDP_KEY_SPECS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"), "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""), "escape": ("Escape", "Escape", 27, ""), "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""), "del": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "), " ": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""), "up": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""), "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "insert": ("Insert", "Insert", 45, ""),
    **{f"f{n}": (f"F{n}", f"F{n}", 111 + n, "") for n in range(1, 13)},
}
_MODIFIER_BITS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "win": 4, "shift": 8}


def discover_browsers(refresh: bool = False) -> dict[str, str]:
    """Locate Chrome, Edge, and Brave executables via Registry (Windows) & standard dirs (cached)."""
    global _BROWSERS_CACHE
    with _BROWSERS_LOCK:
        if _BROWSERS_CACHE is not None and not refresh:
            return dict(_BROWSERS_CACHE)
    found: dict[str, str] = {}
    if winreg is not None:
        for name, exe in (("chrome", "chrome.exe"), ("edge", "msedge.exe"), ("brave", "brave.exe")):
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(root, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, None)
                        if val and Path(val).exists():
                            found[name] = val
                            break
                except OSError:
                    continue
    pf, pf86, lad = os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), os.environ.get("LOCALAPPDATA", "")
    for name, paths in {
        "chrome": (Path(pf) / "Google/Chrome/Application/chrome.exe", Path(pf86) / "Google/Chrome/Application/chrome.exe", Path(lad) / "Google/Chrome/Application/chrome.exe"),
        "edge": (Path(pf86) / "Microsoft/Edge/Application/msedge.exe", Path(pf) / "Microsoft/Edge/Application/msedge.exe"),
        "brave": (Path(pf) / "BraveSoftware/Brave-Browser/Application/brave.exe", Path(lad) / "BraveSoftware/Brave-Browser/Application/brave.exe"),
    }.items():
        if name not in found:
            if (hit := next((p for p in paths if p.exists()), None)):
                found[name] = str(hit)
    with _BROWSERS_LOCK:
        _BROWSERS_CACHE = dict(found)
    return found


def _wait_ready_state(cdp: CDPClient, wait_mode: str, timeout_s: float) -> None:
    if wait_mode == "none":
        return
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            state = cdp.eval_js("document.readyState", await_promise=False, timeout=1.5)
            if state == "complete" or (wait_mode == "domcontentloaded" and state == "interactive"):
                return
        except Exception:
            pass
        time.sleep(0.05)


def _page_meta_result(cdp: CDPClient, t0: float, nav_gen: int, fallback_url: str = "", **extra: Any) -> dict[str, Any]:
    if (gate := check_page_gate(cdp)):
        return gate
    meta = cdp.eval_js("({url: location.href, title: document.title || ''})", await_promise=False) or {}
    return _ok(background=True, url=meta.get("url", fallback_url), title=meta.get("title", ""),
               nav_generation=nav_gen, elapsed_ms=_elapsed_ms(t0), **extra)


def _press_enter(cdp: CDPClient) -> None:
    for ev in ("keyDown", "keyUp"):
        cdp.call("Input.dispatchKeyEvent", {"type": ev, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})


def open_browser(url: str = "about:blank", browser: str = "auto", port: int = 9222, headless: bool = False) -> dict[str, Any]:
    """Launch user's native Chrome/Edge/Brave with persistent automation profile & CDP."""
    t0 = time.perf_counter()
    installed = discover_browsers()
    if not installed:
        return {"ok": False, "code": "NO_BROWSER_FOUND", "error": "No Chrome, Edge, or Brave binary found."}
    chosen = browser if browser in installed else next((b for b in ("chrome", "edge", "brave") if b in installed), "")
    exe = installed[chosen]
    invalidate_cdp_cache()
    if (existing := find_cdp_endpoint(cdp_port=port if port != 9222 else None, bypass_cache=True)):
        ws_url, tid = existing["page"]["webSocketDebuggerUrl"], existing["page"].get("id")
        try:
            client, _ = CDP_POOL.acquire(ws_url, target_id=tid, timeout=4.0)
            if url and url != "about:blank":
                client.call("Page.navigate", {"url": url})
            return _ok(reused=True, browser=chosen, port=existing["port"], target_id=tid, url=url, elapsed_ms=_elapsed_ms(t0))
        except Exception:
            CDP_POOL.evict(ws_url=ws_url)
    profile_dir = get_state_dir() / "BrowserProfile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [exe, f"--user-data-dir={profile_dir}", f"--remote-debugging-port={port}", "--no-first-run", "--no-default-browser-check", *(["--headless=new"] if headless else []), url]
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000200
    subprocess.Popen(cmd, **kw)
    deadline = time.perf_counter() + 4.0
    while time.perf_counter() < deadline:
        if (ep := find_cdp_endpoint(cdp_port=port, bypass_cache=True)):
            return _ok(reused=False, browser=chosen, executable=exe, port=ep["port"], target_id=ep["page"].get("id"),
                       profile_dir=str(profile_dir), url=ep["page"].get("url", url), elapsed_ms=_elapsed_ms(t0))
        time.sleep(0.08)
    return {"ok": False, "code": "CDP_START_TIMEOUT", "error": "Browser launched but CDP port did not respond."}


def navigate(url: str, wait_until: str = "load", timeout_ms: int = 10000, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Navigate active tab to URL and wait until load/domcontentloaded/none."""
    t0, target_url = time.perf_counter(), _normalize_url(url)
    if not target_url:
        return _err("MISSING_URL", "Provide --url to navigate.")
    wait_mode, timeout_s = str(wait_until or "load").lower(), max(0.5, int(timeout_ms) / 1000.0)

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        nav = cdp.call("Page.navigate", {"url": target_url}, timeout=max(4.0, timeout_s))
        if nav.get("errorText"):
            return _err("NAVIGATION_FAILED", str(nav["errorText"]), url=target_url)
        DOM_REF_CACHE.invalidate_target(target_id)
        nav_gen = _bump_nav_generation(target_id, ws_url)
        _wait_ready_state(cdp, wait_mode, timeout_s)
        return _page_meta_result(cdp, t0, nav_gen, fallback_url=target_url, wait_until=wait_mode)

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s))


def _history_step(delta: int, fallback_js: str, cdp_port: int | None, cdp_url: str | None) -> dict[str, Any]:
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        hist = cdp.call("Page.getNavigationHistory")
        idx, entries = int(hist.get("currentIndex", 0)) + delta, hist.get("entries") or []
        if 0 <= idx < len(entries):
            cdp.call("Page.navigateToHistoryEntry", {"entryId": entries[idx]["id"]})
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)
            time.sleep(0.08)
        else:
            cdp.eval_js(fallback_js, await_promise=False)
            DOM_REF_CACHE.invalidate_target(target_id)
            nav_gen = _bump_nav_generation(target_id, ws_url)
        return _page_meta_result(cdp, t0, nav_gen)

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url)


def back(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    return _history_step(-1, "history.back()", cdp_port, cdp_url)


def forward(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    return _history_step(1, "history.forward()", cdp_port, cdp_url)


def reload(ignore_cache: bool = False, wait_until: str = "load", timeout_ms: int = 10000, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Reload current active tab."""
    t0, wait_mode, timeout_s = time.perf_counter(), str(wait_until or "load").lower(), max(0.5, int(timeout_ms) / 1000.0)

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        cdp.call("Page.reload", {"ignoreCache": bool(ignore_cache)})
        DOM_REF_CACHE.invalidate_target(target_id)
        nav_gen = _bump_nav_generation(target_id, ws_url)
        if wait_mode != "none":
            time.sleep(0.05)
            _wait_ready_state(cdp, wait_mode, timeout_s)
        return _page_meta_result(cdp, t0, nav_gen)

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s))


def list_tabs(cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """List open visible page tabs (excluding devtools:// and extension background pages)."""
    t0, ep = time.perf_counter(), find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")
    active_id = ep["page"].get("id")
    tabs = [{"index": i, "id": str(p.get("id", "")), "title": str(p.get("title", "")), "url": str(p.get("url", "")), "active": p.get("id") == active_id}
            for i, p in enumerate(ep.get("pages") or [])]
    return _ok(port=ep.get("port"), active_target_id=active_id, count=len(tabs), tabs=tabs, elapsed_ms=_elapsed_ms(t0))


def _match_tab(pages: list[dict[str, Any]], query: str | int) -> tuple[int, dict[str, Any]] | None:
    if isinstance(query, int):
        return (query, pages[query]) if 0 <= query < len(pages) else None
    q = str(query).strip()
    if not q:
        return None
    for i, p in enumerate(pages):
        if str(p.get("id", "")) == q:
            return i, p
    if q.isdigit() and 0 <= (idx := int(q)) < len(pages):
        return idx, pages[idx]
    q_low = q.lower()
    return next(((i, p) for i, p in enumerate(pages) if q_low in f"{p.get('title', '')} {p.get('url', '')}".lower()), None)


def new_tab(url: str = "about:blank", cdp_port: int | None = None, cdp_url: str | None = None, browser_context_id: str | None = None) -> dict[str, Any]:
    """Open a new browser tab (optionally in an isolated browser context) and mark it active."""
    t0, target_url = time.perf_counter(), _normalize_url(url, default="about:blank")
    ctx_id = str(browser_context_id).strip() if browser_context_id else None
    ep = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")
    new_id = new_ws = create_err = None
    params = {"url": target_url, **({"browserContextId": ctx_id} if ctx_id else {})}
    try:
        res = _run_cdp(lambda c, _t, _w: {"ok": True, "res": c.call("Target.createTarget", params)},
                       cdp_port=cdp_port, cdp_url=cdp_url, preferred_ws_url=ep["page"]["webSocketDebuggerUrl"], preferred_target_id=ep["page"].get("id"))
        new_id = str((res.get("res") or {}).get("targetId") or "") or None if res.get("ok") else None
        create_err = None if res.get("ok") else str(res.get("error") or "")
    except Exception as exc:
        create_err = str(exc)
    if not new_id and ctx_id:
        return _err("NEW_TAB_FAILED", create_err or f"Failed to create target in browser context '{ctx_id}'.", browser_context_id=ctx_id)
    if not new_id and ep.get("port"):
        try:
            created = _http_cdp_action(str(ep.get("host", "127.0.0.1")), int(ep["port"]), f"/json/new?{urllib.parse.quote(target_url, safe=':/?&=#')}", method="PUT", scheme=str(ep.get("scheme", "http")))
            if isinstance(created, dict):
                new_id, new_ws = created.get("id"), created.get("webSocketDebuggerUrl")
        except Exception as exc:
            return _err("NEW_TAB_FAILED", str(exc))
    if new_id:
        if ctx_id:
            CONTEXT_TRACKER.attach_target(ctx_id, new_id)
        set_active(new_id, new_ws, update_meta=False)
        refreshed = find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
        if refreshed and refreshed["page"].get("id") == new_id:
            new_ws = refreshed["page"].get("webSocketDebuggerUrl")
    return _ok(target_id=new_id, ws_url=new_ws, url=target_url, elapsed_ms=_elapsed_ms(t0), **({"browser_context_id": ctx_id} if ctx_id else {}))


def switch_tab(target_id_or_index_or_query: str | int, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Activate and track a browser tab by target ID, 0-based index, or title/URL substring."""
    t0, ep = time.perf_counter(), find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")
    pages = ep.get("pages") or []
    if not (matched := _match_tab(pages, target_id_or_index_or_query)):
        return _err("TAB_NOT_FOUND", f"No tab matching '{target_id_or_index_or_query}'.", available_count=len(pages))
    idx, page = matched
    tid, ws_url = str(page.get("id", "")), str(page.get("webSocketDebuggerUrl", ""))
    activated = False
    try:
        activated = bool(_run_cdp(lambda c, _t, _w: {"ok": True, "res": c.call("Target.activateTarget", {"targetId": tid})},
                                  cdp_port=cdp_port, cdp_url=cdp_url, preferred_ws_url=ws_url, preferred_target_id=tid).get("ok"))
    except Exception:
        pass
    if not activated and ep.get("port") and tid:
        try:
            _http_cdp_action(str(ep.get("host", "127.0.0.1")), int(ep["port"]), f"/json/activate/{tid}", scheme=str(ep.get("scheme", "http")))
        except Exception:
            pass
    set_active(tid, ws_url, {"port": ep.get("port"), "host": ep.get("host", "127.0.0.1"), "scheme": ep.get("scheme", "http"),
                             "target_id": tid, "ws_url": ws_url, "custom_port": cdp_port, "custom_url": cdp_url})
    return _ok(index=idx, target_id=tid, title=str(page.get("title", "")), url=str(page.get("url", "")), elapsed_ms=_elapsed_ms(t0))


def close_tab(target_id_or_index: str | int | None = None, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Close a tab by ID/index/query (or active tab if omitted) and evict its pooled socket."""
    t0, ep = time.perf_counter(), find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url, bypass_cache=True)
    if not ep:
        return _err("NO_CDP_ENDPOINT", "No active CDP browser endpoint.")
    if target_id_or_index is None or target_id_or_index == "":
        page = ep["page"]
    elif not (matched := _match_tab(ep.get("pages") or [], target_id_or_index)):
        return _err("TAB_NOT_FOUND", f"No tab matching '{target_id_or_index}'.")
    else:
        _, page = matched
    tid, ws_url = str(page.get("id", "")), str(page.get("webSocketDebuggerUrl", ""))
    control_ws = CDP_POOL.any_open_ws(exclude_ws=ws_url) or ws_url
    closed = False
    try:
        closed = bool(_run_cdp(lambda c, _t, _w: {"ok": True, "res": c.call("Target.closeTarget", {"targetId": tid})},
                               cdp_port=cdp_port, cdp_url=cdp_url, preferred_ws_url=control_ws,
                               preferred_target_id=tid if control_ws == ws_url else None).get("ok"))
    except Exception:
        pass
    if not closed and ep.get("port") and tid:
        try:
            _http_cdp_action(str(ep.get("host", "127.0.0.1")), int(ep["port"]), f"/json/close/{tid}", scheme=str(ep.get("scheme", "http")))
        except Exception as exc:
            return _err("CLOSE_TAB_FAILED", str(exc))
    CDP_POOL.evict(ws_url=ws_url, target_id=tid)
    DOM_REF_CACHE.invalidate_target(tid)
    CONTEXT_TRACKER.remove_target(tid)
    _drop_nav_generation(tid, ws_url)
    clear_active_if_target(tid)
    return _ok(closed_target_id=tid, title=str(page.get("title", "")), url=str(page.get("url", "")), elapsed_ms=_elapsed_ms(t0))


def click_browser(selector: str | None = None, text: str | None = None, ref: str | None = None,
                  button: str = "left", clicks: int = 1, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Click a browser DOM element via pooled CDP WebSocket using --ref, --selector, or --text."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_sel and not text and not norm_ref:
        return _err("MISSING_TARGET", "Provide --ref, --selector, or --text for Tier 1 click.")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        if norm_ref or eff_sel:
            pos = _locate_el(cdp, norm_ref, eff_sel, "Browser element not found or invisible.")
            if isinstance(pos, dict):
                return pos
            cx, cy = pos
        else:
            target = cdp.eval_js(f"""(() => {{
                {_js_query_helper()}
                const q = {json.dumps(str(text).lower())};
                for (const el of document.querySelectorAll('a,button,input,select,textarea,[role="button"],[role="link"],[tabindex]')) {{
                    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();
                    if (!txt || !txt.includes(q)) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const pos = __viewportCenter(el);
                    return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
                }}
                return {{found: false}};
            }})()""")
            if not target or not target.get("found") or not target.get("visible"):
                return _err("ELEMENT_NOT_FOUND", "Browser element not found or invisible.")
            cx, cy = float(target["x"]), float(target["y"])
        btn, count = (button if button in ("left", "right", "middle") else "left"), max(1, int(clicks))
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        for n in range(1, count + 1):
            for ev in ("mousePressed", "mouseReleased"):
                cdp.call("Input.dispatchMouseEvent", {"type": ev, "x": cx, "y": cy, "button": btn, "clickCount": n})
        return _ok(background=True, button=btn, clicks=count, viewport_xy=[round(cx, 1), round(cy, 1)],
                   elapsed_ms=_elapsed_ms(t0), **({"ref": norm_ref} if norm_ref else {}))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def fill(selector: str | None = None, ref: str | None = None, text: str = "", clear: bool = True,
         enter: bool = False, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Set input/textarea/contenteditable value and dispatch input/change events (React/Vue/Angular safe)."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_sel and not norm_ref:
        return _err("MISSING_TARGET", "Provide --selector or --ref for fill.")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        res = cdp.eval_js(f"""(() => {{
            {_js_query_helper()}
            const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_sel)});
            if (!el) return {{found: false}};
            el.scrollIntoView({{block: 'center', inline: 'center'}}); el.focus();
            const val = {json.dumps(str(text))}, doClear = {json.dumps(bool(clear))}, tag = el.tagName.toLowerCase();
            const fire = () => {{ el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}})); el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}})); }};
            if (tag === 'input' || tag === 'textarea') {{
                const desc = Object.getOwnPropertyDescriptor((tag === 'textarea' ? window.HTMLTextAreaElement : window.HTMLInputElement).prototype, 'value');
                const next = doClear ? val : ((el.value || '') + val);
                if (desc && desc.set) desc.set.call(el, next); else el.value = next;
                fire(); return {{found: true, mode: tag, length: next.length}};
            }}
            if (el.isContentEditable) {{ el.textContent = (doClear ? '' : (el.textContent || '')) + val; fire(); return {{found: true, mode: 'contenteditable', length: el.textContent.length}}; }}
            if (tag === 'select') {{ el.value = val; fire(); return {{found: true, mode: 'select', length: val.length}}; }}
            return {{found: true, mode: 'unsupported', tag}};
        }})()""")
        if not res or not res.get("found"):
            return _err("ELEMENT_NOT_FOUND", f"Element '{norm_ref or eff_sel}' not found.")
        if res.get("mode") == "unsupported":
            return _err("ELEMENT_NOT_EDITABLE", f"Element <{res.get('tag')}> is not editable.")
        if enter:
            _press_enter(cdp)
        return _ok(background=True, cleared=bool(clear), length=len(str(text)), elapsed_ms=_elapsed_ms(t0),
                   **{k: v for k, v in (("ref", norm_ref), ("selector", eff_sel)) if v})

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def type_browser(selector: str | None = None, text: str = "", enter: bool = False, ref: str | None = None,
                 cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Focus element by selector/ref and insert text via CDP Input.insertText."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        if norm_ref or eff_sel:
            ok = cdp.eval_js(f"""(() => {{ {_js_query_helper()} const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_sel)}); if (!el) return false; el.scrollIntoView({{block: 'center', inline: 'center'}}); el.focus(); return true; }})()""")
            if not ok:
                return _err("ELEMENT_NOT_FOUND", f"Selector '{norm_ref or eff_sel}' not found.")
        cdp.call("Input.insertText", {"text": text})
        if enter:
            _press_enter(cdp)
        return _ok(background=True, length=len(text), elapsed_ms=_elapsed_ms(t0), **({"ref": norm_ref} if norm_ref else {}))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def hover(selector: str | None = None, ref: str | None = None, x: float | None = None, y: float | None = None,
          cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Hover over a DOM element (by --ref or --selector) or viewport coordinates via CDP mouseMoved."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_sel and not norm_ref and (x is None or y is None):
        return _err("MISSING_TARGET", "Provide --ref, --selector, or --x/--y for hover.")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        if norm_ref or eff_sel:
            pos = _locate_el(cdp, norm_ref, eff_sel, "Element to hover not found or invisible.")
            if isinstance(pos, dict):
                return pos
            cx, cy = pos
        else:
            cx, cy = float(x), float(y)
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        return _ok(background=True, viewport_xy=[round(cx, 1), round(cy, 1)], elapsed_ms=_elapsed_ms(t0), **({"ref": norm_ref} if norm_ref else {}))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def select_option(selector: str | None = None, ref: str | None = None, value: str | None = None, label: str | None = None,
                  cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Select an option in an HTML <select> element by value or visible label."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if not eff_sel and not norm_ref:
        return _err("MISSING_TARGET", "Provide --selector or --ref for select.")
    if value is None and label is None:
        return _err("MISSING_OPTION", "Provide --value or --label for select.")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        res = cdp.eval_js(f"""(() => {{
            {_js_query_helper()}
            const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_sel)});
            if (!el) return {{found: false}};
            if (el.tagName.toLowerCase() !== 'select') return {{found: true, isSelect: false, tag: el.tagName.toLowerCase()}};
            const wantVal = {json.dumps(value)}, wantLbl = {json.dumps(label)};
            const matched = Array.from(el.options).find(opt =>
                (wantVal !== null && opt.value === wantVal) ||
                (wantLbl !== null && ((opt.textContent || opt.label || '').trim().toLowerCase() === wantLbl.toLowerCase())));
            if (!matched) return {{found: true, isSelect: true, optionFound: false}};
            el.focus(); matched.selected = true; el.value = matched.value;
            el.dispatchEvent(new Event('input', {{bubbles: true, composed: true}}));
            el.dispatchEvent(new Event('change', {{bubbles: true, composed: true}}));
            return {{found: true, isSelect: true, optionFound: true, value: matched.value, label: (matched.textContent || matched.label || '').trim()}};
        }})()""")
        if not res or not res.get("found"):
            return _err("ELEMENT_NOT_FOUND", "Select element not found.")
        if not res.get("isSelect"):
            return _err("INVALID_ELEMENT", f"Target <{res.get('tag')}> is not a <select>.")
        if not res.get("optionFound"):
            return _err("OPTION_NOT_FOUND", "Requested option value/label not found.")
        return _ok(background=True, selected_value=res.get("value", ""), selected_label=res.get("label", ""),
                   elapsed_ms=_elapsed_ms(t0), **({"ref": norm_ref} if norm_ref else {}))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def press_key(key: str, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Dispatch a keyboard key or combo (e.g. Control+a, Enter, Escape) via CDP Input.dispatchKeyEvent."""
    t0, raw = time.perf_counter(), str(key or "").strip()
    if not raw:
        return _err("MISSING_KEY", "Provide --key to press.")
    parts, modifiers = [p.strip() for p in raw.split("+") if p.strip()], 0
    for mod in parts[:-1]:
        modifiers |= _MODIFIER_BITS.get(mod.lower(), 0)
    main = parts[-1] if parts else raw
    if (spec := _CDP_KEY_SPECS.get(main.lower())):
        key_name, code_name, vk, text_ch = spec
    elif len(main) == 1:
        key_name, vk, text_ch = main, ord(main.upper()), (main if modifiers in (0, 8) else "")
        code_name = f"Key{main.upper()}" if main.isalpha() else (f"Digit{main}" if main.isdigit() else "")
    else:
        key_name, code_name, vk, text_ch = main, main, 0, ""

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        base: dict[str, Any] = {"key": key_name, "modifiers": modifiers, **({"code": code_name} if code_name else {}),
                                **({"windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk} if vk else {})}
        cdp.call("Input.dispatchKeyEvent", {**base, "type": "keyDown", **({"text": text_ch, "unmodifiedText": text_ch} if text_ch else {})})
        cdp.call("Input.dispatchKeyEvent", {**base, "type": "keyUp"})
        return _ok(background=True, key=raw, modifiers=modifiers, elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=3.0)


def scroll_browser(delta_y: int | None = None, delta_x: int | None = None, selector: str | None = None,
                   ref: str | None = None, dy: int | None = None, dx: int | None = None,
                   cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Scroll viewport or inner container via CDP Input.dispatchMouseEvent(mouseWheel)."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector, ref)
    if ref_err:
        return ref_err
    if delta_y is not None or delta_x is not None:
        wheel_dy, wheel_dx = float(delta_y or 0), float(delta_x or 0)
    elif dy is not None or dx is not None:
        wheel_dy, wheel_dx = float(-int(dy if dy is not None else -3) * 120), float(-int(dx or 0) * 120)
    else:
        wheel_dy, wheel_dx = 360.0, 0.0

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        if norm_ref or eff_sel:
            pos = _locate_el(cdp, norm_ref, eff_sel, f"Scroll target '{norm_ref or eff_sel}' not found or invisible.")
            if isinstance(pos, dict):
                return pos
            cx, cy = pos
        else:
            vp = cdp.eval_js("({w: window.innerWidth || 800, h: window.innerHeight || 600})", await_promise=False) or {}
            cx, cy = float(vp.get("w", 800)) / 2.0, float(vp.get("h", 600)) / 2.0
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": wheel_dx, "deltaY": wheel_dy})
        return _ok(background=True, viewport_xy=[round(cx, 1), round(cy, 1)], delta_x=wheel_dx, delta_y=wheel_dy,
                   elapsed_ms=_elapsed_ms(t0), **{k: v for k, v in (("ref", norm_ref), ("selector", eff_sel)) if v})

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def screenshot_browser(out_path: str | None = None, full_page: bool = False,
                       cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Capture a background-safe PNG screenshot via CDP Page.captureScreenshot."""
    t0 = time.perf_counter()

    def _op(cdp: CDPClient, target_id: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        params: dict[str, Any] = {"format": "png"}
        if full_page:
            params["captureBeyondViewport"] = True
            try:
                metrics = cdp.call("Page.getLayoutMetrics")
                content = metrics.get("cssContentSize") or metrics.get("contentSize")
                if isinstance(content, dict) and content.get("width") and content.get("height"):
                    params["clip"] = {"x": 0, "y": 0, "width": float(content["width"]), "height": float(content["height"]), "scale": 1}
            except Exception:
                pass
        b64 = cdp.call("Page.captureScreenshot", params, timeout=6.0).get("data")
        if not b64:
            return _err("SCREENSHOT_FAILED", "CDP returned empty screenshot.")
        raw = base64.b64decode(b64)
        dest = Path(out_path) if out_path else (get_state_dir() / "snapshots" / f"browser_{int(time.time() * 1000)}.png")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return _ok(background=True, image_path=str(dest), full_page=bool(full_page), target_id=target_id, bytes=len(raw), elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=6.0)
