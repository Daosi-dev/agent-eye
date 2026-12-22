"""State guard verification, live probing, snapshot finalization, and audit recording."""

from __future__ import annotations

from typing import Any

from scripts.contracts import err_envelope
from scripts.engines import tier2_uia, tier3_vision
from scripts.router.helpers import (
    _call_with_supported_kwargs,
    browser_unavailable_error,
    classify_window,
    elapsed_ms,
    find_windows,
    get_foreground_window,
    get_tier1_browser,
    get_window_info,
)


class RouterStateMixin:
    """State integrity checks and audit logging shared by FallbackRouter."""

    def _resolve_target(self, title: str | None) -> dict[str, Any]:
        if title:
            wins = find_windows(title_query=title, visible_only=True)
            if wins:
                return wins[0]
        return get_window_info(get_foreground_window())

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
        pid = res.get("pid") if res.get("pid") is not None else w.get("pid")
        proc_gen = res.get("process_generation") or w.get("process_generation")
        meta = {k: res[k] for k in ("nav_generation", "target_id") if res.get(k) is not None}
        if res.get("ws_url") or cdp_url:
            meta["ws_url"] = res.get("ws_url") or cdp_url
        if cdp_port is not None:
            meta["cdp_port"] = cdp_port

        rec = self.state_guard.issue(
            surface,
            window_hwnd=int(hwnd) if hwnd else None,
            pid=int(pid) if pid else None,
            process_generation=str(proc_gen) if proc_gen is not None else None,
            url=str(res["url"]) if res.get("url") is not None else None,
            screen_hash=str(res["screen_hash"]) if res.get("screen_hash") is not None else None,
            meta=meta,
        )
        for el in res.get("elements") or []:
            if isinstance(el, dict) and el.get("ref"):
                self.state_guard.bind_ref(str(el["ref"]), rec.state_id)

        out = {**res, "state_id": rec.state_id}
        if rec.process_generation is not None:
            out["process_generation"] = rec.process_generation
        if rec.screen_hash is not None:
            out["screen_hash"] = rec.screen_hash
        return out

    def _try_uia_tree_snapshot(
        self,
        win: dict[str, Any],
        *,
        window_title: str | None,
        hwnd: int | None,
        max_elements: int,
        max_depth: int,
        interactive_only: bool,
        debug: bool,
        hud_label: str,
        min_count: int = 0,
    ) -> dict[str, Any] | None:
        tree_res = _call_with_supported_kwargs(
            tier2_uia.snapshot_uia_tree,
            title=window_title or win.get("title"),
            hwnd=hwnd,
            max_elements=max_elements,
            max_depth=max_depth,
            interactive_only=interactive_only,
        )
        if tree_res.get("ok") and int(tree_res.get("count", 0)) >= min_count:
            self._hud(debug, {"tier": hud_label.format(count=tree_res.get("count", 0))})
            return self._finalize_snapshot(tree_res, "uia", win=win)
        return tree_res if min_count == 0 else None

    def snapshot(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        mode = str(args.get("mode", "vision")).lower()
        window_title = args.get("window")
        max_elements = int(args.get("max_elements", 150))
        max_depth = int(args.get("max_depth", 8))
        interactive_only = bool(args.get("interactive_only", True))
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        browser = get_tier1_browser()

        if mode == "dom":
            if browser is None:
                return browser_unavailable_error()
            res = browser.snapshot_dom(max_elements=max_elements, cdp_port=cdp_port, cdp_url=cdp_url)
            if res.get("ok"):
                self._hud(debug, {"tier": f"TIER 1: DOM SNAPSHOT ({res.get('count', 0)})"})
                return self._finalize_snapshot(res, "dom", cdp_port=cdp_port, cdp_url=cdp_url)
            return res

        if mode == "tree":
            win = self._resolve_target(window_title)
            return self._try_uia_tree_snapshot(
                win, window_title=window_title, hwnd=int(win.get("hwnd") or 0) or None,
                max_elements=max_elements, max_depth=max_depth, interactive_only=interactive_only,
                debug=debug, hud_label="TIER 2: UIA TREE ({count})", min_count=0,
            )  # type: ignore[return-value]

        if mode == "auto":
            win = self._resolve_target(window_title)
            hwnd, wclass = int(win.get("hwnd") or 0) or None, classify_window(win)
            if browser is not None and (wclass == "BROWSER" or cdp_port is not None or cdp_url is not None):
                if cdp_port is not None or cdp_url is not None or browser.find_cdp_endpoint(cdp_port=cdp_port, cdp_url=cdp_url) is not None:
                    dom_res = browser.snapshot_dom(max_elements=max_elements, cdp_port=cdp_port, cdp_url=cdp_url)
                    if dom_res.get("code") == "HUMAN_HANDOFF_REQUIRED":
                        return dom_res
                    if dom_res.get("ok") and int(dom_res.get("count", 0)) >= 1:
                        self._hud(debug, {"tier": f"TIER 1: AUTO DOM ({dom_res['count']})"})
                        return self._finalize_snapshot(dom_res, "dom", cdp_port=cdp_port, cdp_url=cdp_url)
                uia_res = self._try_uia_tree_snapshot(
                    win, window_title=window_title, hwnd=hwnd, max_elements=max_elements, max_depth=max_depth,
                    interactive_only=interactive_only, debug=debug, hud_label="TIER 2: AUTO TREE ({count})", min_count=3,
                )
                if uia_res is not None:
                    return uia_res
            elif wclass in ("DESKTOP_APP", "FILE_DIALOG"):
                uia_res = self._try_uia_tree_snapshot(
                    win, window_title=window_title, hwnd=hwnd, max_elements=max_elements, max_depth=max_depth,
                    interactive_only=interactive_only, debug=debug, hud_label="TIER 2: AUTO TREE ({count})", min_count=3,
                )
                if uia_res is not None:
                    return uia_res

        res = _call_with_supported_kwargs(
            tier3_vision.snapshot, monitor_index=int(args.get("monitor", 0)), window_title=window_title,
            grid=not bool(args.get("no_grid", False)), out_path=args.get("out"),
            save_raw=bool(args.get("save_raw", False)), include_cursor=bool(args.get("include_cursor", False)),
        )
        if res.get("ok"):
            self._hud(debug, {"tier": f"TIER 3: SNAPSHOT | {res.get('elapsed_ms', 0)}ms"})
            return self._finalize_snapshot(res, "vision", win=self._resolve_target(window_title) if window_title else None)
        return res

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
        del cdp_port
        probe: dict[str, Any] = {}
        if surface == "dom":
            browser = get_tier1_browser()
            dom_entry = browser.resolve_dom_ref(str(ref)) if (ref and browser is not None) else None
            meta = getattr(rec, "meta", None) or {}
            nav_key = (
                (dom_entry.get("target_id") if dom_entry else None)
                or (dom_entry.get("ws_url") if dom_entry else None)
                or meta.get("target_id")
                or meta.get("ws_url")
                or cdp_url
                or None
            )
            if browser is not None:
                get_gen = getattr(browser, "get_nav_generation", None)
                if callable(get_gen):
                    cur_nav = int(get_gen(nav_key))
                    if cur_nav > 0:
                        probe["current_nav_generation"] = cur_nav
            if dom_entry and dom_entry.get("url"):
                probe["current_url"] = str(dom_entry["url"])
            return probe

        target_hwnd = hwnd or (getattr(rec, "window_hwnd", None) if rec is not None else None)
        try:
            if target_hwnd:
                win = get_window_info(int(target_hwnd))
            elif title or surface != "vision":
                win = self._resolve_target(title)
            else:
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
                if (self.state_guard.stats().get("by_surface") or {}).get("vision", 0) > 0:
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
        elapsed: float,
        envelope: dict[str, Any],
        replayed: bool = False,
    ) -> None:
        try:
            ok = bool(envelope.get("ok", False))
            if ok:
                data = envelope.get("data") or {}
                tier = str(data.get("tier") or "")
                eff_sid = data.get("state_id") or state_id
                summary: dict[str, Any] = {"ok": True, "tier": tier, "code": None}
                for key in ("count", "steps_executed", "operation_id", "archive_id", "state_id", "status"):
                    if key in data:
                        summary[key] = data[key]
                artifacts = {
                    k: data[k]
                    for k in ("image_path", "raw_image_path", "path", "target_path")
                    if data.get(k)
                } or None
                err_code, retryable, uncertain = None, False, False
            else:
                err = envelope.get("error") or {}
                tier = str((err.get("details") or {}).get("tier") or "")
                eff_sid = state_id
                summary = {"ok": False, "code": err.get("code"), "message": err.get("message")}
                artifacts = None
                err_code = str(err.get("code") or "INTERNAL_ERROR")
                retryable = bool(err.get("retryable", False))
                uncertain = bool(err.get("uncertain", False))
            if replayed:
                summary["replayed"] = True
            self.audit_store.record(
                request_id=req_id,
                cmd=cmd,
                tier=tier,
                risk=risk,
                ok=ok,
                error_code=err_code,
                retryable=retryable,
                uncertain=uncertain,
                elapsed_ms=elapsed,
                state_id=str(eff_sid) if eff_sid else None,
                policy=policy,
                idempotency_key=idempotency_key,
                args=args,
                summary=summary,
                artifacts=artifacts,
            )
        except Exception:
            pass

    def _finish_envelope(
        self,
        *,
        t0: float,
        req_id: str,
        cmd: str,
        risk: str,
        policy: str,
        state_id: str | None,
        idempotency_key: str | None,
        args: dict[str, Any],
        envelope: dict[str, Any],
        replayed: bool = False,
    ) -> dict[str, Any]:
        self._audit_envelope(
            req_id=req_id,
            cmd=cmd,
            risk=risk,
            policy=policy,
            state_id=state_id,
            idempotency_key=idempotency_key,
            args=args,
            elapsed=elapsed_ms(t0),
            envelope=envelope,
            replayed=replayed,
        )
        return envelope
