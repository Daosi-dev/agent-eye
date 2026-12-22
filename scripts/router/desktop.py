"""Tier 2 UIA, Tier 2.5 OCR, Tier 3 Vision, and Tier 4 low-level input/extract handlers."""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable
import uuid

from scripts.engines import tier2_uia, tier25_ocr, tier3_vision, tier4_lowlevel
from scripts.router.helpers import (
    _call_with_supported_kwargs,
    browser_unavailable_error,
    check_uipi_access,
    classify_window,
    detect_human_gate,
    elapsed_ms,
    elevation_required_error,
    extract_clear_flag,
    get_norm_to_physical,
    get_tier1_browser,
    is_browser_ref,
    is_uia_ref,
    ref_not_found_error,
    safe_list_monitors,
)
from scripts.win32_core import get_state_dir


class RouterDesktopMixin:
    """Desktop automation handlers across UIA, OCR, Vision, and low-level Win32 input."""

    def _resolve_uia_ref(self, ref: str) -> dict[str, Any] | None:
        fn = getattr(tier2_uia, "resolve_uia_ref", None)
        return fn(ref) if callable(fn) else None

    def _click_phys_at_ref(
        self,
        ref: str,
        center_phys: Any,
        located_by: str,
        *,
        button: str = "left",
        clicks: int = 1,
        mode: str = "turbo",
        restore_cursor: bool = True,
        target_hwnd: int | None = None,
        hud_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        cx, cy = int(center_phys[0]), int(center_phys[1])
        res = tier3_vision.click_vision_physical(
            cx, cy, button=button, clicks=clicks, mode=mode,
            restore_cursor=restore_cursor, target_hwnd=target_hwnd or None, hud_cb=hud_cb,
        )
        res["located_by"] = located_by
        res["ref"] = ref
        return res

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
                return self._click_phys_at_ref(
                    ref, res_ref["center_phys"], "tier2_uia_ref_bounds",
                    button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor,
                    target_hwnd=res_ref.get("hwnd") or None, hud_cb=hud_cb,
                )

        entry = self._resolve_uia_ref(ref)
        if not entry or not entry.get("center_phys"):
            return ref_not_found_error(ref)
        ref_hwnd = int(entry.get("hwnd") or 0)
        if ref_hwnd:
            uipi = check_uipi_access(ref_hwnd)
            if not uipi["allowed"]:
                return elevation_required_error(uipi, f"Target window requires '{uipi['target_label']}' integrity.")
        return self._click_phys_at_ref(
            ref, entry["center_phys"], "tier2_uia_ref",
            button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor,
            target_hwnd=ref_hwnd or None, hud_cb=hud_cb,
        )

    def _focus_and_input_uia_ref(
        self,
        ref: str,
        text: str,
        *,
        clear: bool | None = None,
        enter: bool = False,
        human: bool = False,
        no_clipboard: bool = False,
    ) -> dict[str, Any]:
        entry = self._resolve_uia_ref(ref)
        if not entry:
            return ref_not_found_error(ref)
        ref_hwnd = int(entry.get("hwnd") or 0)
        ledger, owner = self._current_input_owner()
        if entry.get("center_phys"):
            cx, cy = int(entry["center_phys"][0]), int(entry["center_phys"][1])
            c_res = tier3_vision.click_vision_physical(cx, cy, mode="turbo", restore_cursor=True, target_hwnd=ref_hwnd or None)
            if not c_res.get("ok") and c_res.get("code") == "ELEVATION_REQUIRED":
                return c_res
        if clear:
            for keys in ("ctrl+a", "backspace"):
                _call_with_supported_kwargs(tier4_lowlevel.send_hotkey, keys, force=True, target_hwnd=ref_hwnd, ledger=ledger, owner=owner)
        if not human and not no_clipboard:
            res = _call_with_supported_kwargs(
                tier4_lowlevel.atomic_clipboard_paste, text, target_hwnd=ref_hwnd, press_enter=enter, ledger=ledger, owner=owner,
            )
        else:
            res = _call_with_supported_kwargs(
                tier4_lowlevel.send_unicode_text, text, human=human, target_hwnd=ref_hwnd, press_enter=enter, ledger=ledger, owner=owner,
            )
        res["ref"] = ref
        if clear is not None:
            res["cleared"] = clear
        return res

    def click(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        button, clicks = str(args.get("button", "left")), int(args.get("clicks", 1))
        mode = "human" if args.get("human") else "turbo"
        restore_cursor = not bool(args.get("no_restore_cursor", False))
        monitor = int(args.get("monitor", 0))
        ref, selector, text, title = args.get("ref"), args.get("selector"), args.get("text"), args.get("title")
        x, y = args.get("x"), args.get("y")
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        browser = get_tier1_browser()
        hud_cb = lambda ev: self._hud(debug, ev)

        if ref:
            ref_s = str(ref)
            if is_browser_ref(ref_s) or (not is_uia_ref(ref_s) and browser is not None and browser.resolve_dom_ref(ref_s) is not None):
                if browser is None:
                    return browser_unavailable_error()
                res_b = browser.click_browser(ref=ref_s, button=button, clicks=clicks, cdp_port=cdp_port, cdp_url=cdp_url)
                if is_browser_ref(ref_s) and res_b.get("ok"):
                    self._hud(debug, {"tier": f"TIER 1: DOM REF {ref} | {res_b.get('elapsed_ms', 0)}ms"})
                return res_b
            return self._click_uia_ref(ref_s, button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor, hud_cb=hud_cb, debug=debug)

        if x is not None and y is not None:
            return tier3_vision.click_vision(
                float(x), float(y), monitor_index=monitor, button=button, clicks=clicks,
                mode=mode, restore_cursor=restore_cursor, hud_cb=hud_cb,
            )

        win = self._resolve_target(title)
        hwnd = int(win.get("hwnd", 0))
        if hwnd:
            uipi = check_uipi_access(hwnd)
            if not uipi["allowed"]:
                return elevation_required_error(uipi, f"Window '{win.get('title', '')}' requires '{uipi['target_label']}' integrity.")

        wclass, stats = classify_window(win), self.cache.get(win)
        if wclass == "BROWSER" or selector or cdp_port is not None or cdp_url is not None:
            if browser is None:
                if selector and not text:
                    return browser_unavailable_error()
            else:
                res1 = browser.click_browser(selector=selector, text=text, button=button, clicks=clicks, cdp_port=cdp_port, cdp_url=cdp_url)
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

        if wclass != "CANVAS_APP" and stats.preferred_tier != "tier25_ocr" and button == "left" and clicks == 1:
            res2 = _call_with_supported_kwargs(tier2_uia.click_uia, text=text, title=title, hwnd=hwnd or None, timeout_ms=200)
            if res2.get("code") == "ELEVATION_REQUIRED" or (res2.get("code") == "UIA_TIMEOUT" and res2.get("invoke_in_flight", True)):
                return res2
            if res2.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: WINDOWS UIA | {res2.get('elapsed_ms', 0)}ms"})
                self.cache.record_success(win, "tier2_uia", float(res2.get("elapsed_ms", 0)))
                return res2
            if res2.get("code") == "UIA_NO_PATTERN_HAS_BOUNDS" and res2.get("center_phys"):
                cx, cy = res2["center_phys"]
                res3 = tier3_vision.click_vision_physical(cx, cy, button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor, target_hwnd=hwnd, hud_cb=hud_cb)
                res3["located_by"] = "tier2_uia_bounds"
                return res3
            self.cache.record_uia_miss(win)

        ocr_res = tier25_ocr.find_text_on_screen(text, window_title=title, monitor_index=monitor)
        ocr_lines = "\n".join(ocr_res.get("lines", []))
        if ocr_lines and detect_human_gate(ocr_lines):
            return {
                "ok": False, "code": "HUMAN_HANDOFF_REQUIRED", "tier": "tier25_ocr",
                "error": "Human verification / CAPTCHA challenge detected on screen. Please complete it manually.",
            }
        if not ocr_res.get("ok"):
            if not args.get("no_snapshot_on_fail") and ocr_res.get("code") == "OCR_TEXT_NOT_FOUND":
                snap_res = _call_with_supported_kwargs(tier3_vision.snapshot, monitor_index=monitor, window_title=title, grid=True, save_raw=False)
                if snap_res.get("ok"):
                    ocr_res["fallback_snapshot_path"] = snap_res["image_path"]
            return ocr_res

        cx, cy = ocr_res["center_phys"]
        click_res = tier3_vision.click_vision_physical(cx, cy, button=button, clicks=clicks, mode=mode, restore_cursor=restore_cursor, target_hwnd=hwnd or None, hud_cb=hud_cb)
        click_res.update(located_by="tier25_ocr", ocr_ms=ocr_res.get("elapsed_ms", 0), matched_text=ocr_res.get("matched_text", text), total_ms=elapsed_ms(t0))
        if click_res.get("ok"):
            self._hud(debug, {"tier": f"TIER 2.5 OCR -> T3 | {click_res['total_ms']}ms", "click": [cx, cy]})
            self.cache.record_success(win, "tier25_ocr", click_res["total_ms"])
        return click_res

    def type_text(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        text, ref, selector, title = str(args.get("text", "")), args.get("ref"), args.get("selector"), args.get("title")
        human, no_clipboard, enter = bool(args.get("human", False)), bool(args.get("no_clipboard", False)), bool(args.get("enter", False))
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        browser = get_tier1_browser()
        ledger, owner = self._current_input_owner()

        if ref:
            ref_s = str(ref)
            if is_browser_ref(ref_s):
                if browser is None:
                    return browser_unavailable_error()
                res1 = browser.type_browser(ref=ref_s, text=text, enter=enter, cdp_port=cdp_port, cdp_url=cdp_url)
                if res1.get("ok"):
                    self._hud(debug, {"tier": f"TIER 1: CDP TYPE {ref} | {res1.get('elapsed_ms', 0)}ms"})
                return res1
            if is_uia_ref(ref_s):
                return self._focus_and_input_uia_ref(ref_s, text, enter=enter, human=human, no_clipboard=no_clipboard)

        win = self._resolve_target(title)
        hwnd, wclass = int(win.get("hwnd", 0)), classify_window(win)
        if wclass == "FILE_DIALOG":
            res_dlg = tier2_uia.handle_file_dialog_fastpath(hwnd, text=text, submit=enter)
            if res_dlg.get("ok"):
                self._hud(debug, {"tier": f"TIER 2: #32770 FASTPATH | {res_dlg.get('elapsed_ms', 0)}ms"})
                return res_dlg

        if selector and browser is not None and (wclass == "BROWSER" or cdp_port is not None or cdp_url is not None or browser.find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url)):
            res1 = browser.type_browser(selector=selector, text=text, enter=enter, cdp_port=cdp_port, cdp_url=cdp_url)
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": f"TIER 1: CDP TYPE | {res1.get('elapsed_ms', 0)}ms"})
                return res1

        if not human and not no_clipboard:
            res_clip = _call_with_supported_kwargs(tier4_lowlevel.atomic_clipboard_paste, text, target_hwnd=hwnd, press_enter=enter, ledger=ledger, owner=owner)
            if res_clip.get("ok") or res_clip.get("code") == "ELEVATION_REQUIRED":
                self._hud(debug, {"tier": "TIER 4: ATOMIC CLIPBOARD"})
                return res_clip

        res_u = _call_with_supported_kwargs(tier4_lowlevel.send_unicode_text, text, human=human, target_hwnd=hwnd, press_enter=enter, ledger=ledger, owner=owner)
        self._hud(debug, {"tier": "TIER 4: UNICODE KEYS"})
        return res_u

    def fill(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        ref, selector, text = args.get("ref"), args.get("selector"), str(args.get("text", ""))
        clear, enter = extract_clear_flag(args), bool(args.get("enter", False))
        if ref and is_uia_ref(ref):
            return self._focus_and_input_uia_ref(str(ref), text, clear=clear, enter=enter)
        return self._call_browser(
            "fill", selector=selector, ref=str(ref) if ref else None, text=text, clear=clear, enter=enter,
            cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"),
            hud_label=lambda r: f"TIER 1: CDP FILL | {r.get('elapsed_ms', 0)}ms", debug=debug,
        )

    def hover(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        ref, selector, x, y, monitor = args.get("ref"), args.get("selector"), args.get("x"), args.get("y"), int(args.get("monitor", 0))
        if (ref and is_browser_ref(ref)) or selector:
            return self._call_browser(
                "hover", selector=selector, ref=str(ref) if ref else None,
                cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"),
                hud_label=lambda r: f"TIER 1: CDP HOVER | {r.get('elapsed_ms', 0)}ms", debug=debug,
            )
        if ref and is_uia_ref(ref):
            entry = self._resolve_uia_ref(str(ref))
            if not entry or not entry.get("center_phys"):
                return ref_not_found_error(str(ref), hint=False)
            ref_hwnd = int(entry.get("hwnd") or 0)
            if ref_hwnd:
                uipi = check_uipi_access(ref_hwnd)
                if not uipi["allowed"]:
                    return elevation_required_error(uipi, "Target window is elevated.")
            cx, cy = int(entry["center_phys"][0]), int(entry["center_phys"][1])
            tier4_lowlevel.move_mouse_abs(cx, cy)
            self._hud(debug, {"tier": f"TIER 2->4: HOVER {ref}"})
            return {"ok": True, "tier": "tier4_lowlevel", "ref": str(ref), "phys_xy": [cx, cy], "elapsed_ms": elapsed_ms(t0)}
        if x is not None and y is not None:
            mapper = get_norm_to_physical()
            if mapper is None:
                return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}
            px, py = mapper(float(x), float(y), monitor)
            tier4_lowlevel.move_mouse_abs(px, py)
            self._hud(debug, {"tier": "TIER 3->4: HOVER"})
            return {"ok": True, "tier": "tier3_vision", "phys_xy": [px, py], "norm_xy": [float(x), float(y)], "monitor": monitor, "elapsed_ms": elapsed_ms(t0)}
        return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --ref, --selector, or --x/--y for hover."}

    def press_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        key = str(args.get("key", "")).strip()
        if not key:
            return {"ok": False, "code": "MISSING_KEY", "error": "Provide --key to press."}
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        win = self._resolve_target(args.get("title"))
        browser = get_tier1_browser()
        if browser is not None and (classify_window(win) == "BROWSER" or cdp_port is not None or cdp_url is not None):
            res1 = browser.press_key(key, cdp_port=cdp_port, cdp_url=cdp_url)
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": f"TIER 1: CDP PRESS ({key})"})
                return res1
        ledger, owner = self._current_input_owner()
        res4 = _call_with_supported_kwargs(tier4_lowlevel.send_hotkey, key, force=bool(args.get("force", False)), target_hwnd=int(win.get("hwnd", 0)), ledger=ledger, owner=owner)
        if res4.get("ok"):
            self._hud(debug, {"tier": f"TIER 4: PRESS ({key})"})
        return res4

    def hotkey_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        ledger, owner = self._current_input_owner()
        win = self._resolve_target(args.get("title")) if args.get("title") else {"hwnd": 0}
        res = _call_with_supported_kwargs(tier4_lowlevel.send_hotkey, str(args.get("keys", "")), force=bool(args.get("force", False)), target_hwnd=int(win.get("hwnd", 0)), ledger=ledger, owner=owner)
        if res.get("ok"):
            self._hud(debug, {"tier": f"TIER 4: HOTKEY ({args.get('keys', '')})"})
        return res

    def drag_cmd(self, args: dict[str, Any], debug: bool = False, *, with_hud: bool = True) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"monitor_index": int(args.get("monitor", 0)), "mode": "turbo" if args.get("turbo") else "human", "verify": not bool(args.get("no_verify", False))}
        if with_hud:
            kwargs["hud_cb"] = lambda ev: self._hud(debug, ev)
        return tier3_vision.drag_vision(float(args["x1"]), float(args["y1"]), float(args["x2"]), float(args["y2"]), **kwargs)

    def scroll(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        dy, dx, delta_y, delta_x = args.get("dy"), args.get("dx"), args.get("delta_y"), args.get("delta_x")
        ref, selector, x, y = args.get("ref"), args.get("selector"), args.get("x"), args.get("y")
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        cdp_scroll_kw = {
            "delta_y": delta_y, "delta_x": delta_x,
            "dy": int(dy) if dy is not None else (-3 if delta_y is None else None),
            "dx": int(dx) if dx is not None else (0 if delta_x is None else None),
            "cdp_port": cdp_port, "cdp_url": cdp_url,
        }
        if (ref and is_browser_ref(ref)) or selector:
            return self._call_browser("scroll_browser", selector=selector, ref=str(ref) if ref else None, hud_label="TIER 1: CDP SCROLL", debug=debug, **cdp_scroll_kw)
        if ref and is_uia_ref(ref):
            entry = self._resolve_uia_ref(str(ref))
            if not entry or not entry.get("center_phys"):
                return ref_not_found_error(str(ref), hint=False)
            px, py = int(entry["center_phys"][0]), int(entry["center_phys"][1])
            eff_dy = int(dy) if dy is not None else (-3 if delta_y is None else int(-delta_y // 120 or -1))
            eff_dx = int(dx) if dx is not None else (0 if delta_x is None else int(-delta_x // 120))
            tier4_lowlevel.send_mouse_wheel(px, py, dy=eff_dy, dx=eff_dx)
            self._hud(debug, {"tier": f"TIER 2->4: SCROLL {ref}"})
            return {"ok": True, "tier": "tier4_lowlevel", "ref": str(ref), "phys_xy": [px, py], "dy": eff_dy, "dx": eff_dx}

        win, browser = self._resolve_target(args.get("title")), get_tier1_browser()
        if browser is not None and x is None and y is None and (classify_window(win) == "BROWSER" or cdp_port is not None or cdp_url is not None):
            res1 = browser.scroll_browser(**cdp_scroll_kw)
            if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                self._hud(debug, {"tier": "TIER 1: CDP SCROLL"})
                return res1

        eff_dy, eff_dx = (int(dy) if dy is not None else -3), (int(dx) if dx is not None else 0)
        if x is not None and y is not None:
            mapper = get_norm_to_physical()
            if mapper is None:
                return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}
            px, py = mapper(float(x), float(y), int(args.get("monitor", 0)))
        else:
            l, t, r, b = win["rect"]
            px, py = (l + r) // 2, (t + b) // 2
        tier4_lowlevel.send_mouse_wheel(px, py, dy=eff_dy, dx=eff_dx)
        self._hud(debug, {"tier": "TIER 4: MOUSE WHEEL"})
        return {"ok": True, "tier": "tier4_lowlevel", "phys_xy": [px, py], "dy": eff_dy, "dx": eff_dx}

    def extract(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        selector, ref, title = args.get("selector"), args.get("ref"), args.get("title")
        monitor, force_ocr, image_path = int(args.get("monitor", 0)), bool(args.get("ocr", False)), args.get("image")
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")

        def _tag_ocr(res: dict[str, Any], label: str) -> dict[str, Any]:
            res["tier"] = "tier25_ocr"
            if res.get("lines"):
                res["text"] = "\n".join(res["lines"])
            self._hud(debug, {"tier": label})
            return res

        if image_path:
            return _tag_ocr(tier25_ocr.get_ocr_worker().recognize_file(str(image_path)), "TIER 2.5: OCR FILE")

        win, browser = self._resolve_target(title), get_tier1_browser()
        hwnd, wclass = int(win.get("hwnd") or 0), classify_window(win)
        if not force_ocr and (selector or is_browser_ref(ref) or wclass == "BROWSER" or cdp_port is not None or cdp_url is not None):
            if browser is None:
                if selector or is_browser_ref(ref):
                    return browser_unavailable_error()
            else:
                res1 = browser.extract_browser(selector=selector or "body", ref=str(ref) if is_browser_ref(ref) else None, cdp_port=cdp_port, cdp_url=cdp_url)
                if res1.get("ok") or res1.get("code") == "HUMAN_HANDOFF_REQUIRED":
                    self._hud(debug, {"tier": "TIER 1: CDP EXTRACT"})
                    return res1

        if not force_ocr and wclass != "CANVAS_APP":
            res2 = _call_with_supported_kwargs(tier2_uia.extract_uia, title=title, hwnd=hwnd or None)
            if res2.get("ok"):
                self._hud(debug, {"tier": "TIER 2: UIA EXTRACT"})
                return res2

        try:
            from scripts.display_mapper import get_monitor
        except ImportError:
            return {"ok": False, "code": "INTERNAL_ERROR", "error": "display_mapper unavailable."}
        try:
            if title and hwnd:
                l, t, r, b = win["rect"]
                img = tier3_vision.capture_region_pil(l, t, max(1, r - l), max(1, b - t))
            else:
                mon = get_monitor(monitor, safe_list_monitors())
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
        return _tag_ocr(res_ocr, "TIER 2.5: OCR EXTRACT")

    def uia_action_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        ref, operation = str(args.get("ref") or "").strip(), str(args.get("operation") or args.get("op") or "").strip()
        if not ref:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --ref for uia_action."}
        if not operation:
            return {"ok": False, "code": "INVALID_ACTION", "error": "Provide --op / operation for uia_action."}
        ref_rec = self.state_guard.get_ref_state(ref)
        return tier2_uia.execute_uia_pattern(
            ref, operation, value=args.get("value"), title=args.get("title"), hwnd=args.get("hwnd"),
            expected_process_generation=ref_rec.process_generation if ref_rec is not None else None,
        )
