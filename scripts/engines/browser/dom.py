"""DOM ref cache, Shadow DOM / iframe piercing helpers, snapshot, extract, eval, and wait."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from .cdp_pool import (
    CDPClient,
    DOM_REF_TTL_S,
    _bump_nav_generation,
    _elapsed_ms,
    _err,
    _ok,
    _run_cdp,
    check_page_gate,
)


class DomRefCache:
    """Thread-safe TTL cache storing DOM snapshot refs (b1, b2, ...)."""

    def __init__(self, ttl_s: float = DOM_REF_TTL_S) -> None:
        self.ttl_s = float(ttl_s)
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._generation = 0

    def store(self, elements: list[dict[str, Any]], *, target_id: str | None = None,
              ws_url: str | None = None, url: str = "", title: str = "") -> int:
        now = time.monotonic()
        with self._lock:
            self._generation += 1
            self._entries.clear()
            for el in elements:
                ref = str(el.get("ref", "")).strip().lower()
                if ref:
                    self._entries[ref] = {**el, "target_id": target_id, "ws_url": ws_url,
                                          "page_url": url, "page_title": title, "_ts": now, "_gen": self._generation}
            return self._generation

    def get(self, ref: str) -> dict[str, Any] | None:
        key = str(ref or "").strip().lower()
        if not key:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if (time.monotonic() - float(entry.get("_ts", 0.0))) > self.ttl_s:
                self._entries.pop(key, None)
                return None
            return {k: v for k, v in entry.items() if not k.startswith("_")}

    def invalidate_target(self, target_id: str | None = None) -> None:
        with self._lock:
            if target_id is None:
                self._entries.clear()
            else:
                for ref in [r for r, e in self._entries.items() if e.get("target_id") == target_id]:
                    self._entries.pop(ref, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


DOM_REF_CACHE = DomRefCache(ttl_s=DOM_REF_TTL_S)


def resolve_dom_ref(ref: str) -> dict[str, Any] | None:
    """Resolve a cached DOM snapshot ref (e.g. 'b1') to its metadata dict, or None if expired/missing."""
    return DOM_REF_CACHE.get(ref)


_QUERY_HELPER_JS = """
    const __findDeep = (root, sel) => {
        if (!root || !sel) return null;
        try { const d = root.querySelector(sel); if (d) return d; } catch (e) {}
        for (const node of (root.querySelectorAll ? root.querySelectorAll('*') : [])) {
            if (node.shadowRoot) { const h = __findDeep(node.shadowRoot, sel); if (h) return h; }
            if (node.tagName === 'IFRAME') {
                try { if (node.contentDocument) { const h = __findDeep(node.contentDocument, sel); if (h) return h; } } catch (e) {}
            }
        }
        return null;
    };
    const __resolveEl = (refKey, sel) => {
        if (refKey && window.__agyRefs && window.__agyRefs[refKey] && window.__agyRefs[refKey].isConnected)
            return window.__agyRefs[refKey];
        return sel ? __findDeep(document, sel) : null;
    };
    const __viewportCenter = (el) => {
        el.scrollIntoView({block: 'center', inline: 'center'});
        const r = el.getBoundingClientRect();
        let ox = 0, oy = 0, win = el.ownerDocument && el.ownerDocument.defaultView;
        while (win && win !== window && win.frameElement) {
            const fr = win.frameElement.getBoundingClientRect();
            ox += fr.left; oy += fr.top; win = win.parent;
        }
        return {
            visible: r.width > 0 && r.height > 0, x: ox + r.left + r.width / 2, y: oy + r.top + r.height / 2,
            bbox: [Math.round(ox + r.left), Math.round(oy + r.top), Math.round(r.width), Math.round(r.height)]
        };
    };
"""


def _js_query_helper() -> str:
    """Reusable JS helper resolving elements by window.__agyRefs[ref] or selector (Shadow DOM & iframes)."""
    return _QUERY_HELPER_JS


def _resolve_ref_args(selector: str | None, ref: str | None) -> tuple[str | None, str | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve optional DOM ref into (effective_selector, normalized_ref, ref_entry, error_dict)."""
    if not ref:
        return selector, None, None, None
    norm = str(ref).strip().lower()
    entry = DOM_REF_CACHE.get(norm)
    if entry is None:
        return selector, norm, None, _err("REF_NOT_FOUND", f"Browser DOM ref '{norm}' not found or expired. Run snapshot --mode dom first.", ref=norm)
    return selector or entry.get("selector"), norm, entry, None


