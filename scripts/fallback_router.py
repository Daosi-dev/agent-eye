"""Smart Capability Router, Route Cache, Circuit Breaker, Gate Detector & Batch Pipeline."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import os
from pathlib import Path
import shlex
import subprocess
import threading
import time
from typing import Any, Callable
import uuid

from scripts.audit_store import AuditStore, get_audit_db_path
from scripts.context_archive import ContextArchive
from scripts.contracts import (
    RISK_MUTATING,
    RISK_READ_ONLY,
    RISK_UNCERTAIN,
    SCHEMA_VERSION,
    check_policy,
    classify_action,
    err_envelope,
    fingerprint_request,
    new_request_id,
    normalize_to_v3,
    ok_envelope,
    IdempotencyStore,
)
from scripts.engines import tier2_uia, tier25_ocr, tier3_vision, tier4_lowlevel, tier5_terminal
from scripts.input_ledger import HeldInputLedger
from scripts.state_guard import StateGuard
from scripts.win32_core import (
    check_uipi_access,
    close_window_safe,
    enable_dpi_awareness,
    find_windows,
    get_desktop_environment,
    get_foreground_window,
    get_integrity_tag,
    get_process_integrity_level,
    get_state_dir,
    get_window_info,
)

try:
    from scripts.display_mapper import list_monitors, norm_to_physical
except ImportError:
    list_monitors = None  # type: ignore[assignment]
    norm_to_physical = None  # type: ignore[assignment]

try:
    from scripts.engines import tier1_browser
except ImportError:
    tier1_browser = None  # type: ignore[assignment]

try:
    from scripts.overlay_hud import (
        get_hud_info_path,
        read_hud_info,
        send_hud_event,
        start_hud_process,
        stop_hud_process,
    )
except ImportError:
    get_hud_info_path = None  # type: ignore[assignment]
    read_hud_info = None  # type: ignore[assignment]
    send_hud_event = None  # type: ignore[assignment]
    start_hud_process = None  # type: ignore[assignment]
    stop_hud_process = None  # type: ignore[assignment]

_REQUEST_CONTROL_KEYS = frozenset(
    {
        "request_id",
        "policy",
        "approve_tools",
        "idempotency_key",
        "state_id",
        "include_cursor",
        "debug",
        "compact",
    }
)

_BATCH_EARLY_STOP_CODES = frozenset(
    {
        "POLICY_DENIED",
        "HUMAN_HANDOFF_REQUIRED",
        "ELEVATION_REQUIRED",
        "STALE_STATE",
        "PROCESS_GENERATION_MISMATCH",
        "UNCERTAIN_ACTION",
        "USER_INTERRUPT",
    }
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


def _browser_unavailable_error() -> dict[str, Any]:
    return {
        "ok": False,
        "code": "CDP_ERROR",
        "tier": "tier1_browser",
        "error": "Browser CDP engine is unavailable in this environment.",
    }


def _safe_list_monitors() -> list[dict[str, Any]]:
    if list_monitors is None:
        return []
    return list_monitors()


def _normalize_integrity_tag(tag: str | None) -> str:
    raw = str(tag if tag is not None else get_integrity_tag()).strip().lower()
    return "high" if raw == "high" else "medium"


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
    """5-Stage Smart Telemetry Router coordinating Tiers 1, 2, 2.5, 3, 4, and 5."""

    def __init__(
        self,
        *,
        integrity_tag: str | None = None,
        state_dir: str | Path | None = None,
    ) -> None:
        self.integrity_tag = _normalize_integrity_tag(integrity_tag)
        self.state_dir = Path(state_dir) if state_dir is not None else get_state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cache = RouteCache()
        self.state_guard = StateGuard()
        self.held_input_ledger = HeldInputLedger(
            default_release_fn=tier4_lowlevel.release_input_item
        )
        self.audit_store = AuditStore(get_audit_db_path(self.state_dir, self.integrity_tag))
        self.context_archive = ContextArchive(self.state_dir, self.integrity_tag)
        self.idempotency_store = IdempotencyStore(
            self.state_dir / f"idempotency_{self.integrity_tag}.db"
        )
        self.terminal_mgr = tier5_terminal.TerminalManager()
        self._req_ctx = threading.local()
        self._hud_lock = threading.RLock()
        self._hud_cache_path: str | None = None
        self._hud_cache_mtime_ns: int | None = None
        self._hud_cache_info: dict[str, Any] | None = None

    def _current_input_owner(self) -> tuple[HeldInputLedger | None, str | None]:
        owner = getattr(self._req_ctx, "owner", None)
        if owner:
            return self.held_input_ledger, str(owner)
        return None, None

    def close(self) -> None:
        try:
            tier25_ocr.get_ocr_worker().close()
        except Exception:
            pass
        try:
            if tier1_browser is not None:
                close_pool = getattr(tier1_browser, "close_cdp_pool", None)
                if callable(close_pool):
                    close_pool()
        except Exception:
            pass

    def shutdown(self) -> dict[str, Any]:
        """Release held inputs, terminate background terminal ops, and close all v3 stores."""
        errors: list[str] = []
        held_result: dict[str, Any] = {"ok": True, "released": [], "unconfirmed": []}
        term_result: dict[str, Any] = {"ok": True}

        try:
            held_result = self.held_input_ledger.release_all(tier4_lowlevel.release_input_item)
        except Exception as exc:
            errors.append(f"held_input_ledger: {exc}")

        try:
            term_result = self.terminal_mgr.shutdown()
        except Exception as exc:
            errors.append(f"terminal_mgr: {exc}")

        try:
            self.close()
        except Exception as exc:
            errors.append(f"close: {exc}")

        for name, store in (
            ("audit_store", self.audit_store),
            ("idempotency_store", self.idempotency_store),
            ("context_archive", self.context_archive),
        ):
            try:
                store.close()
            except Exception as exc:
                errors.append(f"{name}: {exc}")

        return {
            "ok": len(errors) == 0,
            "held_inputs": held_result,
            "terminal": term_result,
            "errors": errors,
        }

    def _invalidate_hud_cache(self) -> None:
        with self._hud_lock:
            self._hud_cache_mtime_ns = None
            self._hud_cache_info = None

    def _get_hud_info_cached(self) -> dict[str, Any] | None:
        """Read hud.json cached by file mtime so hot-path actions avoid repeated disk JSON parses."""
        if get_hud_info_path is None or read_hud_info is None:
            return None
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
        if send_hud_event is None or start_hud_process is None:
            return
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
        monitors = _safe_list_monitors()
        if tier1_browser is not None:
            browsers = tier1_browser.discover_browsers()
            cdp = tier1_browser.find_cdp_endpoint(
                cdp_port=req.get("cdp_port"),
                cdp_url=req.get("cdp_url"),
            )
            pool_stats = tier1_browser.CDP_POOL.stats() if hasattr(tier1_browser, "CDP_POOL") else {}
        else:
            browsers = []
            cdp = None
            pool_stats = {}
        uia_ok = tier2_uia.check_uia_available()
        try:
            ocr_info = tier25_ocr.get_ocr_worker().get_info()
        except Exception as exc:
            ocr_info = {"ok": False, "code": "OCR_UNAVAILABLE", "error": str(exc)}
        rid, integrity = get_process_integrity_level(None)
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "integrity_tag": self.integrity_tag,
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
            "held_inputs": self.held_input_ledger.snapshot(),
            "audit_stats": self.audit_store.stats(),
            "state_guard_stats": self.state_guard.stats(),
            "active_operations": self.terminal_mgr.op_list(),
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
                if tier1_browser is None:
                    return _browser_unavailable_error()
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
            if tier1_browser is not None and tier1_browser.resolve_dom_ref(str(ref)) is not None:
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
            if tier1_browser is None:
                if selector and not text:
                    return _browser_unavailable_error()
            else:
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
        ledger, owner = self._current_input_owner()

        if ref:
            if _is_browser_ref(ref):
                if tier1_browser is None:
                    return _browser_unavailable_error()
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
                    res_clip = _call_with_supported_kwargs(
                        tier4_lowlevel.atomic_clipboard_paste,
                        text,
                        target_hwnd=ref_hwnd,
                        press_enter=enter,
                        ledger=ledger,
                        owner=owner,
                    )
                    res_clip["ref"] = str(ref)
                    return res_clip
                res_u = _call_with_supported_kwargs(
                    tier4_lowlevel.send_unicode_text,
                    text,
                    human=human,
                    target_hwnd=ref_hwnd,
                    press_enter=enter,
                    ledger=ledger,
                    owner=owner,
                )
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

        if selector and tier1_browser is not None and (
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
            res_clip = _call_with_supported_kwargs(
                tier4_lowlevel.atomic_clipboard_paste,
                text,
                target_hwnd=hwnd,
                press_enter=enter,
                ledger=ledger,
                owner=owner,
            )
            if res_clip.get("ok") or res_clip.get("code") == "ELEVATION_REQUIRED":
                self._hud(debug, {"tier": "TIER 4: ATOMIC CLIPBOARD"})
                return res_clip

        res_u = _call_with_supported_kwargs(
            tier4_lowlevel.send_unicode_text,
            text,
            human=human,
            target_hwnd=hwnd,
            press_enter=enter,
            ledger=ledger,
            owner=owner,
        )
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
        ledger, owner = self._current_input_owner()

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
                _call_with_supported_kwargs(
                    tier4_lowlevel.send_hotkey, "ctrl+a", force=True, target_hwnd=ref_hwnd, ledger=ledger, owner=owner
                )
                _call_with_supported_kwargs(
                    tier4_lowlevel.send_hotkey, "backspace", force=True, target_hwnd=ref_hwnd, ledger=ledger, owner=owner
                )
            res = _call_with_supported_kwargs(
                tier4_lowlevel.atomic_clipboard_paste,
                text,
                target_hwnd=ref_hwnd,
                press_enter=enter,
                ledger=ledger,
                owner=owner,
            )
            res["ref"] = str(ref)
            res["cleared"] = clear
            return res

        if tier1_browser is None:
            return _browser_unavailable_error()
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
            if tier1_browser is None:
                return _browser_unavailable_error()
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
            if norm_to_physical is None:
                return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}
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
        if tier1_browser is None:
            return _browser_unavailable_error()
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
        ledger, owner = self._current_input_owner()

        win = self._resolve_target(title)
        wclass = classify_window(win)
        hwnd = int(win.get("hwnd", 0))

        if tier1_browser is not None and (wclass == "BROWSER" or cdp_port is not None or cdp_url is not None):
            res1 = tier1_browser.press_key(key, cdp_port=cdp_port, cdp_url=cdp_url)
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": f"TIER 1: CDP PRESS ({key})"})
                return res1

        res4 = _call_with_supported_kwargs(
            tier4_lowlevel.send_hotkey,
            key,
            force=bool(args.get("force", False)),
            target_hwnd=hwnd,
            ledger=ledger,
            owner=owner,
        )
        if res4.get("ok"):
            self._hud(debug, {"tier": f"TIER 4: PRESS ({key})"})
        return res4

    def tabs_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        if tier1_browser is None:
            return _browser_unavailable_error()
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")
        if args.get("new") is not None:
            return tier1_browser.new_tab(
                url=str(args.get("new") or "about:blank"),
                cdp_port=cdp_port,
                cdp_url=cdp_url,
                browser_context_id=args.get("browser_context_id") or args.get("context_id"),
            )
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
            if tier1_browser is None:
                return _browser_unavailable_error()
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
        if tier1_browser is not None and x is None and y is None and (classify_window(win) == "BROWSER" or cdp_port is not None or cdp_url is not None):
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
            if norm_to_physical is None:
                return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}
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
            if tier1_browser is None:
                if selector or _is_browser_ref(ref):
                    return _browser_unavailable_error()
            else:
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
        try:
            from scripts.display_mapper import get_monitor
        except ImportError:
            return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}

        try:
            if title and hwnd:
                l, t, r, b = win["rect"]
                img = tier3_vision.capture_region_pil(l, t, max(1, r - l), max(1, b - t))
            else:
                mon = get_monitor(monitor, _safe_list_monitors())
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

    def batch(
        self,
        args: dict[str, Any],
        debug: bool = False,
        *,
        policy: str = "auto",
        approve_tools: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        steps = args.get("steps") or []
        stop_on_error = not bool(args.get("continue_on_error", False))
        default_cdp_port = args.get("cdp_port")
        default_cdp_url = args.get("cdp_url")
        ledger, owner = self._current_input_owner()
        results: list[dict[str, Any]] = []

        for idx, raw_step in enumerate(steps):
            step = dict(raw_step) if isinstance(raw_step, dict) else {}
            if default_cdp_port is not None and "cdp_port" not in step:
                step["cdp_port"] = default_cdp_port
            if default_cdp_url is not None and "cdp_url" not in step:
                step["cdp_url"] = default_cdp_url

            action = str(step.get("action", "")).lower()
            if action in ("sleep", "wait", "wait_window", "wait_text", "wait_selector", "wait_url"):
                policy_cmd = "wait"
                policy_step = step
            elif action == "open":
                policy_cmd = "open_browser"
                policy_step = step
            elif action in ("new_tab", "switch_tab", "close_tab"):
                policy_cmd = "tabs"
                policy_step = {**step, "action": action}
            else:
                policy_cmd = action
                policy_step = step

            denied = check_policy(
                policy_cmd,
                policy_step,
                policy=policy,
                approve_tools=approve_tools,
                request_id=request_id,
            )
            if denied is not None:
                err_info = denied.get("error") or {}
                res: dict[str, Any] = {
                    "ok": False,
                    "code": err_info.get("code", "POLICY_DENIED"),
                    "error": err_info.get("message", "Denied by policy."),
                    "details": err_info.get("details", {}),
                }
            elif action in ("click", "double_click", "right_click"):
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
                res = _call_with_supported_kwargs(
                    tier4_lowlevel.send_hotkey,
                    str(step.get("keys", "")),
                    force=bool(step.get("force", False)),
                    ledger=ledger,
                    owner=owner,
                )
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
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.navigate(
                        url=str(step.get("url", "")),
                        wait_until=str(step.get("wait_until", "load")),
                        timeout_ms=int(step.get("timeout_ms", 10000)),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                )
            elif action == "back":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.back(cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
                )
            elif action == "forward":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.forward(cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
                )
            elif action == "reload":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.reload(
                        ignore_cache=bool(step.get("ignore_cache", False)),
                        wait_until=str(step.get("wait_until", "load")),
                        timeout_ms=int(step.get("timeout_ms", 10000)),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                )
            elif action == "tabs":
                res = self.tabs_cmd(step)
            elif action == "new_tab":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.new_tab(
                        url=str(step.get("url", "about:blank")),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                        browser_context_id=step.get("browser_context_id") or step.get("context_id"),
                    )
                )
            elif action == "switch_tab":
                target = step.get("target") if step.get("target") is not None else step.get("switch", 0)
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.switch_tab(target, cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
                )
            elif action == "close_tab":
                target = step.get("target") if step.get("target") is not None else step.get("close")
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.close_tab(target, cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
                )
            elif action == "eval":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.eval_js(
                        expression=str(step.get("expr") or step.get("expression") or ""),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                )
            elif action == "browser_screenshot":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.screenshot_browser(
                        out_path=step.get("out"),
                        full_page=bool(step.get("full_page", False)),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                )
            elif action == "uia_action":
                res = self.uia_action_cmd(step)
            elif action == "sleep":
                ms = float(step.get("ms", 100))
                time.sleep(ms / 1000.0)
                res = {"ok": True, "action": "sleep", "ms": ms}
            elif action == "wait_selector":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.wait_for(
                        selector=step.get("selector"),
                        timeout_ms=int(step.get("timeout_ms", 5000)),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
                )
            elif action == "wait_url":
                res = (
                    _browser_unavailable_error()
                    if tier1_browser is None
                    else tier1_browser.wait_for(
                        url_contains=step.get("url") or step.get("url_contains"),
                        timeout_ms=int(step.get("timeout_ms", 5000)),
                        cdp_port=step.get("cdp_port"),
                        cdp_url=step.get("cdp_url"),
                    )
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
                if tier1_browser is not None and (step.get("cdp_port") is not None or step.get("cdp_url") is not None):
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
            code = str(res.get("code") or "")
            if not res.get("ok") and (stop_on_error or code in _BATCH_EARLY_STOP_CODES):
                return {
                    "ok": False,
                    "code": code or "BATCH_STEP_FAILED",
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

    def _finalize_snapshot(
        self,
        res: dict[str, Any],
        surface: str,
        *,
        win: dict[str, Any] | None = None,
        cdp_port: int | None = None,
        cdp_url: str | None = None,
    ) -> dict[str, Any]:
        if not res.get("ok"):
            return res
        w = win or {}
        hwnd = res.get("hwnd") if res.get("hwnd") is not None else w.get("hwnd")
        hwnd_val = int(hwnd) if hwnd else None
        pid = res.get("pid") if res.get("pid") is not None else w.get("pid")
        pid_val = int(pid) if pid else None
        proc_gen = res.get("process_generation") or w.get("process_generation")
        url = res.get("url")
        screen_hash = res.get("screen_hash")
        meta: dict[str, Any] = {}
        if res.get("nav_generation") is not None:
            meta["nav_generation"] = res["nav_generation"]
        if res.get("target_id") is not None:
            meta["target_id"] = res["target_id"]
        if res.get("ws_url") or cdp_url:
            meta["ws_url"] = res.get("ws_url") or cdp_url
        if cdp_port is not None:
            meta["cdp_port"] = cdp_port

        rec = self.state_guard.issue(
            surface,
            window_hwnd=hwnd_val,
            pid=pid_val,
            process_generation=str(proc_gen) if proc_gen is not None else None,
            url=str(url) if url is not None else None,
            screen_hash=str(screen_hash) if screen_hash is not None else None,
            meta=meta,
        )
        for el in res.get("elements") or []:
            if isinstance(el, dict) and el.get("ref"):
                self.state_guard.bind_ref(str(el["ref"]), rec.state_id)

        out = dict(res)
        out["state_id"] = rec.state_id
        if rec.process_generation is not None:
            out["process_generation"] = rec.process_generation
        if rec.screen_hash is not None:
            out["screen_hash"] = rec.screen_hash
        return out

    def snapshot(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        mode = str(args.get("mode", "vision")).lower()
        monitor = int(args.get("monitor", 0))
        window_title = args.get("window")
        grid = not bool(args.get("no_grid", False))
        out_path = args.get("out")
        save_raw = bool(args.get("save_raw", False))
        include_cursor = bool(args.get("include_cursor", False))
        max_elements = int(args.get("max_elements", 150))
        max_depth = int(args.get("max_depth", 8))
        interactive_only = bool(args.get("interactive_only", True))
        cdp_port = args.get("cdp_port")
        cdp_url = args.get("cdp_url")

        if mode == "dom":
            if tier1_browser is None:
                return _browser_unavailable_error()
            res = tier1_browser.snapshot_dom(
                max_elements=max_elements,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: DOM SNAPSHOT ({res.get('count', 0)})"})
                return self._finalize_snapshot(res, "dom", cdp_port=cdp_port, cdp_url=cdp_url)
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
                return self._finalize_snapshot(res, "uia", win=win)
            return res

        if mode == "auto":
            win = self._resolve_target(window_title)
            hwnd = int(win.get("hwnd") or 0) or None
            wclass = classify_window(win)

            # Fast path: BROWSER + reachable CDP -> Tier 1 DOM snapshot (~10ms vs 530ms UIA!)
            if tier1_browser is not None and (wclass == "BROWSER" or cdp_port is not None or cdp_url is not None):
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
                        return self._finalize_snapshot(dom_res, "dom", cdp_port=cdp_port, cdp_url=cdp_url)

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
                    return self._finalize_snapshot(tree_res, "uia", win=win)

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
                    return self._finalize_snapshot(tree_res, "uia", win=win)

        res = _call_with_supported_kwargs(
            tier3_vision.snapshot,
            monitor_index=monitor,
            window_title=window_title,
            grid=grid,
            out_path=out_path,
            save_raw=save_raw,
            include_cursor=include_cursor,
        )
        if res.get("ok"):
            self._hud(debug, {"tier": f"TIER 3: SNAPSHOT | {res.get('elapsed_ms', 0)}ms"})
            vis_win = self._resolve_target(window_title) if window_title else None
            return self._finalize_snapshot(res, "vision", win=vis_win)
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
        extra = shlex.split(str(args.get("args", "")), posix=(os.name != "nt")) if args.get("args") else []
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = 0x00000200
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen([target, *extra], **popen_kwargs)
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
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.wait_for(
                selector=selector_q,
                text=text_q,
                url_contains=url_q,
                timeout_ms=timeout_ms,
                cdp_port=cdp_port,
                cdp_url=cdp_url,
            )

        if text_q and not window_q and tier1_browser is not None and (cdp_port is not None or cdp_url is not None):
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

    def uia_action_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        ref = str(args.get("ref") or "").strip()
        operation = str(args.get("operation") or args.get("op") or "").strip()
        if not ref:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --ref for uia_action."}
        if not operation:
            return {"ok": False, "code": "INVALID_ACTION", "error": "Provide --op / operation for uia_action."}
        ref_rec = self.state_guard.get_ref_state(ref)
        expected_gen = ref_rec.process_generation if ref_rec is not None else None
        return tier2_uia.execute_uia_pattern(
            ref,
            operation,
            value=args.get("value"),
            title=args.get("title"),
            hwnd=args.get("hwnd"),
            expected_process_generation=expected_gen,
        )

    def downloads_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        if tier1_browser is None:
            return _browser_unavailable_error()
        action = str(args.get("action") or "list").strip().lower()
        try:
            pool = getattr(tier1_browser, "CDP_POOL", None)
            if pool is not None and hasattr(pool, "pump_events"):
                pool.pump_events(timeout=0.005, max_events=64)
        except Exception:
            pass
        if action == "list":
            return tier1_browser.list_downloads()
        if action == "status":
            return tier1_browser.download_status(guid=args.get("guid"))
        if action == "progress":
            return tier1_browser.download_progress(guid=args.get("guid"))
        if action == "set_dir":
            target_dir = args.get("download_dir") or args.get("dir")
            if not target_dir:
                return {"ok": False, "code": "INVALID_PATH", "error": "Provide --dir / download_dir for downloads set_dir."}
            return tier1_browser.set_download_dir(
                str(target_dir),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown downloads action: '{action}'"}

    def context_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        if tier1_browser is None:
            return _browser_unavailable_error()
        action = str(args.get("action") or "list").strip().lower()
        if action == "create":
            return tier1_browser.create_browser_context(
                dispose_on_detach=bool(args.get("dispose_on_detach", False)),
                proxy_server=args.get("proxy") or args.get("proxy_server"),
                url=args.get("url"),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if action == "list":
            return tier1_browser.list_browser_contexts(
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if action == "close":
            ctx_id = str(args.get("context_id") or "").strip()
            if not ctx_id:
                return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --context-id for context close."}
            return tier1_browser.close_browser_context(
                ctx_id,
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown context action: '{action}'"}

    def cdp_clipboard_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        if tier1_browser is None:
            return _browser_unavailable_error()
        action = str(args.get("action") or "get").strip().lower()
        if action == "get":
            return tier1_browser.cdp_clipboard_get(
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if action == "set":
            return tier1_browser.cdp_clipboard_set(
                str(args.get("text", "")),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown cdp_clipboard action: '{action}'"}

    def terminal_run_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "run").strip().lower()
        if action == "status":
            return self.op_status_cmd(args)
        if action == "list":
            return self.terminal_mgr.op_list()
        if action == "cancel":
            return self.op_cancel_cmd(args)
        if action != "run":
            return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown terminal_run action: '{action}'"}
        command = args.get("command")
        if command is None or (isinstance(command, str) and not command.strip()):
            return {"ok": False, "code": "INVALID_ACTION", "error": "Provide --command for terminal_run."}
        return self.terminal_mgr.run_command(
            command,
            cwd=args.get("cwd"),
            env=args.get("env"),
            shell=bool(args.get("shell", False)),
            timeout_s=args.get("timeout_s"),
            background=bool(args.get("background", False)),
        )

    def op_status_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        op_id = str(args.get("operation_id") or "").strip()
        if not op_id:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --operation-id."}
        return self.terminal_mgr.op_status(
            op_id,
            offset=int(args.get("offset", 0)),
            limit=int(args.get("limit", 6000)),
        )

    def op_cancel_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        op_id = str(args.get("operation_id") or "").strip()
        if not op_id:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --operation-id."}
        return self.terminal_mgr.op_cancel(op_id)

    def compact_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        max_events = max(1, int(args.get("max_events", 200)))
        ev_list = args.get("events")
        if ev_list is None:
            collected: list[dict[str, Any]] = []
            after_seq = 0
            while True:
                page = self.audit_store.events(after_seq=after_seq, limit=500)
                items = page.get("items") or []
                collected.extend(items)
                if not page.get("has_more") or not items:
                    break
                after_seq = int(page["next_after"])
            ev_list = collected[-max_events:]
        try:
            res = self.context_archive.build_handoff(
                ev_list,
                objective=str(args.get("objective") or ""),
                summary_file=args.get("summary_file"),
                max_events=max_events,
            )
            return {"ok": True, **res}
        except ValueError as exc:
            msg = str(exc)
            code = msg if msg in ("PATH_TRAVERSAL_BLOCKED", "SYMLINK_BLOCKED") else "INVALID_PATH"
            return {"ok": False, "code": code, "error": msg}
        except FileNotFoundError as exc:
            return {"ok": False, "code": "FILE_NOT_FOUND", "error": str(exc)}
        except OSError as exc:
            return {"ok": False, "code": "INVALID_PATH", "error": str(exc)}

    def recall_context_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        archive_id = str(args.get("archive_id") or "").strip()
        if not archive_id:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --archive-id."}
        try:
            res = self.context_archive.recall(
                archive_id,
                offset=int(args.get("offset", 0)),
                limit=int(args.get("limit", 6000)),
            )
            return {"ok": True, **res}
        except (KeyError, FileNotFoundError) as exc:
            return {"ok": False, "code": "ARCHIVE_NOT_FOUND", "error": str(exc)}
        except ValueError as exc:
            msg = str(exc)
            if "NOT_FOUND" in msg or "Unknown archive" in msg:
                return {"ok": False, "code": "ARCHIVE_NOT_FOUND", "error": msg}
            code = msg if msg in ("PATH_TRAVERSAL_BLOCKED", "SYMLINK_BLOCKED") else "INVALID_PATH"
            return {"ok": False, "code": code, "error": msg}

    def _probe_live_state(
        self,
        surface: str,
        *,
        rec: Any = None,
        ref: str | None = None,
        title: str | None = None,
        hwnd: int | None = None,
        cdp_port: int | None = None,
        cdp_url: str | None = None,
    ) -> dict[str, Any]:
        probe: dict[str, Any] = {}
        if surface == "dom":
            dom_entry = None
            if ref and tier1_browser is not None:
                dom_entry = tier1_browser.resolve_dom_ref(str(ref))
            meta = getattr(rec, "meta", None) or {}
            nav_key = (
                (dom_entry.get("target_id") if dom_entry else None)
                or (dom_entry.get("ws_url") if dom_entry else None)
                or meta.get("target_id")
                or meta.get("ws_url")
                or cdp_url
                or None
            )
            if tier1_browser is not None:
                get_gen = getattr(tier1_browser, "get_nav_generation", None)
                if callable(get_gen):
                    cur_nav = int(get_gen(nav_key))
                    if cur_nav > 0:
                        probe["current_nav_generation"] = cur_nav
            if dom_entry and dom_entry.get("url"):
                probe["current_url"] = str(dom_entry["url"])
            return probe

        target_hwnd = hwnd or (getattr(rec, "window_hwnd", None) if rec is not None else None)
        if target_hwnd:
            try:
                win = get_window_info(int(target_hwnd))
            except Exception:
                win = {}
        elif title or surface != "vision":
            try:
                win = self._resolve_target(title)
            except Exception:
                win = {}
        else:
            try:
                fg = get_foreground_window()
                win = get_window_info(fg) if fg else {}
            except Exception:
                win = {}

        if win.get("hwnd"):
            probe["current_hwnd"] = int(win["hwnd"])
        if win.get("pid"):
            probe["current_pid"] = int(win["pid"])
        if win.get("process_generation"):
            probe["current_process_generation"] = str(win["process_generation"])

        if surface == "vision" and rec is not None and getattr(rec, "screen_hash", None):
            try:
                img, _, _ = tier3_vision.capture_monitor_pil(0)
                probe["current_screen_hash"] = tier3_vision.compute_screen_hash(img)
            except Exception:
                pass
        return probe

    def _verify_state_record(
        self,
        state_id: str,
        rec: Any,
        req_id: str,
        cmd_args: dict[str, Any],
        *,
        ref: str | None = None,
    ) -> dict[str, Any] | None:
        probe = self._probe_live_state(
            rec.surface,
            rec=rec,
            ref=ref,
            title=cmd_args.get("title"),
            hwnd=cmd_args.get("hwnd"),
            cdp_port=cmd_args.get("cdp_port"),
            cdp_url=cmd_args.get("cdp_url"),
        )
        expected_nav = (rec.meta or {}).get("nav_generation")
        current_nav = probe.get("current_nav_generation")
        if expected_nav is not None and current_nav is not None and int(current_nav) != int(expected_nav):
            return err_envelope(
                "STALE_STATE",
                f"DOM navigation generation changed for state '{state_id}' (expected {expected_nav}, got {current_nav}).",
                request_id=req_id,
                details={
                    "state_id": state_id,
                    "surface": rec.surface,
                    "ref": ref,
                    "expected_nav_generation": expected_nav,
                    "current_nav_generation": current_nav,
                },
            )
        ok, verify_err = self.state_guard.verify(
            state_id,
            current_hwnd=probe.get("current_hwnd"),
            current_pid=probe.get("current_pid"),
            current_process_generation=probe.get("current_process_generation"),
            current_url=probe.get("current_url"),
            current_screen_hash=probe.get("current_screen_hash"),
            request_id=req_id,
        )
        return None if ok else verify_err

    def _check_raw_coord_warning(self, cmd_args: dict[str, Any]) -> dict[str, Any] | None:
        probe = self._probe_live_state(
            "vision",
            title=cmd_args.get("title"),
            hwnd=cmd_args.get("hwnd"),
        )
        if "current_screen_hash" not in probe:
            try:
                stats = self.state_guard.stats()
                if (stats.get("by_surface") or {}).get("vision", 0) > 0:
                    img, _, _ = tier3_vision.capture_monitor_pil(int(cmd_args.get("monitor", 0)))
                    probe["current_screen_hash"] = tier3_vision.compute_screen_hash(img)
            except Exception:
                pass
        return self.state_guard.check_raw_coord_warning(
            "vision",
            current_screen_hash=probe.get("current_screen_hash"),
            current_hwnd=probe.get("current_hwnd"),
            current_process_generation=probe.get("current_process_generation"),
        )

    def _audit_envelope(
        self,
        *,
        req_id: str,
        cmd: str,
        risk: str,
        policy: str,
        state_id: str | None,
        idempotency_key: str | None,
        args: dict[str, Any],
        elapsed_ms: float,
        envelope: dict[str, Any],
        replayed: bool = False,
    ) -> None:
        try:
            ok = bool(envelope.get("ok", False))
            if ok:
                data = envelope.get("data") or {}
                tier = str(data.get("tier") or "")
                eff_state_id = data.get("state_id") or state_id
                summary: dict[str, Any] = {
                    "ok": True,
                    "tier": tier,
                    "code": None,
                }
                if replayed:
                    summary["replayed"] = True
                for key in ("count", "steps_executed", "operation_id", "archive_id", "state_id", "status"):
                    if key in data:
                        summary[key] = data[key]
                artifacts = {
                    k: data[k]
                    for k in ("image_path", "raw_image_path", "path", "target_path")
                    if data.get(k)
                } or None
                self.audit_store.record(
                    request_id=req_id,
                    cmd=cmd,
                    tier=tier,
                    risk=risk,
                    ok=True,
                    error_code=None,
                    retryable=False,
                    uncertain=False,
                    elapsed_ms=elapsed_ms,
                    state_id=str(eff_state_id) if eff_state_id else None,
                    policy=policy,
                    idempotency_key=idempotency_key,
                    args=args,
                    summary=summary,
                    artifacts=artifacts,
                )
            else:
                err = envelope.get("error") or {}
                details = err.get("details") or {}
                tier = str(details.get("tier") or "")
                summary = {
                    "ok": False,
                    "code": err.get("code"),
                    "message": err.get("message"),
                }
                if replayed:
                    summary["replayed"] = True
                self.audit_store.record(
                    request_id=req_id,
                    cmd=cmd,
                    tier=tier,
                    risk=risk,
                    ok=False,
                    error_code=str(err.get("code") or "INTERNAL_ERROR"),
                    retryable=bool(err.get("retryable", False)),
                    uncertain=bool(err.get("uncertain", False)),
                    elapsed_ms=elapsed_ms,
                    state_id=state_id,
                    policy=policy,
                    idempotency_key=idempotency_key,
                    args=args,
                    summary=summary,
                )
        except Exception:
            pass

    def _run_command_inner(
        self,
        cmd: str,
        args: dict[str, Any],
        *,
        debug: bool,
        policy: str,
        approve_tools: bool,
        req_id: str,
        include_cursor: bool,
    ) -> dict[str, Any]:
        if cmd == "doctor":
            return self.doctor(args)
        if cmd == "snapshot":
            snap_args = dict(args)
            if include_cursor:
                snap_args["include_cursor"] = True
            return self.snapshot(snap_args, debug=debug)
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
            ledger, owner = self._current_input_owner()
            win = self._resolve_target(args.get("title")) if args.get("title") else {"hwnd": 0}
            res = _call_with_supported_kwargs(
                tier4_lowlevel.send_hotkey,
                str(args.get("keys", "")),
                force=bool(args.get("force", False)),
                target_hwnd=int(win.get("hwnd", 0)),
                ledger=ledger,
                owner=owner,
            )
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 4: HOTKEY ({args.get('keys', '')})"})
            return res
        if cmd == "scroll":
            return self.scroll(args, debug=debug)
        if cmd == "extract":
            return self.extract(args, debug=debug)
        if cmd == "uia_action":
            return self.uia_action_cmd(args)
        if cmd == "open_browser":
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.open_browser(
                url=str(args.get("url", "about:blank")),
                browser=str(args.get("browser", "auto")),
                port=int(args.get("port") or args.get("cdp_port") or 9222),
                headless=bool(args.get("headless", False)),
            )
        if cmd == "navigate":
            if tier1_browser is None:
                return _browser_unavailable_error()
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
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.back(cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "forward":
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.forward(cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "reload":
            if tier1_browser is None:
                return _browser_unavailable_error()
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
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.new_tab(
                url=str(args.get("url", "about:blank")),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
                browser_context_id=args.get("browser_context_id") or args.get("context_id"),
            )
        if cmd == "switch_tab":
            if tier1_browser is None:
                return _browser_unavailable_error()
            target = args.get("target") if args.get("target") is not None else args.get("switch", 0)
            return tier1_browser.switch_tab(target, cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "close_tab":
            if tier1_browser is None:
                return _browser_unavailable_error()
            target = args.get("target") if args.get("target") is not None else args.get("close")
            return tier1_browser.close_tab(target, cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if cmd == "downloads":
            return self.downloads_cmd(args)
        if cmd == "context":
            return self.context_cmd(args)
        if cmd == "cdp_clipboard":
            return self.cdp_clipboard_cmd(args)
        if cmd == "eval":
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.eval_js(
                expression=str(args.get("expr") or args.get("expression") or ""),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "browser_screenshot":
            if tier1_browser is None:
                return _browser_unavailable_error()
            return tier1_browser.screenshot_browser(
                out_path=args.get("out"),
                full_page=bool(args.get("full_page", False)),
                cdp_port=args.get("cdp_port"),
                cdp_url=args.get("cdp_url"),
            )
        if cmd == "terminal_run":
            return self.terminal_run_cmd(args)
        if cmd == "op_status":
            return self.op_status_cmd(args)
        if cmd == "op_list":
            return self.terminal_mgr.op_list()
        if cmd == "op_cancel":
            return self.op_cancel_cmd(args)
        if cmd == "file_read":
            return tier5_terminal.file_read(
                str(args.get("path") or ""),
                base_dir=args.get("base_dir"),
                offset=int(args.get("offset", 0)),
                limit=int(args.get("limit", 65536)),
                encoding=str(args.get("encoding") or "utf-8"),
            )
        if cmd == "file_write":
            return tier5_terminal.file_write(
                str(args.get("path") or ""),
                str(args.get("content", "")),
                base_dir=args.get("base_dir"),
                overwrite=bool(args.get("overwrite", False)),
                mkdirs=bool(args.get("mkdirs", False)),
                encoding=str(args.get("encoding") or "utf-8"),
            )
        if cmd == "file_copy":
            return tier5_terminal.file_copy(
                str(args.get("src") or ""),
                str(args.get("dst") or ""),
                base_dir=args.get("base_dir"),
                overwrite=bool(args.get("overwrite", False)),
            )
        if cmd == "file_move":
            return tier5_terminal.file_move(
                str(args.get("src") or ""),
                str(args.get("dst") or ""),
                base_dir=args.get("base_dir"),
                overwrite=bool(args.get("overwrite", False)),
            )
        if cmd == "file_list":
            return tier5_terminal.file_list(
                str(args.get("path") or "."),
                base_dir=args.get("base_dir"),
                max_entries=int(args.get("max_entries", 200)),
            )
        if cmd == "events":
            res = self.audit_store.events(
                after_seq=int(args.get("after_seq", 0)),
                limit=int(args.get("limit", 100)),
                cmd=args.get("cmd"),
                ok=args.get("ok"),
                request_id=args.get("filter_request_id"),
            )
            return {"ok": True, **res}
        if cmd == "trace":
            target_rid = str(args.get("target_request_id") or "").strip()
            if not target_rid:
                return {"ok": False, "code": "MISSING_TARGET", "error": "Provide target_request_id for trace."}
            return ok_envelope(self.audit_store.trace(target_rid), request_id=req_id)
        if cmd == "stats":
            return {"ok": True, **self.audit_store.stats()}
        if cmd == "recall_context":
            return self.recall_context_cmd(args)
        if cmd == "list_archives":
            items = self.context_archive.list_archives()
            return {"ok": True, "archives": items, "count": len(items)}
        if cmd == "compact":
            return self.compact_cmd(args)
        if cmd == "batch":
            return self.batch(
                args,
                debug=debug,
                policy=policy,
                approve_tools=approve_tools,
                request_id=req_id,
            )
        if cmd == "hud":
            action = str(args.get("action", "status"))
            if action == "status":
                info = self._get_hud_info_cached()
                return {"ok": True, "running": bool(info), **(info or {})}
            if start_hud_process is None or stop_hud_process is None or send_hud_event is None:
                return {"ok": False, "code": "INTERNAL_ERROR", "error": "HUD module is unavailable in this environment."}
            if action == "on":
                res = start_hud_process()
                self._invalidate_hud_cache()
                return res
            if action == "off":
                res = stop_hud_process()
                self._invalidate_hud_cache()
                return res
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
            return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown hud action: '{action}'"}
        return {"ok": False, "code": "UNKNOWN_COMMAND", "error": f"Unknown command: '{cmd}'"}

    def execute(self, cmd: str, args: dict[str, Any] | None = None, debug: bool = False) -> dict[str, Any]:
        """Execute a command through the full Agent-Eye v3.0.0 safety, state, ledger, idempotency, and audit pipeline."""
        t0 = time.perf_counter()
        raw_args = dict(args or {})
        eff_cmd = str(cmd or "").strip()

        # Preserve query request_id for audit `events`/`trace` (MCP emits `request_id` as the filter/target)
        query_request_id: str | None = None
        if eff_cmd in ("events", "trace"):
            explicit_query_rid = raw_args.get("target_request_id") or raw_args.get("filter_request_id")
            if explicit_query_rid is not None:
                query_request_id = str(explicit_query_rid).strip() or None
                req_id = str(raw_args.get("request_id") or "").strip() or new_request_id()
            else:
                if raw_args.get("request_id") is not None:
                    query_request_id = str(raw_args.get("request_id")).strip() or None
                req_id = new_request_id()
        else:
            req_id = str(raw_args.get("request_id") or "").strip() or new_request_id()

        policy = str(raw_args.get("policy") or "auto").strip().lower()
        approve_tools = bool(raw_args.get("approve_tools", False))
        raw_idem = raw_args.get("idempotency_key")
        idempotency_key = str(raw_idem).strip() or None if raw_idem is not None else None
        raw_state_id = raw_args.get("state_id")
        state_id = str(raw_state_id).strip() or None if raw_state_id is not None else None
        include_cursor = bool(raw_args.get("include_cursor", False))
        eff_debug = bool(debug or raw_args.get("debug", False))

        cmd_args = {k: v for k, v in raw_args.items() if k not in _REQUEST_CONTROL_KEYS}
        if eff_cmd == "events" and query_request_id is not None:
            cmd_args["filter_request_id"] = query_request_id
        elif eff_cmd == "trace" and query_request_id is not None:
            cmd_args["target_request_id"] = query_request_id

        if eff_cmd == "double_click":
            eff_cmd = "click"
            cmd_args["clicks"] = 2
        elif eff_cmd == "right_click":
            eff_cmd = "click"
            cmd_args["button"] = "right"

        policy_cmd = eff_cmd
        if eff_cmd == "terminal_run":
            t_act = str(cmd_args.get("action") or "run").strip().lower()
            if t_act in ("status", "list", "cancel"):
                policy_cmd = f"op_{t_act}"

        risk = classify_action(policy_cmd, cmd_args)
        is_mutating = risk in (RISK_MUTATING, RISK_UNCERTAIN)

        # 2. Policy check BEFORE any side effect or idempotency reservation
        denied = check_policy(
            policy_cmd,
            cmd_args,
            policy=policy,
            approve_tools=approve_tools,
            request_id=req_id,
        )
        if denied is not None:
            self._audit_envelope(
                req_id=req_id,
                cmd=eff_cmd,
                risk=risk,
                policy=policy,
                state_id=state_id,
                idempotency_key=idempotency_key,
                args=cmd_args,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                envelope=denied,
            )
            return denied

        # 3. Idempotency check if idempotency_key provided
        reserved_idem = False
        if idempotency_key is not None:
            fp_args = dict(cmd_args)
            if state_id is not None:
                fp_args["state_id"] = state_id
            if eff_cmd == "snapshot" and include_cursor:
                fp_args["include_cursor"] = True
            fp = fingerprint_request(policy_cmd, fp_args)
            idem_status, stored = self.idempotency_store.reserve(idempotency_key, fp)
            if idem_status == "replay" and stored is not None:
                self._audit_envelope(
                    req_id=req_id,
                    cmd=eff_cmd,
                    risk=risk,
                    policy=policy,
                    state_id=state_id,
                    idempotency_key=idempotency_key,
                    args=cmd_args,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    envelope=stored,
                    replayed=True,
                )
                return stored
            if idem_status == "conflict" and stored is not None:
                conflict_env = dict(stored)
                conflict_env["request_id"] = req_id
                self._audit_envelope(
                    req_id=req_id,
                    cmd=eff_cmd,
                    risk=risk,
                    policy=policy,
                    state_id=state_id,
                    idempotency_key=idempotency_key,
                    args=cmd_args,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    envelope=conflict_env,
                )
                return conflict_env
            if idem_status == "in_progress":
                inprog_env = err_envelope(
                    "IDEMPOTENCY_IN_PROGRESS",
                    f"Request with idempotency key '{idempotency_key}' is currently in progress.",
                    request_id=req_id,
                    details={"idempotency_key": idempotency_key},
                )
                self._audit_envelope(
                    req_id=req_id,
                    cmd=eff_cmd,
                    risk=risk,
                    policy=policy,
                    state_id=state_id,
                    idempotency_key=idempotency_key,
                    args=cmd_args,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    envelope=inprog_env,
                )
                return inprog_env
            reserved_idem = True

        # 4. State integrity verification BEFORE any mutating side effect
        warnings_out: list[dict[str, Any]] = []
        state_err: dict[str, Any] | None = None
        if state_id is not None:
            rec = self.state_guard.get(state_id)
            if rec is None:
                _, state_err = self.state_guard.verify(state_id, request_id=req_id)
            else:
                state_err = self._verify_state_record(
                    state_id,
                    rec,
                    req_id,
                    cmd_args,
                    ref=str(cmd_args["ref"]) if cmd_args.get("ref") else None,
                )
        elif cmd_args.get("ref") and (is_mutating or eff_cmd == "uia_action"):
            ref_str = str(cmd_args["ref"])
            ref_rec = self.state_guard.get_ref_state(ref_str)
            if ref_rec is not None:
                state_err = self._verify_state_record(
                    ref_rec.state_id,
                    ref_rec,
                    req_id,
                    cmd_args,
                    ref=ref_str,
                )
        elif eff_cmd == "drag" or (
            eff_cmd == "click" and cmd_args.get("x") is not None and cmd_args.get("y") is not None
        ):
            sc_warn = self._check_raw_coord_warning(cmd_args)
            if sc_warn is not None:
                warnings_out.append(sc_warn)

        if state_err is not None:
            if reserved_idem and idempotency_key is not None:
                self.idempotency_store.fail_release(idempotency_key)
            self._audit_envelope(
                req_id=req_id,
                cmd=eff_cmd,
                risk=risk,
                policy=policy,
                state_id=state_id,
                idempotency_key=idempotency_key,
                args=cmd_args,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                envelope=state_err,
            )
            return state_err

        # 5. Execute inside HeldInputLedger guard so stuck keys/buttons release in LIFO order
        prev_owner = getattr(self._req_ctx, "owner", None)
        self._req_ctx.owner = req_id
        try:
            with self.held_input_ledger.guard_owner(req_id, tier4_lowlevel.release_input_item):
                raw_res = self._run_command_inner(
                    eff_cmd,
                    cmd_args,
                    debug=eff_debug,
                    policy=policy,
                    approve_tools=approve_tools,
                    req_id=req_id,
                    include_cursor=include_cursor,
                )
            envelope = normalize_to_v3(
                raw_res,
                request_id=req_id,
                warnings=warnings_out or None,
            )
        except KeyboardInterrupt:
            envelope = err_envelope(
                "USER_INTERRUPT",
                "Operation interrupted by user.",
                request_id=req_id,
                uncertain=is_mutating,
                warnings=warnings_out or None,
            )
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            is_interrupt = type(exc).__name__ == "UserInterrupt" or "USER_INTERRUPT" in msg
            envelope = err_envelope(
                "USER_INTERRUPT" if is_interrupt else "INTERNAL_ERROR",
                msg,
                request_id=req_id,
                uncertain=is_mutating,
                details={"exception_type": type(exc).__name__},
                warnings=warnings_out or None,
            )
        finally:
            self._req_ctx.owner = prev_owner

        # 6. Complete idempotency store (never fail_release on uncertain or post-execution results) & audit
        if reserved_idem and idempotency_key is not None:
            try:
                self.idempotency_store.complete(idempotency_key, envelope)
            except Exception:
                pass

        self._audit_envelope(
            req_id=req_id,
            cmd=eff_cmd,
            risk=risk,
            policy=policy,
            state_id=state_id,
            idempotency_key=idempotency_key,
            args=cmd_args,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            envelope=envelope,
        )
        return envelope

    def dispatch(self, cmd: str, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        """Dispatch command through the strict v3.0.0 execute() pipeline."""
        return self.execute(cmd, args, debug=debug)
