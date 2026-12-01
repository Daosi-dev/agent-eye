"""Smart Capability Router, Route Cache, Circuit Breaker, Gate Detector & Batch Pipeline."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import os
import shlex
import subprocess
import threading
import time
from typing import Any, Callable
import uuid

from scripts.display_mapper import list_monitors, norm_to_physical
from scripts.engines import tier1_browser, tier2_uia, tier25_ocr, tier3_vision, tier4_lowlevel
from scripts.overlay_hud import get_hud_info_path, read_hud_info, send_hud_event, start_hud_process, stop_hud_process
from scripts.win32_core import (
    check_uipi_access,
    close_window_safe,
    enable_dpi_awareness,
    find_windows,
    get_desktop_environment,
    get_foreground_window,
    get_process_integrity_level,
    get_state_dir,
    get_window_info,
)

BROWSER_PROCESSES = frozenset({"chrome.exe", "msedge.exe", "brave.exe", "firefox.exe"})
CANVAS_APP_PREFIXES = (
    "capcut",
    "jianying",
    "godot",
    "blender",
    "obs64",
    "unity",
    "unreal",
    "photoshop",
    "premiere",
    "afterfx",
)

GATE_TEXT_MARKERS = (
    "verify you are human",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "are you a robot",
    "complete the security check",
)


def classify_window(win_info: dict[str, Any]) -> str:
    """Classify window in <1ms so the router jumps straight to the optimal tier."""
    cls = str(win_info.get("class_name", ""))
    proc = str(win_info.get("process_name", "")).lower()
    if cls == "#32770":
        return "FILE_DIALOG"
    if proc in BROWSER_PROCESSES:
        return "BROWSER"
    if any(proc.startswith(prefix) for prefix in CANVAS_APP_PREFIXES):
        return "CANVAS_APP"
    return "DESKTOP_APP"


def detect_human_gate(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in GATE_TEXT_MARKERS)


def _call_with_supported_kwargs(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call `fn` passing only keyword arguments it accepts (safe across pre/post-merge engine versions)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args, **kwargs)

    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw:
        return fn(*args, **kwargs)

    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


def _is_browser_ref(ref: str | None) -> bool:
    return bool(ref and str(ref).strip().lower().startswith("b"))


def _is_uia_ref(ref: str | None) -> bool:
    return bool(ref and str(ref).strip().lower().startswith("e"))


@dataclass
class RouteStats:
    preferred_tier: str | None = None
    uia_failures: int = 0
    last_miss_ts: float = 0.0
    calls: int = 0
    avg_ms: float = 0.0


class RouteCache:
    """In-RAM capability cache that auto-promotes Tier 2.5/3 after consecutive UIA misses (with TTL decay)."""

    def __init__(self, miss_ttl_s: float = 60.0) -> None:
        self._entries: dict[tuple[str, str], RouteStats] = {}
        self.miss_ttl_s = float(miss_ttl_s)

    def key(self, win_info: dict[str, Any]) -> tuple[str, str]:
        return (str(win_info.get("process_name", "")).lower(), str(win_info.get("class_name", "")))

    def get(self, win_info: dict[str, Any]) -> RouteStats:
        k = self.key(win_info)
        st = self._entries.get(k)
        if st is None:
            st = RouteStats()
            self._entries[k] = st
            return st
        if (
            st.preferred_tier == "tier25_ocr"
            and st.uia_failures >= 2
            and st.last_miss_ts > 0.0
            and (time.monotonic() - st.last_miss_ts) > self.miss_ttl_s
        ):
            st.uia_failures = 0
            st.preferred_tier = None
        return st

    def record_uia_miss(self, win_info: dict[str, Any]) -> None:
        st = self.get(win_info)
        st.uia_failures += 1
        st.last_miss_ts = time.monotonic()
        if st.uia_failures >= 2:
            st.preferred_tier = "tier25_ocr"

    def record_success(self, win_info: dict[str, Any], tier: str, elapsed_ms: float) -> None:
        st = self.get(win_info)
        st.calls += 1
        st.avg_ms = ((st.avg_ms * (st.calls - 1)) + elapsed_ms) / st.calls
        if tier == "tier2_uia":
            st.uia_failures = 0
            st.last_miss_ts = 0.0
        st.preferred_tier = tier


class FallbackRouter:
    """5-Stage Smart Telemetry Router coordinating Tiers 1, 2, 2.5, 3, and 4."""

    def __init__(self) -> None:
        self.cache = RouteCache()
        self._hud_lock = threading.RLock()
        self._hud_cache_path: str | None = None
        self._hud_cache_mtime_ns: int | None = None
        self._hud_cache_info: dict[str, Any] | None = None

    def close(self) -> None:
        try:
            tier25_ocr.get_ocr_worker().close()
        except Exception:
            pass
        try:
            close_pool = getattr(tier1_browser, "close_cdp_pool", None)
            if callable(close_pool):
                close_pool()
        except Exception:
            pass

    def _invalidate_hud_cache(self) -> None:
        with self._hud_lock:
            self._hud_cache_mtime_ns = None
            self._hud_cache_info = None

    def _get_hud_info_cached(self) -> dict[str, Any] | None:
        """Read hud.json cached by file mtime so hot-path actions avoid repeated disk JSON parses."""
        hud_path = get_hud_info_path()
        path_str = str(hud_path)
        try:
            mtime_ns = os.stat(hud_path).st_mtime_ns
        except OSError:
            with self._hud_lock:
                self._hud_cache_path = path_str
                self._hud_cache_mtime_ns = -1
                self._hud_cache_info = None
            return None

        with self._hud_lock:
            if self._hud_cache_path == path_str and self._hud_cache_mtime_ns == mtime_ns:
                return self._hud_cache_info

        info = read_hud_info()
        with self._hud_lock:
            self._hud_cache_path = path_str
            self._hud_cache_mtime_ns = mtime_ns
            self._hud_cache_info = info
        return info

    def _hud(self, debug: bool, payload: dict[str, Any]) -> None:
        if debug:
            if not self._get_hud_info_cached():
                start_hud_process()
                self._invalidate_hud_cache()
            send_hud_event(payload)
        else:
            # Also emit silently if user toggled HUD on via `hud on` or Ctrl+Alt+H
            if self._get_hud_info_cached():
                send_hud_event(payload)

    def _resolve_target(self, title: str | None) -> dict[str, Any]:
        if title:
            wins = find_windows(title_query=title, visible_only=True)
            if wins:
                return wins[0]
        return get_window_info(get_foreground_window())

    def _resolve_uia_ref(self, ref: str) -> dict[str, Any] | None:
        fn = getattr(tier2_uia, "resolve_uia_ref", None)
        if callable(fn):
            return fn(ref)
        return None

    def _click_uia_ref(
        self,
        ref: str,
        *,
        button: str = "left",
        clicks: int = 1,
        mode: str = "turbo",
        restore_cursor: bool = True,
        hud_cb: Callable[[dict[str, Any]], None] | None = None,
        debug: bool = False,
    ) -> dict[str, Any]:
        click_ref_fn = getattr(tier2_uia, "click_uia_ref", None)
        if button == "left" and clicks == 1 and callable(click_ref_fn):
            res_ref = click_ref_fn(ref)
            if res_ref.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: UIA REF {ref} | {res_ref.get('elapsed_ms', 0)}ms"})
                return res_ref
            if res_ref.get("code") in ("ELEVATION_REQUIRED", "REF_NOT_FOUND", "UIA_TIMEOUT"):
                return res_ref
            if res_ref.get("code") == "UIA_NO_PATTERN_HAS_BOUNDS" and res_ref.get("center_phys"):
                cx, cy = res_ref["center_phys"]
                res3 = tier3_vision.click_vision_physical(
                    int(cx),
                    int(cy),
                    button=button,
                    clicks=clicks,
                    mode=mode,
                    restore_cursor=restore_cursor,
                    target_hwnd=res_ref.get("hwnd") or None,
                    hud_cb=hud_cb,
                )
                res3["located_by"] = "tier2_uia_ref_bounds"
                res3["ref"] = ref
                return res3

        entry = self._resolve_uia_ref(ref)
        if not entry or not entry.get("center_phys"):
            return {
                "ok": False,
                "code": "REF_NOT_FOUND",
                "tier": "tier2_uia",
                "ref": ref,
                "error": f"UIA ref '{ref}' not found or expired. Run snapshot --mode tree first.",
            }
        ref_hwnd = int(entry.get("hwnd") or 0)
        if ref_hwnd:
            uipi = check_uipi_access(ref_hwnd)
            if not uipi["allowed"]:
                return {
                    "ok": False,
                    "code": "ELEVATION_REQUIRED",
                    "error": f"Target window requires '{uipi['target_label']}' integrity.",
                    "uipi": uipi,
                }
        cx, cy = entry["center_phys"]
        res3 = tier3_vision.click_vision_physical(
            int(cx),
            int(cy),
            button=button,
            clicks=clicks,
            mode=mode,
            restore_cursor=restore_cursor,
            target_hwnd=ref_hwnd or None,
            hud_cb=hud_cb,
        )
        res3["located_by"] = "tier2_uia_ref"
        res3["ref"] = ref
        return res3

    def doctor(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        req = args or {}
        dpi_mode = enable_dpi_awareness()
        monitors = list_monitors()
        browsers = tier1_browser.discover_browsers()
        cdp = tier1_browser.find_cdp_endpoint(
            cdp_port=req.get("cdp_port"),
            cdp_url=req.get("cdp_url"),
        )
        uia_ok = tier2_uia.check_uia_available()
        ocr_info = tier25_ocr.get_ocr_worker().get_info()
        rid, integrity = get_process_integrity_level(None)
        pool_stats = tier1_browser.CDP_POOL.stats() if hasattr(tier1_browser, "CDP_POOL") else {}
        return {
            "ok": True,
            "dpi_awareness": dpi_mode,
            "integrity": integrity,
            "integrity_rid": rid,
            "monitors": monitors,
            "browsers_installed": browsers,
            "cdp_active": bool(cdp),
            "cdp_port": cdp["port"] if cdp else None,
            "cdp_pool": pool_stats,
            "uia_available": uia_ok,
            "winrt_ocr": ocr_info,
            "desktop_environment": get_desktop_environment(),
            "hud_active": bool(self._get_hud_info_cached()),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def click(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        button = str(args.get("button", "left"))
        clicks = int(args.get("clicks", 1))
        mode = "human" if args.get("human") else "turbo"
        restore_cursor = not bool(args.get("no_restore_cursor", False))
        monitor = int(args.get("monitor", 0))
        ref = args.get("ref")
        selector = args.get("selector")
        text = args.get("text")
        title = args.get("title")
        x = args.get("x")
        y = args.get("y")
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        def hud_cb(ev: dict[str, Any]) -> None:
            self._hud(debug, ev)

        # 0. Direct cached ref targeting (b* -> Tier 1 DOM ref, e* -> Tier 2 UIA ref)
        if ref:
            if _is_browser_ref(ref):
                res_b = tier1_browser.click_browser(
                    ref=str(ref),
                    button=button,
                    clicks=clicks,
                    cdp_port=cdp_port,
                    cdp_url=cdp_url,
                )
                if res_b.get("ok"):
                    self._hud(debug, {"tier": f"TIER 1: DOM REF {ref} | {res_b.get('elapsed_ms', 0)}ms"})
                return res_b
            if _is_uia_ref(ref):
                return self._click_uia_ref(
                    str(ref),
                    button=button,
                    clicks=clicks,
                    mode=mode,
                    restore_cursor=restore_cursor,
                    hud_cb=hud_cb,
                    debug=debug,
                )
            # Unknown prefix: try DOM ref first, then UIA ref
            if tier1_browser.resolve_dom_ref(str(ref)) is not None:
                return tier1_browser.click_browser(
                    ref=str(ref),
                    button=button,
                    clicks=clicks,
                    cdp_port=cdp_port,
                    cdp_url=cdp_url,
                )
            return self._click_uia_ref(
                str(ref),
                button=button,
                clicks=clicks,
                mode=mode,
                restore_cursor=restore_cursor,
                hud_cb=hud_cb,
                debug=debug,
            )

        # Direct normalized Vision coordinates -> jump straight to Tier 3
        if x is not None and y is not None:
            return tier3_vision.click_vision(
                float(x),
                float(y),
                monitor_index=monitor,
                button=button,
                clicks=clicks,
                mode=mode,
                restore_cursor=restore_cursor,
                hud_cb=hud_cb,
            )

        win = self._resolve_target(title)
        hwnd = int(win.get("hwnd", 0))
        if hwnd:
            uipi = check_uipi_access(hwnd)
            if not uipi["allowed"]:
                return {
                    "ok": False,
                    "code": "ELEVATION_REQUIRED",
                    "error": f"Window '{win.get('title', '')}' requires '{uipi['target_label']}' integrity.",
                    "uipi": uipi,
                }

        wclass = classify_window(win)
        stats = self.cache.get(win)

        # 1. Browser / selector path -> Tier 1 Raw CDP (supports left/right/double click)
        if wclass == "BROWSER" or selector or cdp_port is not None or cdp_url is not None:
            res1 = tier1_browser.click_browser(
                selector=selector,
                text=text,
                button=button,
                clicks=clicks,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                return res1
            if res1.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: RAW CDP | {res1.get('elapsed_ms', 0)}ms"})
                self.cache.record_success(win, "tier1_browser", float(res1.get("elapsed_ms", 0)))
                return res1
            if selector and not text:
                return res1

        if not text:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --ref, --text, --selector, or --x/--y."}

        # 2. Tier 2 UIA (skip for CANVAS_APP or auto-promoted windows; pass resolved hwnd directly)
        skip_uia = (wclass == "CANVAS_APP") or (stats.preferred_tier == "tier25_ocr")
        if not skip_uia and button == "left" and clicks == 1:
            res2 = _call_with_supported_kwargs(
                tier2_uia.click_uia,
                text=text,
                title=title,
                hwnd=hwnd or None,
                timeout_ms=200,
            )
            if res2.get("code") == "ELEVATION_REQUIRED":
                return res2
            if res2.get("code") == "UIA_TIMEOUT" and res2.get("invoke_in_flight", True):
                return res2
            if res2.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: WINDOWS UIA | {res2.get('elapsed_ms', 0)}ms"})
                self.cache.record_success(win, "tier2_uia", float(res2.get("elapsed_ms", 0)))
                return res2
            if res2.get("code") == "UIA_NO_PATTERN_HAS_BOUNDS" and res2.get("center_phys"):
                cx, cy = res2["center_phys"]
                res3 = tier3_vision.click_vision_physical(
                    cx, cy, button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor, target_hwnd=hwnd, hud_cb=hud_cb
                )
                res3["located_by"] = "tier2_uia_bounds"
                return res3
            self.cache.record_uia_miss(win)

        # 3. Tier 2.5 WinRT OCR -> Tier 3 physical click
        ocr_res = tier25_ocr.find_text_on_screen(text, window_title=title, monitor_index=monitor)
        ocr_lines_str = "\n".join(ocr_res.get("lines", []))
        if ocr_lines_str and detect_human_gate(ocr_lines_str):
            return {
                "ok": False,
                "code": "HUMAN_HANDOFF_REQUIRED",
                "tier": "tier25_ocr",
                "error": "Human verification / CAPTCHA challenge detected on screen. Please complete it manually.",
            }
        if not ocr_res.get("ok"):
            if not args.get("no_snapshot_on_fail") and ocr_res.get("code") == "OCR_TEXT_NOT_FOUND":
                snap_res = _call_with_supported_kwargs(
                    tier3_vision.snapshot,
                    monitor_index=monitor,
                    window_title=title,
                    grid=True,
                    save_raw=False,
                )
                if snap_res.get("ok"):
                    ocr_res["fallback_snapshot_path"] = snap_res["image_path"]
            return ocr_res

        cx, cy = ocr_res["center_phys"]
        click_res = tier3_vision.click_vision_physical(
            cx,
            cy,
            button=button,
            clicks=clicks,
            mode=mode,
            restore_cursor=restore_cursor,
            target_hwnd=hwnd or None,
            hud_cb=hud_cb,
        )
        click_res["located_by"] = "tier25_ocr"
        click_res["ocr_ms"] = ocr_res.get("elapsed_ms", 0)
        click_res["matched_text"] = ocr_res.get("matched_text", text)
        click_res["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if click_res.get("ok"):
            self._hud(debug, {"tier": f"TIER 2.5 OCR -> T3 | {click_res['total_ms']}ms", "click": [cx, cy]})
            self.cache.record_success(win, "tier25_ocr", click_res["total_ms"])
        return click_res

    def type_text(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        text = str(args.get("text", ""))
        ref = args.get("ref")
        selector = args.get("selector")
        title = args.get("title")
        human = bool(args.get("human", False))
        no_clipboard = bool(args.get("no_clipboard", False))
        enter = bool(args.get("enter", False))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if ref:
            if _is_browser_ref(ref):
                res1 = tier1_browser.type_browser(
                    ref=str(ref),
                    text=text,
                    enter=enter,
                    cdp_port=cdp_port,
                    cdp_url=cdp_url,
                )
                if res1.get("ok"):
                    self._hud(debug, {"tier": f"TIER 1: CDP TYPE {ref} | {res1.get('elapsed_ms', 0)}ms"})
                return res1
            if _is_uia_ref(ref):
                entry = self._resolve_uia_ref(str(ref))
                if not entry:
                    return {
                        "ok": False,
                        "code": "REF_NOT_FOUND",
                        "tier": "tier2_uia",
                        "ref": str(ref),
                        "error": f"UIA ref '{ref}' not found or expired. Run snapshot --mode tree first.",
                    }
                ref_hwnd = int(entry.get("hwnd") or 0)
                if entry.get("center_phys"):
                    cx, cy = entry["center_phys"]
                    click_res = tier3_vision.click_vision_physical(
                        int(cx), int(cy), mode="turbo", restore_cursor=True, target_hwnd=ref_hwnd or None
                    )
                    if not click_res.get("ok") and click_res.get("code") == "ELEVATION_REQUIRED":
                        return click_res
                if not human and not no_clipboard:
                    res_clip = tier4_lowlevel.atomic_clipboard_paste(text, target_hwnd=ref_hwnd, press_enter=enter)
                    res_clip["ref"] = str(ref)
                    return res_clip
                res_u = tier4_lowlevel.send_unicode_text(text, human=human, target_hwnd=ref_hwnd, press_enter=enter)
                res_u["ref"] = str(ref)
                return res_u

        win = self._resolve_target(title)
        hwnd = int(win.get("hwnd", 0))
        wclass = classify_window(win)

        if wclass == "FILE_DIALOG":
            res_dlg = tier2_uia.handle_file_dialog_fastpath(hwnd, text=text, submit=enter)
            if res_dlg.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: #32770 FASTPATH | {res_dlg.get('elapsed_ms', 0)}ms"})
                return res_dlg

        if selector and (
            wclass == "BROWSER"
            or cdp_port is not None
            or cdp_url is not None
            or tier1_browser.find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url)
        ):
            res1 = tier1_browser.type_browser(
                selector=selector,
                text=text,
                enter=enter,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": f"TIER 1: CDP TYPE | {res1.get('elapsed_ms', 0)}ms"})
                return res1

        if not human and not no_clipboard:
            res_clip = tier4_lowlevel.atomic_clipboard_paste(text, target_hwnd=hwnd, press_enter=enter)
            if res_clip.get("ok") or res_clip.get("code") == "ELEVATION_REQUIRED":
                self._hud(debug, {"tier": "TIER 4: ATOMIC CLIPBOARD"})
                return res_clip

        res_u = tier4_lowlevel.send_unicode_text(text, human=human, target_hwnd=hwnd, press_enter=enter)
        self._hud(debug, {"tier": "TIER 4: UNICODE KEYS"})
        return res_u

    def fill(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        ref = args.get("ref")
        selector = args.get("selector")
        text = str(args.get("text", ""))
        if "clear" in args:
            clear = bool(args.get("clear"))
        else:
            clear = not bool(args.get("no_clear", False))
        enter = bool(args.get("enter", False))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if ref and _is_uia_ref(ref):
            entry = self._resolve_uia_ref(str(ref))
            if not entry:
                return {
                    "ok": False,
                    "code": "REF_NOT_FOUND",
                    "tier": "tier2_uia",
                    "ref": str(ref),
                    "error": f"UIA ref '{ref}' not found or expired. Run snapshot --mode tree first.",
                }
            ref_hwnd = int(entry.get("hwnd") or 0)
            if entry.get("center_phys"):
                cx, cy = entry["center_phys"]
                click_res = tier3_vision.click_vision_physical(
                    int(cx), int(cy), mode="turbo", restore_cursor=True, target_hwnd=ref_hwnd or None
                )
                if not click_res.get("ok") and click_res.get("code") == "ELEVATION_REQUIRED":
                    return click_res
            if clear:
                tier4_lowlevel.send_hotkey("ctrl+a", force=True, target_hwnd=ref_hwnd)
                tier4_lowlevel.send_hotkey("backspace", force=True, target_hwnd=ref_hwnd)
            res = tier4_lowlevel.atomic_clipboard_paste(text, target_hwnd=ref_hwnd, press_enter=enter)
            res["ref"] = str(ref)
            res["cleared"] = clear
            return res

        res1 = tier1_browser.fill(
            selector=selector,
            ref=str(ref) if ref else None,
            text=text,
            clear=clear,
            enter=enter,
            cdp_port=cdp_port,
            cdp_url=cdp_url,
        )
        if res1.get("ok"):
            self._hud(debug, {"tier": f"TIER 1: CDP FILL | {res1.get('elapsed_ms', 0)}ms"})
        return res1

    def hover(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        ref = args.get("ref")
        selector = args.get("selector")
        x = args.get("x")
        y = args.get("y")
        monitor = int(args.get("monitor", 0))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if (ref and _is_browser_ref(ref)) or selector:
            res1 = tier1_browser.hover(
                selector=selector,
                ref=str(ref) if ref else None,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: CDP HOVER | {res1.get('elapsed_ms', 0)}ms"})
            return res1

        if ref and _is_uia_ref(ref):
            entry = self._resolve_uia_ref(str(ref))
            if not entry or not entry.get("center_phys"):
                return {
                    "ok": False,
                    "code": "REF_NOT_FOUND",
                    "tier": "tier2_uia",
                    "ref": str(ref),
                    "error": f"UIA ref '{ref}' not found or expired.",
                }
            ref_hwnd = int(entry.get("hwnd") or 0)
            if ref_hwnd:
                uipi = check_uipi_access(ref_hwnd)
                if not uipi["allowed"]:
                    return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}
            cx, cy = int(entry["center_phys"][0]), int(entry["center_phys"][1])
            tier4_lowlevel.move_mouse_abs(cx, cy)
            self._hud(debug, {"tier": f"TIER 2->4: HOVER {ref}"})
            return {
                "ok": True,
                "tier": "tier4_lowlevel",
                "ref": str(ref),
                "phys_xy": [cx, cy],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if x is not None and y is not None:
            px, py = norm_to_physical(float(x), float(y), monitor)
            tier4_lowlevel.move_mouse_abs(px, py)
            self._hud(debug, {"tier": "TIER 3->4: HOVER"})
            return {
                "ok": True,
                "tier": "tier3_vision",
                "phys_xy": [px, py],
                "norm_xy": [float(x), float(y)],
                "monitor": monitor,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --ref, --selector, or --x/--y for hover."}

    def select_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        res = tier1_browser.select_option(
            selector=args.get("selector"),
            ref=args.get("ref"),
            value=args.get("value"),
            label=args.get("label"),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )
        if res.get("ok"):
            self._hud(debug, {"tier": f"TIER 1: CDP SELECT | {res.get('elapsed_ms', 0)}ms"})
        return res

    def press_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        key = str(args.get("key", "")).strip()
        if not key:
            return {"ok": False, "code": "MISSING_KEY", "error": "Provide --key to press."}
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")
        title = args.get("title")

        win = self._resolve_target(title)
        wclass = classify_window(win)
        hwnd = int(win.get("hwnd", 0))

        if wclass == "BROWSER" or cdp_port is not None or cdp_url is not None:
            res1 = tier1_browser.press_key(key, cdp_port=cdp_port, cdp_url=cdp_url)
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": f"TIER 1: CDP PRESS ({key})"})
                return res1

        res4 = tier4_lowlevel.send_hotkey(key, force=bool(args.get("force", False)), target_hwnd=hwnd)
        if res4.get("ok"):
            self._hud(debug, {"tier": f"TIER 4: PRESS ({key})"})
        return res4

    def tabs_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")
        if args.get("new") is not None:
            return tier1_browser.new_tab(url=str(args.get("new") or "about:blank"), cdp_port=cdp_port, cdp_url=cdp_url)
        if args.get("switch") is not None:
            return tier1_browser.switch_tab(args["switch"], cdp_port=cdp_port, cdp_url=cdp_url)
        if args.get("close") is not None:
            target = args["close"]
            return tier1_browser.close_tab(target if target != "" else None, cdp_port=cdp_port, cdp_url=cdp_url)
        return tier1_browser.list_tabs(cdp_port=cdp_port, cdp_url=cdp_url)

    def scroll(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        dy = args.get("dy")
        dx = args.get("dx")
        delta_y = args.get("delta_y")
        delta_x = args.get("delta_x")
        ref = args.get("ref")
        selector = args.get("selector")
        x = args.get("x")
        y = args.get("y")
        monitor = int(args.get("monitor", 0))
        title = args.get("title")
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if (ref and _is_browser_ref(ref)) or selector:
            res1 = tier1_browser.scroll_browser(
                delta_y=delta_y,
                delta_x=delta_x,
                selector=selector,
                ref=str(ref) if ref else None,
                dy=int(dy) if dy is not None else (-3 if delta_y is None else None),
                dx=int(dx) if dx is not None else (0 if delta_x is None else None),
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("ok"):
                self._hud(debug, {"tier": "TIER 1: CDP SCROLL"})
            return res1

        if ref and _is_uia_ref(ref):
            entry = self._resolve_uia_ref(str(ref))
            if not entry or not entry.get("center_phys"):
                return {
                    "ok": False,
                    "code": "REF_NOT_FOUND",
                    "tier": "tier2_uia",
                    "ref": str(ref),
                    "error": f"UIA ref '{ref}' not found or expired.",
                }
            px, py = int(entry["center_phys"][0]), int(entry["center_phys"][1])
            eff_dy = int(dy) if dy is not None else (-3 if delta_y is None else int(-delta_y // 120 or -1))
            eff_dx = int(dx) if dx is not None else (0 if delta_x is None else int(-delta_x // 120))
            tier4_lowlevel.send_mouse_wheel(px, py, dy=eff_dy, dx=eff_dx)
            self._hud(debug, {"tier": f"TIER 2->4: SCROLL {ref}"})
            return {"ok": True, "tier": "tier4_lowlevel", "ref": str(ref), "phys_xy": [px, py], "dy": eff_dy, "dx": eff_dx}

        win = self._resolve_target(title)
        if x is None and y is None and (classify_window(win) == "BROWSER" or cdp_port is not None or cdp_url is not None):
            res1 = tier1_browser.scroll_browser(
                delta_y=delta_y,
                delta_x=delta_x,
                dy=int(dy) if dy is not None else (-3 if delta_y is None else None),
                dx=int(dx) if dx is not None else (0 if delta_x is None else None),
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": "TIER 1: CDP SCROLL"})
                return res1

        eff_dy = int(dy) if dy is not None else -3
        eff_dx = int(dx) if dx is not None else 0
        if x is not None and y is not None:
            px, py = norm_to_physical(float(x), float(y), monitor)
        else:
            l, t, r, b = win["rect"]
            px, py = (l + r) // 2, (t + b) // 2
        tier4_lowlevel.send_mouse_wheel(px, py, dy=eff_dy, dx=eff_dx)
        self._hud(debug, {"tier": "TIER 4: MOUSE WHEEL"})
        return {"ok": True, "tier": "tier4_lowlevel", "phys_xy": [px, py], "dy": eff_dy, "dx": eff_dx}

    def extract(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        selector = args.get("selector")
        ref = args.get("ref")
        title = args.get("title")
        monitor = int(args.get("monitor", 0))
        force_ocr = bool(args.get("ocr", False))
        image_path = args.get("image")
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if image_path:
            res_ocr = tier25_ocr.get_ocr_worker().recognize_file(str(image_path))
            res_ocr["tier"] = "tier25_ocr"
            if res_ocr.get("lines"):
                res_ocr["text"] = "\n".join(res_ocr["lines"])
            self._hud(debug, {"tier": "TIER 2.5: OCR FILE"})
            return res_ocr

        win = self._resolve_target(title)
        hwnd = int(win.get("hwnd") or 0)
        wclass = classify_window(win)
        if not force_ocr and (selector or _is_browser_ref(ref) or wclass == "BROWSER" or cdp_port is not None or cdp_url is not None):
            res1 = tier1_browser.extract_browser(
                selector=selector or "body",
                ref=str(ref) if _is_browser_ref(ref) else None,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": "TIER 1: CDP EXTRACT"})
                return res1

        if not force_ocr and wclass != "CANVAS_APP":
            res2 = _call_with_supported_kwargs(
                tier2_uia.extract_uia,
                title=title,
                hwnd=hwnd or None,
            )
            if res2.get("ok"):
                self._hud(debug, {"tier": "TIER 2: UIA EXTRACT"})
                return res2

        # Fallback to WinRT OCR full capture (thread-safe unique BMP path)
        from scripts.display_mapper import get_monitor

        try:
            if title and hwnd:
                l, t, r, b = win["rect"]
                img = tier3_vision.capture_region_pil(l, t, max(1, r - l), max(1, b - t))
            else:
                mon = get_monitor(monitor, list_monitors())
                img = tier3_vision.capture_region_pil(mon["left"], mon["top"], mon["width"], mon["height"])
        except tier3_vision.DesktopCaptureUnavailableError as exc:
            return tier3_vision._desktop_capture_error_payload(exc)

        bmp = get_state_dir() / f"extract_ocr_{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}.bmp"
        try:
            img.save(bmp, format="BMP")
            res_ocr = tier25_ocr.get_ocr_worker().recognize_file(bmp)
        finally:
            try:
                bmp.unlink(missing_ok=True)
            except OSError:
                pass
        res_ocr["tier"] = "tier25_ocr"
        if res_ocr.get("lines"):
            res_ocr["text"] = "\n".join(res_ocr["lines"])
        self._hud(debug, {"tier": "TIER 2.5: OCR EXTRACT"})
        return res_ocr

    def batch(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        steps = args.get("steps") or []
        stop_on_error = not bool(args.get("continue_on_error", False))
        default_cdp_port = args.get("cdp_port")
        default_cdp_url = args.get("cdp_url")
        results: list[dict[str, Any]] = []

        for idx, raw_step in enumerate(steps):
            step = dict(raw_step) if isinstance(raw_step, dict) else {}
            if default_cdp_port is not None and "cdp_port" not in step:
                step["cdp_port"] = default_cdp_port
            if default_cdp_url is not None and "cdp_url" not in step:
                step["cdp_url"] = default_cdp_url

            action = str(step.get("action", "")).lower()
            if action in ("click", "double_click", "right_click"):
                if action == "double_click":
                    step["clicks"] = 2
                elif action == "right_click":
                    step["button"] = "right"
                res = self.click(step, debug=debug)
            elif action == "type":
                res = self.type_text(step, debug=debug)
            elif action == "fill":
                res = self.fill(step, debug=debug)
            elif action == "hover":
                res = self.hover(step, debug=debug)
            elif action == "select":
                res = self.select_cmd(step, debug=debug)
            elif action == "press":
                res = self.press_cmd(step, debug=debug)
            elif action == "hotkey":
                res = tier4_lowlevel.send_hotkey(str(step.get("keys", "")), force=bool(step.get("force", False)))
            elif action == "drag":
                mode = "turbo" if step.get("turbo") else "human"
                res = tier3_vision.drag_vision(
                    float(step["x1"]),
                    float(step["y1"]),
                    float(step["x2"]),
                    float(step["y2"]),
                    monitor_index=int(step.get("monitor", 0)),
                    mode=mode,
                    verify=not bool(step.get("no_verify", False)),
                )
            elif action == "scroll":
                res = self.scroll(step, debug=debug)
            elif action == "snapshot":
                res = self.snapshot(step, debug=debug)
            elif action == "extract":
                res = self.extract(step, debug=debug)
            elif action == "navigate":
                res = tier1_browser.navigate(
                    url=str(step.get("url", "")),
                    wait_until=str(step.get("wait_until", "load")),
                    timeout_ms=int(step.get("timeout_ms", 10000)),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "back":
                res = tier1_browser.back(cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
            elif action == "forward":
                res = tier1_browser.forward(cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
            elif action == "reload":
                res = tier1_browser.reload(
                    ignore_cache=bool(step.get("ignore_cache", False)),
                    wait_until=str(step.get("wait_until", "load")),
                    timeout_ms=int(step.get("timeout_ms", 10000)),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "tabs":
                res = self.tabs_cmd(step)
            elif action == "new_tab":
                res = tier1_browser.new_tab(
                    url=str(step.get("url", "about:blank")),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "switch_tab":
                target = step.get("target") if step.get("target") is not None else step.get("switch", 0)
                res = tier1_browser.switch_tab(target, cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
            elif action == "close_tab":
                target = step.get("target") if step.get("target") is not None else step.get("close")
                res = tier1_browser.close_tab(target, cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
            elif action == "eval":
                res = tier1_browser.eval_js(
                    expression=str(step.get("expr") or step.get("expression") or ""),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "browser_screenshot":
                res = tier1_browser.screenshot_browser(
                    out_path=step.get("out"),
                    full_page=bool(step.get("full_page", False)),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "sleep":
                ms = float(step.get("ms", 100))
                time.sleep(ms / 1000.0)
                res = {"ok": True, "action": "sleep", "ms": ms}
            elif action == "wait_selector":
                res = tier1_browser.wait_for(
                    selector=step.get("selector"),
                    timeout_ms=int(step.get("timeout_ms", 5000)),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "wait_url":
                res = tier1_browser.wait_for(
                    url_contains=step.get("url") or step.get("url_contains"),
                    timeout_ms=int(step.get("timeout_ms", 5000)),
                    cdp_port=step.get("cdp_port"),
                    cdp_url=step.get("cdp_url"),
                )
            elif action == "wait":
                res = self.wait_cmd(step)
            elif action == "wait_window":
                title_q = str(step.get("title", ""))
                timeout_ms = int(step.get("timeout_ms", 3000))
                deadline = time.perf_counter() + (timeout_ms / 1000.0)
                matched = []
                while time.perf_counter() < deadline:
                    matched = find_windows(title_query=title_q, visible_only=True)
                    if matched:
                        break
                    time.sleep(0.05)
                res = (
                    {"ok": True, "action": "wait_window", "hwnd": matched[0]["hwnd"], "title": matched[0]["title"]}
                    if matched
                    else {"ok": False, "code": "WAIT_WINDOW_TIMEOUT", "error": f"Window '{title_q}' did not appear."}
                )
            elif action == "wait_text":
                q = str(step.get("text", ""))
                timeout_ms = int(step.get("timeout_ms", 3000))
                if step.get("cdp_port") is not None or step.get("cdp_url") is not None:
                    res = tier1_browser.wait_for(
                        text=q,
                        timeout_ms=timeout_ms,
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                else:
                    deadline = time.perf_counter() + (timeout_ms / 1000.0)
                    res = {"ok": False, "code": "WAIT_TEXT_TIMEOUT", "error": f"Text '{q}' did not appear."}
                    while time.perf_counter() < deadline:
                        probe = tier25_ocr.find_text_on_screen(
                            q, window_title=step.get("title"), monitor_index=int(step.get("monitor", 0))
                        )
                        if probe.get("ok"):
                            res = {"ok": True, "action": "wait_text", "matched_text": probe.get("matched_text")}
                            break
                        time.sleep(0.08)
            else:
                res = {"ok": False, "code": "UNKNOWN_BATCH_ACTION", "error": f"Unknown action '{action}'"}

            results.append({"step": idx, "action": action, **res})
            if not res.get("ok") and stop_on_error:
                return {
                    "ok": False,
                    "code": res.get("code", "BATCH_STEP_FAILED"),
                    "failed_step": idx,
                    "results": results,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

        return {
            "ok": True,
            "steps_executed": len(results),
            "results": results,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def snapshot(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        mode = str(args.get("mode", "vision")).lower()
        monitor = int(args.get("monitor", 0))
        window_title = args.get("window")
        grid = not bool(args.get("no_grid", False))
        out_path = args.get("out")
        save_raw = bool(args.get("save_raw", False))
        max_elements = int(args.get("max_elements", 150))
        max_depth = int(args.get("max_depth", 8))
        interactive_only = bool(args.get("interactive_only", True))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if mode == "dom":
            res = tier1_browser.snapshot_dom(
                max_elements=max_elements,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: DOM SNAPSHOT ({res.get('count', 0)})"})
            return res

        if mode == "tree":
            win = self._resolve_target(window_title)
            hwnd = int(win.get("hwnd") or 0) or None
            res = _call_with_supported_kwargs(
                tier2_uia.snapshot_uia_tree,
                title=window_title,
                hwnd=hwnd,
                max_elements=max_elements,
                max_depth=max_depth,
                interactive_only=interactive_only,
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: UIA TREE ({res.get('count', 0)})"})
            return res

        if mode == "auto":
            win = self._resolve_target(window_title)
            hwnd = int(win.get("hwnd") or 0) or None
            wclass = classify_window(win)

            # Fast path: BROWSER + reachable CDP -> Tier 1 DOM snapshot (~10ms vs 530ms UIA!)
            if wclass == "BROWSER" or cdp_port is not None or cdp_url is not None:
                cdp_ready = (
                    cdp_port is not None
                    or cdp_url is not None
                    or tier1_browser.find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url) is not None
                )
                if cdp_ready:
                    dom_res = tier1_browser.snapshot_dom(
                        max_elements=max_elements,
                        cdp_port=cdp_port,
                        cdp_url=cdp_url,
                    )
                    if dom_res.get("code") == "HUMAN_HANDOFF_REQUIRED":
                        return dom_res
                    if dom_res.get("ok") and int(dom_res.get("count", 0)) >= 1:
                        self._hud(debug, {"tier": f"TIER 1: AUTO DOM ({dom_res['count']})"})
                        return dom_res

                # Graceful fallback from browser -> UIA tree -> Vision
                tree_res = _call_with_supported_kwargs(
                    tier2_uia.snapshot_uia_tree,
                    title=window_title or win.get("title"),
                    hwnd=hwnd,
                    max_elements=max_elements,
                    max_depth=max_depth,
                    interactive_only=interactive_only,
                )
                if tree_res.get("ok") and int(tree_res.get("count", 0)) >= 3:
                    self._hud(debug, {"tier": f"TIER 2: AUTO TREE ({tree_res['count']})"})
                    return tree_res

            elif wclass in ("DESKTOP_APP", "FILE_DIALOG"):
                tree_res = _call_with_supported_kwargs(
                    tier2_uia.snapshot_uia_tree,
                    title=window_title or win.get("title"),
                    hwnd=hwnd,
                    max_elements=max_elements,
                    max_depth=max_depth,
                    interactive_only=interactive_only,
                )
                if tree_res.get("ok") and int(tree_res.get("count", 0)) >= 3:
                    self._hud(debug, {"tier": f"TIER 2: AUTO TREE ({tree_res['count']})"})
                    return tree_res

        res = _call_with_supported_kwargs(
            tier3_vision.snapshot,
            monitor_index=monitor,
            window_title=window_title,
            grid=grid,
            out_path=out_path,
            save_raw=save_raw,
        )
        if res.get("ok"):
            self._hud(debug, {"tier": f"TIER 3: SNAPSHOT | {res.get('elapsed_ms', 0)}ms"})
        return res

    def list_windows_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        wins = find_windows(
            title_query=args.get("title"),
            process_query=args.get("process"),
            visible_only=True,
        )
        enriched: list[dict[str, Any]] = []
        for w in wins:
            if not w.get("title") and not w.get("process_name"):
                continue
            uipi = check_uipi_access(int(w["hwnd"]))
            enriched.append(
                {
                    **w,
                    "category": classify_window(w),
                    "integrity": uipi.get("target_label", "unknown"),
                    "uipi_allowed": bool(uipi.get("allowed", True)),
                }
            )
        return {
            "ok": True,
            "count": len(enriched),
            "windows": enriched,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def launch(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        target = str(args.get("target", "")).strip()
        if not target:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --target executable path or name."}
        extra = shlex.split(str(args.get("args", "")), posix=False) if args.get("args") else []
        try:
            proc = subprocess.Popen(
                [target, *extra],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x00000200,
            )
        except OSError as exc:
            return {"ok": False, "code": "LAUNCH_FAILED", "error": str(exc)}

        wait_title = args.get("wait_title")
        matched: dict[str, Any] | None = None
        if wait_title:
            timeout_ms = int(args.get("timeout_ms", 4000))
            deadline = time.perf_counter() + (timeout_ms / 1000.0)
            while time.perf_counter() < deadline:
                found = find_windows(title_query=str(wait_title), visible_only=True)
                if found:
                    matched = found[0]
                    break
                time.sleep(0.05)

        return {
            "ok": True,
            "pid": proc.pid,
            "target": target,
            "window": matched,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def focus_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        hwnd = int(args.get("hwnd") or 0)
        if not hwnd:
            win = self._resolve_target(args.get("title"))
            hwnd = int(win.get("hwnd") or 0)
        if not hwnd:
            return {"ok": False, "code": "WINDOW_NOT_FOUND", "error": "No matching visible window found."}
        res = tier4_lowlevel.ensure_window_focus(hwnd)
        if res.get("ok"):
            res["hwnd"] = hwnd
        return res

    def close_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        hwnd = int(args.get("hwnd") or 0)
        if not hwnd:
            title = args.get("title")
            if not title:
                return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --title or --hwnd to close."}
            wins = find_windows(title_query=str(title), visible_only=True)
            if not wins:
                return {"ok": False, "code": "WINDOW_NOT_FOUND", "error": f"No window matching '{title}'."}
            hwnd = int(wins[0]["hwnd"])
        return close_window_safe(hwnd)

    def wait_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        window_q = args.get("window")
        text_q = args.get("text")
        selector_q = args.get("selector")
        url_q = args.get("url") or args.get("url_contains")
        monitor = int(args.get("monitor", 0))
        timeout_ms = int(args.get("timeout_ms", 3000))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if not window_q and not text_q and not selector_q and not url_q:
            return {
                "ok": False,
                "code": "MISSING_TARGET",
                "error": "Provide --window, --text, --selector, or --url to wait for.",
            }

        # Browser CDP wait fast-path for --selector / --url (or explicit CDP args)
        if selector_q or url_q:
            return tier1_browser.wait_for(
                selector=selector_q,
                text=text_q,
                url_contains=url_q,
                timeout_ms=timeout_ms,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )

        if text_q and not window_q and (cdp_port is not None or cdp_url is not None):
            return tier1_browser.wait_for(
                text=str(text_q),
                timeout_ms=timeout_ms,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )

        deadline = time.perf_counter() + (timeout_ms / 1000.0)
        while time.perf_counter() < deadline:
            if window_q:
                found = find_windows(title_query=str(window_q), visible_only=True)
                if found and not text_q:
                    return {
                        "ok": True,
                        "window": found[0],
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
            if text_q:
                probe = tier25_ocr.find_text_on_screen(
                    str(text_q), window_title=window_q, monitor_index=monitor
                )
                if probe.get("code") == "DESKTOP_CAPTURE_UNAVAILABLE":
                    return probe
                if probe.get("ok"):
                    return {
                        "ok": True,
                        "matched_text": probe.get("matched_text"),
                        "center_phys": probe.get("center_phys"),
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
            time.sleep(0.06)

        return {
            "ok": False,
            "code": "WAIT_TIMEOUT",
            "error": f"Timed out after {timeout_ms}ms waiting for target.",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def clipboard_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "get")).lower()
        if action == "get":
            has_txt, val = tier4_lowlevel.get_clipboard_text()
            return {"ok": True, "has_text": has_txt, "text": val}
        if action == "set":
            ok = tier4_lowlevel.set_clipboard_text(str(args.get("text", "")))
            return {"ok": ok}
        if action == "clear":
            ok = tier4_lowlevel.set_clipboard_text(None)
            return {"ok": ok}
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown clipboard action '{action}'"}

    def dispatch(self, cmd: str, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        if cmd == "doctor":
            return self.doctor(args)
        if cmd == "snapshot":
            return self.snapshot(args, debug=debug)
        if cmd == "windows":
            return self.list_windows_cmd(args)
        if cmd == "launch":
            return self.launch(args)
        if cmd == "focus":
            return self.focus_cmd(args)
        if cmd == "close":
            return self.close_cmd(args)
        if cmd == "wait":
            return self.wait_cmd(args)
        if cmd == "clipboard":
            return self.clipboard_cmd(args)
        if cmd == "click":
            return self.click(args, debug=debug)
        if cmd == "drag":
            mode = "turbo" if args.get("turbo") else "human"
            return tier3_vision.drag_vision(
                float(args["x1"]),
                float(args["y1"]),
                float(args["x2"]),
                float(args["y2"]),
                monitor_index=int(args.get("monitor", 0)),
                mode=mode,
                verify=not bool(args.get("no_verify", False)),
                hud_cb=(lambda ev: self._hud(debug, ev)),
            )
        if cmd == "type":
            return self.type_text(args, debug=debug)
        if cmd == "fill":
            return self.fill(args, debug=debug)
        if cmd == "hover":
            return self.hover(args, debug=debug)
        if cmd == "select":
            return self.select_cmd(args, debug=debug)
        if cmd == "press":
            return self.press_cmd(args, debug=debug)
        if cmd == "hotkey":
            win = self._resolve_target(args.get("title")) if args.get("title") else {"hwnd": 0}
            res = tier4_lowlevel.send_hotkey(
                str(args.get("keys", "")),
                force=bool(args.get("force", False)),
                target_hwnd=int(win.get("hwnd", 0)),
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 4: HOTKEY ({args.get('keys', '')})"})
            return res
        if cmd == "scroll":
            return self.scroll(args, debug=debug)
        if cmd == "extract":
            return self.extract(args, debug=debug)
        if cmd == "open_browser":
            return tier1_browser.open_browser(
                url=str(args.get("url", "about:blank")),
                browser=str(args.get("browser", "auto")),
                port=int(args.get("port") or args.get("cdp_port") or 9222),
                headless=bool(args.get("headless", False)),
            )
        if cmd == "navigate":
            res = tier1_browser.navigate(
                url=str(args.get("url", "")),
                wait_until=str(args.get("wait_until", "load")),
                timeout_ms=int(args.get("timeout_ms", 10000)),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: NAVIGATE | {res.get('elapsed_ms', 0)}ms"})
            return res
        if cmd == "back":
            return tier1_browser.back(cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "forward":
            return tier1_browser.forward(cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "reload":
            return tier1_browser.reload(
                ignore_cache=bool(args.get("ignore_cache", False)),
                wait_until=str(args.get("wait_until", "load")),
                timeout_ms=int(args.get("timeout_ms", 10000)),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "tabs":
            return self.tabs_cmd(args)
        if cmd == "new_tab":
            return tier1_browser.new_tab(
                url=str(args.get("url", "about:blank")),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "switch_tab":
            target = args.get("target") if args.get("target") is not None else args.get("switch", 0)
            return tier1_browser.switch_tab(target, cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "close_tab":
            target = args.get("target") if args.get("target") is not None else args.get("close")
            return tier1_browser.close_tab(target, cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "eval":
            return tier1_browser.eval_js(
                expression=str(args.get("expr") or args.get("expression") or ""),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "browser_screenshot":
            return tier1_browser.screenshot_browser(
                out_path=args.get("out"),
                full_page=bool(args.get("full_page", False)),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "batch":
            return self.batch(args, debug=debug)
        if cmd == "hud":
            action = str(args.get("action", "status"))
            if action == "on":
                res = start_hud_process()
                self._invalidate_hud_cache()
                return res
            if action == "off":
                res = stop_hud_process()
                self._invalidate_hud_cache()
                return res
            if action == "status":
                info = self._get_hud_info_cached()
                return {"ok": True, "running": bool(info), **(info or {})}
            if action == "demo":
                res = start_hud_process()
                self._invalidate_hud_cache()
                send_hud_event(
                    {
                        "tier": "HUD DEMO: ALL TIERS READY",
                        "points": [[120, 120], [240, 160], [380, 210], [500, 260]],
                        "click": [500, 260],
                    }
                )
                return res
        return {"ok": False, "code": "UNKNOWN_COMMAND", "error": f"Unknown command: '{cmd}'"}