def _ref_target_kw(ref_entry: dict[str, Any] | None) -> dict[str, str | None]:
    return {"preferred_ws_url": ref_entry.get("ws_url") if ref_entry else None,
            "preferred_target_id": ref_entry.get("target_id") if ref_entry else None}


def _locate_el(cdp: CDPClient, norm_ref: str | None, eff_selector: str | None, err_msg: str) -> tuple[float, float] | dict[str, Any]:
    target = cdp.eval_js(f"""(() => {{
        {_js_query_helper()}
        const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_selector)});
        if (!el) return {{found: false}};
        const pos = __viewportCenter(el);
        return {{found: true, visible: pos.visible, x: pos.x, y: pos.y}};
    }})()""")
    if not target or not target.get("found") or not target.get("visible"):
        return _err("ELEMENT_NOT_FOUND", err_msg)
    return float(target["x"]), float(target["y"])


def snapshot_dom(max_elements: int = 150, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Single-shot JS DOM extraction returning compact interactive refs (b1..bN) stored in DOM_REF_CACHE."""
    t0 = time.perf_counter()
    limit = max(1, min(500, int(max_elements)))

    def _op(cdp: CDPClient, target_id: str | None, ws_url: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        js = f"""(() => {{
            const MAX_EL = {limit};
            const INTERACTIVE_SEL = [
                'a[href]','button','input:not([type="hidden"])','textarea','select','summary',
                '[contenteditable="true"]','[contenteditable=""]','[role="button"]','[role="link"]',
                '[role="textbox"]','[role="searchbox"]','[role="combobox"]','[role="checkbox"]',
                '[role="radio"]','[role="switch"]','[role="tab"]','[role="menuitem"]','[role="option"]',
                '[tabindex]:not([tabindex="-1"])'
            ].join(',');
            const cssEsc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^a-zA-Z0-9_-])/g, '\\\\$1');
            const uniqueSel = (doc, sel) => {{ try {{ return doc.querySelectorAll(sel).length === 1; }} catch (e) {{ return false; }} }};
            const buildSelector = (el) => {{
                const doc = el.ownerDocument || document, tag = el.tagName.toLowerCase();
                if (el.id && uniqueSel(doc, '#' + cssEsc(el.id))) return '#' + cssEsc(el.id);
                const tid = el.getAttribute('data-testid');
                if (tid) {{ const s = `[data-testid="${{tid.replace(/"/g, '\\\\"')}}"]`; if (uniqueSel(doc, s)) return s; }}
                const nm = el.getAttribute('name');
                if (nm && ['input','textarea','select','button'].includes(tag)) {{
                    const s = `${{tag}}[name="${{nm.replace(/"/g, '\\\\"')}}"]`;
                    if (uniqueSel(doc, s)) return s;
                }}
                const parts = []; let cur = el;
                for (let d = 0; cur && cur.nodeType === 1 && d < 5; d++, cur = cur.parentElement) {{
                    const ctag = cur.tagName.toLowerCase();
                    if (cur.id) {{ parts.unshift('#' + cssEsc(cur.id)); break; }}
                    let nth = 1, sib = cur.previousElementSibling;
                    while (sib) {{ if (sib.tagName === cur.tagName) nth++; sib = sib.previousElementSibling; }}
                    parts.unshift(nth > 1 ? `${{ctag}}:nth-of-type(${{nth}})` : ctag);
                }}
                return parts.join(' > ') || tag;
            }};
            const getLabel = (el) => {{
                const aria = (el.getAttribute('aria-label') || '').trim();
                if (aria) return aria;
                const doc = el.ownerDocument || document, lby = (el.getAttribute('aria-labelledby') || '').trim();
                if (lby) {{
                    const lbl = lby.split(/\\s+/).map(id => {{ const n = doc.getElementById(id); return n ? (n.innerText || n.textContent || '').trim() : ''; }}).filter(Boolean).join(' ');
                    if (lbl) return lbl;
                }}
                if (el.id) {{ try {{ const l = doc.querySelector(`label[for="${{cssEsc(el.id)}}"]`); const lt = l ? (l.innerText || l.textContent || '').trim() : ''; if (lt) return lt; }} catch (e) {{}} }}
                const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                return txt || (el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') || el.getAttribute('name') || (el.tagName === 'INPUT' && el.type !== 'password' ? (el.value || '') : '') || '').trim();
            }};
            const inferRole = (el) => {{
                const exp = (el.getAttribute('role') || '').trim().toLowerCase();
                if (exp) return exp;
                const tag = el.tagName.toLowerCase();
                if (tag === 'a') return 'link';
                if (tag === 'button' || tag === 'summary') return 'button';
                if (tag === 'select') return 'combobox';
                if (tag === 'textarea' || el.isContentEditable) return 'textbox';
                if (tag === 'input') {{
                    const t = (el.type || 'text').toLowerCase();
                    if (['submit','button','reset'].includes(t)) return 'button';
                    if (['checkbox','radio'].includes(t)) return t;
                    return t === 'search' ? 'searchbox' : 'textbox';
                }}
                return tag;
            }};
            const collected = [], seen = new Set();
            const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
            const vh = window.innerHeight || document.documentElement.clientHeight || 800;
            const collectRoot = (root, ox, oy) => {{
                if (!root || !root.querySelectorAll) return;
                for (const el of root.querySelectorAll(INTERACTIVE_SEL)) {{
                    if (seen.has(el)) continue;
                    seen.add(el);
                    if (el.disabled || el.getAttribute('aria-hidden') === 'true') continue;
                    const st = ((el.ownerDocument && el.ownerDocument.defaultView) || window).getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 1 || r.height <= 1) continue;
                    const left = ox + r.left, top = oy + r.top;
                    collected.push({{
                        el, top, left,
                        inViewport: (left + r.width) >= 0 && (top + r.height) >= 0 && left <= vw && top <= vh,
                        bbox: [Math.round(left), Math.round(top), Math.round(r.width), Math.round(r.height)],
                        x: Math.round((left + r.width / 2) * 10) / 10, y: Math.round((top + r.height / 2) * 10) / 10,
                    }});
                }}
                for (const node of root.querySelectorAll('*')) {{
                    if (node.shadowRoot) collectRoot(node.shadowRoot, ox, oy);
                    if (node.tagName === 'IFRAME') {{
                        try {{ const fr = node.getBoundingClientRect(); if (node.contentDocument && fr.width > 0 && fr.height > 0) collectRoot(node.contentDocument, ox + fr.left, oy + fr.top); }} catch (e) {{}}
                    }}
                }}
            }};
            collectRoot(document, 0, 0);
            collected.sort((a, b) => (a.inViewport !== b.inViewport) ? (a.inViewport ? -1 : 1) : (Math.abs(a.top - b.top) > 6 ? a.top - b.top : a.left - b.left));
            window.__agyRefs = Object.create(null);
            const elements = collected.slice(0, MAX_EL).map((item, i) => {{
                const el = item.el, ref = 'b' + (i + 1), tag = el.tagName.toLowerCase();
                window.__agyRefs[ref] = el;
                const entry = {{ ref, tag, role: inferRole(el), name: getLabel(el).slice(0, 120), selector: buildSelector(el), bbox: item.bbox, x: item.x, y: item.y, in_viewport: item.inViewport }};
                if (tag === 'input') {{
                    const it = (el.type || 'text').toLowerCase();
                    entry.type = it;
                    if (it !== 'password' && el.value) entry.value = String(el.value).slice(0, 120);
                }} else if ((tag === 'textarea' || tag === 'select') && el.value) entry.value = String(el.value).slice(0, 120);
                return entry;
            }});
            return {{ url: location.href, title: document.title || '', total_found: collected.length, elements }};
        }})()"""
        data = cdp.eval_js(js) or {}
        elements = list(data.get("elements") or [])
        page_url, page_title = str(data.get("url", "")), str(data.get("title", ""))
        DOM_REF_CACHE.store(elements, target_id=target_id, ws_url=ws_url, url=page_url, title=page_title)
        nav_gen = _bump_nav_generation(target_id, ws_url)
        return _ok(mode="dom", url=page_url, title=page_title, target_id=target_id, nav_generation=nav_gen,
                   count=len(elements), total_found=int(data.get("total_found", len(elements))),
                   elements=elements, elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=4.0)


def extract_browser(selector: str = "body", ref: str | None = None,
                    cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Extract clean text content from the page or a specific DOM element via pooled CDP WebSocket."""
    t0 = time.perf_counter()
    eff_sel, norm_ref, ref_entry, ref_err = _resolve_ref_args(selector or "body", ref)
    if ref_err:
        return ref_err

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        data = cdp.eval_js(f"""(() => {{
            {_js_query_helper()}
            const el = __resolveEl({json.dumps(norm_ref)}, {json.dumps(eff_sel or "body")});
            return {{url: location.href, title: document.title, text: el ? (el.innerText || el.textContent || '') : ''}};
        }})()""") or {}
        return _ok(url=data.get("url", ""), title=data.get("title", ""), text=str(data.get("text", ""))[:16000], elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, **_ref_target_kw(ref_entry), timeout=3.0)


def eval_js(expression: str, cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Evaluate a JavaScript expression in the active tab and return JSON-serializable output."""
    t0 = time.perf_counter()
    expr = str(expression or "").strip()
    if not expr:
        return _err("MISSING_EXPRESSION", "Provide --expr JavaScript expression.")

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        if (gate := check_page_gate(cdp)):
            return gate
        try:
            val = cdp.eval_js(expr, await_promise=True)
        except RuntimeError as exc:
            return _err("JS_EVAL_ERROR", str(exc))
        try:
            json.dumps(val)
            safe_val = val
        except TypeError:
            safe_val = repr(val)
        return _ok(background=True, result=safe_val, elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=5.0)


def wait_for(selector: str | None = None, text: str | None = None, url_contains: str | None = None,
             timeout_ms: int = 5000, poll_ms: int = 50,
             cdp_port: int | None = None, cdp_url: str | None = None) -> dict[str, Any]:
    """Wait until DOM selector appears, page text appears, and/or URL contains substring."""
    t0 = time.perf_counter()
    if not selector and not text and not url_contains:
        return _err("MISSING_TARGET", "Provide --selector, --text, or --url for browser wait_for.")
    timeout_s, sleep_s = max(0.05, int(timeout_ms) / 1000.0), max(0.015, int(poll_ms) / 1000.0)

    def _op(cdp: CDPClient, _tid: str | None, _ws: str) -> dict[str, Any]:
        deadline = time.perf_counter() + timeout_s
        probe_js = f"""(() => {{
            {_js_query_helper()}
            const sel = {json.dumps(selector)};
            const txt = {json.dumps(text.lower() if text else None)};
            const urlSub = {json.dumps(url_contains.lower() if url_contains else None)};
            const href = String(location.href || '');
            const urlOk = !urlSub || href.toLowerCase().includes(urlSub);
            let selOk = true;
            if (sel) {{ const el = __findDeep(document, sel); const r = el && el.getBoundingClientRect(); selOk = !!(r && r.width > 0 && r.height > 0); }}
            const txtOk = !txt || (document.body ? (document.body.innerText || document.body.textContent || '') : '').toLowerCase().includes(txt);
            return {{matched: urlOk && selOk && txtOk, url: href, urlOk, selOk, txtOk}};
        }})()"""
        while True:
            if (gate := check_page_gate(cdp)):
                return gate
            state = cdp.eval_js(probe_js, await_promise=False) or {}
            if state.get("matched"):
                return _ok(background=True, url=state.get("url", ""), selector=selector, text=text, url_contains=url_contains, elapsed_ms=_elapsed_ms(t0))
            if time.perf_counter() >= deadline:
                break
            time.sleep(min(sleep_s, max(0.005, deadline - time.perf_counter())))
        return _err("WAIT_TIMEOUT", f"Timed out after {timeout_ms}ms waiting for browser condition.",
                    selector=selector, text=text, url_contains=url_contains, elapsed_ms=_elapsed_ms(t0))

    return _run_cdp(_op, cdp_port=cdp_port, cdp_url=cdp_url, timeout=max(4.0, timeout_s + 1.0))
