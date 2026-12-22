"""FallbackRouter orchestrator with dict dispatch and v3 safety/idempotency/audit pipeline."""

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any, Callable

from scripts.audit_store import AuditStore, get_audit_db_path
from scripts.context_archive import ContextArchive
from scripts.contracts import (
    RISK_MUTATING,
    RISK_UNCERTAIN,
    IdempotencyStore,
    check_policy,
    classify_action,
    err_envelope,
    fingerprint_request,
    new_request_id,
    normalize_to_v3,
)
from scripts.engines import tier25_ocr, tier4_lowlevel, tier5_terminal
from scripts.input_ledger import HeldInputLedger
from scripts.router.browser import RouterBrowserMixin
from scripts.router.desktop import RouterDesktopMixin
from scripts.router.helpers import (
    BATCH_EARLY_STOP_CODES,
    REQUEST_CONTROL_KEYS,
    RouteCache,
    _call_with_supported_kwargs,
    elapsed_ms,
    get_tier1_browser,
    normalize_integrity_tag,
    poll_for_window,
)
from scripts.router.ops import RouterOpsMixin
from scripts.router.state import RouterStateMixin
from scripts.state_guard import StateGuard
from scripts.win32_core import get_state_dir


class FallbackRouter(RouterStateMixin, RouterBrowserMixin, RouterDesktopMixin, RouterOpsMixin):
    """5-Stage Smart Telemetry Router coordinating Tiers 1, 2, 2.5, 3, 4, and 5."""

    def __init__(self, *, integrity_tag: str | None = None, state_dir: str | Path | None = None) -> None:
        self.integrity_tag = normalize_integrity_tag(integrity_tag)
        self.state_dir = Path(state_dir) if state_dir is not None else get_state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cache = RouteCache()
        self.state_guard = StateGuard()
        self.held_input_ledger = HeldInputLedger(default_release_fn=tier4_lowlevel.release_input_item)
        self.audit_store = AuditStore(get_audit_db_path(self.state_dir, self.integrity_tag))
        self.context_archive = ContextArchive(self.state_dir, self.integrity_tag)
        self.idempotency_store = IdempotencyStore(self.state_dir / f"idempotency_{self.integrity_tag}.db")
        self.terminal_mgr = tier5_terminal.TerminalManager()
        self._req_ctx = threading.local()
        self._hud_lock = threading.RLock()
        self._hud_cache_path: str | None = None
        self._hud_cache_mtime_ns: int | None = None
        self._hud_cache_info: dict[str, Any] | None = None

    def _current_input_owner(self) -> tuple[HeldInputLedger | None, str | None]:
        owner = getattr(self._req_ctx, "owner", None)
        return (self.held_input_ledger, str(owner)) if owner else (None, None)

    def close(self) -> None:
        try:
            tier25_ocr.get_ocr_worker().close()
        except Exception:
            pass
        try:
            browser = get_tier1_browser()
            close_pool = getattr(browser, "close_cdp_pool", None) if browser is not None else None
            if callable(close_pool):
                close_pool()
        except Exception:
            pass

    def shutdown(self) -> dict[str, Any]:
        """Release held inputs, terminate background terminal ops, and close all v3 stores."""
        errors: list[str] = []
        held_result: dict[str, Any] = {"ok": True, "released": [], "unconfirmed": []}
        term_result: dict[str, Any] = {"ok": True}

        def _try_call(label: str, fn: Callable[[], Any]) -> Any:
            try:
                return fn()
            except Exception as exc:
                errors.append(f"{label}: {exc}")
                return None

        res_held = _try_call("held_input_ledger", lambda: self.held_input_ledger.release_all(tier4_lowlevel.release_input_item))
        if res_held is not None:
            held_result = res_held
        res_term = _try_call("terminal_mgr", self.terminal_mgr.shutdown)
        if res_term is not None:
            term_result = res_term
        _try_call("close", self.close)
        for name, store in (
            ("audit_store", self.audit_store),
            ("idempotency_store", self.idempotency_store),
            ("context_archive", self.context_archive),
        ):
            _try_call(name, store.close)
        return {"ok": len(errors) == 0, "held_inputs": held_result, "terminal": term_result, "errors": errors}

    def _batch_wait_text(self, step: dict[str, Any]) -> dict[str, Any]:
        q, timeout_ms = str(step.get("text", "")), int(step.get("timeout_ms", 3000))
        browser = get_tier1_browser()
        if browser is not None and (step.get("cdp_port") is not None or step.get("cdp_url") is not None):
            return browser.wait_for(text=q, timeout_ms=timeout_ms, cdp_port=step.get("cdp_port"), cdp_url=step.get("cdp_url"))
        deadline = time.perf_counter() + (timeout_ms / 1000.0)
        while time.perf_counter() < deadline:
            probe = tier25_ocr.find_text_on_screen(q, window_title=step.get("title"), monitor_index=int(step.get("monitor", 0)))
            if probe.get("ok"):
                return {"ok": True, "action": "wait_text", "matched_text": probe.get("matched_text")}
            time.sleep(0.08)
        return {"ok": False, "code": "WAIT_TEXT_TIMEOUT", "error": f"Text '{q}' did not appear."}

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
        stop_on_error = not bool(args.get("continue_on_error", False))
        default_cdp = {k: args[k] for k in ("cdp_port", "cdp_url") if args.get(k) is not None}
        ledger, owner = self._current_input_owner()

        def _click_variant(s: dict[str, Any], **extra: Any) -> dict[str, Any]:
            return self.click({**s, **extra}, debug=debug)

        def _wait_window(s: dict[str, Any]) -> dict[str, Any]:
            title_q = str(s.get("title", ""))
            matched = poll_for_window(title_q, int(s.get("timeout_ms", 3000)))
            if matched is not None:
                return {"ok": True, "action": "wait_window", "hwnd": matched["hwnd"], "title": matched["title"]}
            return {"ok": False, "code": "WAIT_WINDOW_TIMEOUT", "error": f"Window '{title_q}' did not appear."}

        def _sleep(s: dict[str, Any]) -> dict[str, Any]:
            ms = float(s.get("ms", 100))
            time.sleep(ms / 1000.0)
            return {"ok": True, "action": "sleep", "ms": ms}

        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "click": lambda s: self.click(s, debug=debug),
            "double_click": lambda s: _click_variant(s, clicks=2),
            "right_click": lambda s: _click_variant(s, button="right"),
            "type": lambda s: self.type_text(s, debug=debug),
            "fill": lambda s: self.fill(s, debug=debug),
            "hover": lambda s: self.hover(s, debug=debug),
            "select": lambda s: self.select_cmd(s, debug=debug),
            "press": lambda s: self.press_cmd(s, debug=debug),
            "hotkey": lambda s: _call_with_supported_kwargs(tier4_lowlevel.send_hotkey, str(s.get("keys", "")), force=bool(s.get("force", False)), ledger=ledger, owner=owner),
            "drag": lambda s: self.drag_cmd(s, debug=debug, with_hud=False),
            "scroll": lambda s: self.scroll(s, debug=debug),
            "snapshot": lambda s: self.snapshot(s, debug=debug),
            "extract": lambda s: self.extract(s, debug=debug),
            "navigate": lambda s: self.navigate_cmd(s, debug=False),
            "back": self.back_cmd,
            "forward": self.forward_cmd,
            "reload": self.reload_cmd,
            "tabs": self.tabs_cmd,
            "new_tab": self.new_tab_cmd,
            "switch_tab": self.switch_tab_cmd,
            "close_tab": lambda s: self._call_browser("close_tab", s.get("target") if s.get("target") is not None else s.get("close"), cdp_port=s.get("cdp_port"), cdp_url=s.get("cdp_url")),
            "eval": self.eval_cmd,
            "browser_screenshot": self.browser_screenshot_cmd,
            "uia_action": self.uia_action_cmd,
            "sleep": _sleep,
            "wait_selector": self.wait_selector_cmd,
            "wait_url": self.wait_url_cmd,
            "wait": self.wait_cmd,
            "wait_window": _wait_window,
            "wait_text": self._batch_wait_text,
        }

        results: list[dict[str, Any]] = []
        for idx, raw_step in enumerate(args.get("steps") or []):
            step = {**default_cdp, **(raw_step if isinstance(raw_step, dict) else {})}
            action = str(step.get("action", "")).lower()
            if action in ("sleep", "wait", "wait_window", "wait_text", "wait_selector", "wait_url"):
                policy_cmd, policy_step = "wait", step
            elif action == "open":
                policy_cmd, policy_step = "open_browser", step
            elif action in ("new_tab", "switch_tab", "close_tab"):
                policy_cmd, policy_step = "tabs", {**step, "action": action}
            else:
                policy_cmd, policy_step = action, step

            denied = check_policy(policy_cmd, policy_step, policy=policy, approve_tools=approve_tools, request_id=request_id)
            if denied is not None:
                err_info = denied.get("error") or {}
                res: dict[str, Any] = {
                    "ok": False, "code": err_info.get("code", "POLICY_DENIED"),
                    "error": err_info.get("message", "Denied by policy."), "details": err_info.get("details", {}),
                }
            elif action in handlers:
                res = handlers[action](step)
            else:
                res = {"ok": False, "code": "UNKNOWN_BATCH_ACTION", "error": f"Unknown action '{action}'"}

            results.append({"step": idx, "action": action, **res})
            code = str(res.get("code") or "")
            if not res.get("ok") and (stop_on_error or code in BATCH_EARLY_STOP_CODES):
                return {"ok": False, "code": code or "BATCH_STEP_FAILED", "failed_step": idx, "results": results, "elapsed_ms": elapsed_ms(t0)}

        return {"ok": True, "steps_executed": len(results), "results": results, "elapsed_ms": elapsed_ms(t0)}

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
        dispatch: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "doctor": self.doctor,
            "snapshot": lambda a: self.snapshot({**a, "include_cursor": True} if include_cursor else a, debug=debug),
            "windows": self.list_windows_cmd,
            "launch": self.launch,
            "focus": self.focus_cmd,
            "close": self.close_cmd,
            "wait": self.wait_cmd,
            "clipboard": self.clipboard_cmd,
            "click": lambda a: self.click(a, debug=debug),
            "drag": lambda a: self.drag_cmd(a, debug=debug, with_hud=True),
            "type": lambda a: self.type_text(a, debug=debug),
            "fill": lambda a: self.fill(a, debug=debug),
            "hover": lambda a: self.hover(a, debug=debug),
            "select": lambda a: self.select_cmd(a, debug=debug),
            "press": lambda a: self.press_cmd(a, debug=debug),
            "hotkey": lambda a: self.hotkey_cmd(a, debug=debug),
            "scroll": lambda a: self.scroll(a, debug=debug),
            "extract": lambda a: self.extract(a, debug=debug),
            "uia_action": self.uia_action_cmd,
            "open_browser": self.open_browser_cmd,
            "navigate": lambda a: self.navigate_cmd(a, debug=debug),
            "back": self.back_cmd,
            "forward": self.forward_cmd,
            "reload": self.reload_cmd,
            "tabs": self.tabs_cmd,
            "new_tab": self.new_tab_cmd,
            "switch_tab": self.switch_tab_cmd,
            "close_tab": lambda a: self._call_browser("close_tab", a.get("target") if a.get("target") is not None else a.get("close"), cdp_port=a.get("cdp_port"), cdp_url=a.get("cdp_url")),
            "downloads": self.downloads_cmd,
            "context": self.context_cmd,
            "cdp_clipboard": self.cdp_clipboard_cmd,
            "eval": self.eval_cmd,
            "browser_screenshot": self.browser_screenshot_cmd,
            "terminal_run": self.terminal_run_cmd,
            "op_status": self.op_status_cmd,
            "op_list": lambda _a: self.terminal_mgr.op_list(),
            "op_cancel": self.op_cancel_cmd,
            "file_read": self.file_read_cmd,
            "file_write": self.file_write_cmd,
            "file_copy": self.file_copy_cmd,
            "file_move": self.file_move_cmd,
            "file_list": self.file_list_cmd,
            "events": self.events_cmd,
            "trace": lambda a: self.trace_cmd(a, req_id),
            "stats": self.stats_cmd,
            "recall_context": self.recall_context_cmd,
            "list_archives": self.list_archives_cmd,
            "compact": self.compact_cmd,
            "batch": lambda a: self.batch(a, debug=debug, policy=policy, approve_tools=approve_tools, request_id=req_id),
            "hud": self.hud_cmd,
        }
        handler = dispatch.get(cmd)
        return handler(args) if handler is not None else {"ok": False, "code": "UNKNOWN_COMMAND", "error": f"Unknown command: '{cmd}'"}

    def execute(self, cmd: str, args: dict[str, Any] | None = None, debug: bool = False) -> dict[str, Any]:
        """Execute a command through the v3.0.0 safety, state, ledger, idempotency, and audit pipeline."""
        t0 = time.perf_counter()
        raw_args = dict(args or {})
        eff_cmd = str(cmd or "").strip()

        # Preserve query request_id for audit `events`/`trace` (MCP emits `request_id` as filter/target)
        query_request_id: str | None = None
        if eff_cmd in ("events", "trace"):
            explicit = raw_args.get("target_request_id") or raw_args.get("filter_request_id")
            if explicit is not None:
                query_request_id = str(explicit).strip() or None
                req_id = str(raw_args.get("request_id") or "").strip() or new_request_id()
            else:
                if raw_args.get("request_id") is not None:
                    query_request_id = str(raw_args.get("request_id")).strip() or None
                req_id = new_request_id()
        else:
            req_id = str(raw_args.get("request_id") or "").strip() or new_request_id()

        policy = str(raw_args.get("policy") or "auto").strip().lower()
        approve_tools = bool(raw_args.get("approve_tools", False))
        raw_idem, raw_state_id = raw_args.get("idempotency_key"), raw_args.get("state_id")
        idempotency_key = (str(raw_idem).strip() or None) if raw_idem is not None else None
        state_id = (str(raw_state_id).strip() or None) if raw_state_id is not None else None
        include_cursor = bool(raw_args.get("include_cursor", False))
        eff_debug = bool(debug or raw_args.get("debug", False))

        cmd_args = {k: v for k, v in raw_args.items() if k not in REQUEST_CONTROL_KEYS}
        if eff_cmd == "events" and query_request_id is not None:
            cmd_args["filter_request_id"] = query_request_id
        elif eff_cmd == "trace" and query_request_id is not None:
            cmd_args["target_request_id"] = query_request_id

        if eff_cmd == "double_click":
            eff_cmd, cmd_args["clicks"] = "click", 2
        elif eff_cmd == "right_click":
            eff_cmd, cmd_args["button"] = "click", "right"

        policy_cmd = eff_cmd
        if eff_cmd == "terminal_run":
            t_act = str(cmd_args.get("action") or "run").strip().lower()
            if t_act in ("status", "list", "cancel"):
                policy_cmd = f"op_{t_act}"

        risk = classify_action(policy_cmd, cmd_args)
        is_mutating = risk in (RISK_MUTATING, RISK_UNCERTAIN)
        fin = dict(t0=t0, req_id=req_id, cmd=eff_cmd, risk=risk, policy=policy, state_id=state_id, idempotency_key=idempotency_key, args=cmd_args)

        denied = check_policy(policy_cmd, cmd_args, policy=policy, approve_tools=approve_tools, request_id=req_id)
        if denied is not None:
            return self._finish_envelope(**fin, envelope=denied)

        reserved_idem = False
        if idempotency_key is not None:
            fp_args = dict(cmd_args)
            if state_id is not None:
                fp_args["state_id"] = state_id
            if eff_cmd == "snapshot" and include_cursor:
                fp_args["include_cursor"] = True
            idem_status, stored = self.idempotency_store.reserve(idempotency_key, fingerprint_request(policy_cmd, fp_args))
            if idem_status == "replay" and stored is not None:
                return self._finish_envelope(**fin, envelope=stored, replayed=True)
            if idem_status == "conflict" and stored is not None:
                return self._finish_envelope(**fin, envelope={**stored, "request_id": req_id})
            if idem_status == "in_progress":
                inprog = err_envelope("IDEMPOTENCY_IN_PROGRESS", f"Request with idempotency key '{idempotency_key}' is currently in progress.", request_id=req_id, details={"idempotency_key": idempotency_key})
                return self._finish_envelope(**fin, envelope=inprog)
            reserved_idem = True

        warnings_out: list[dict[str, Any]] = []
        state_err: dict[str, Any] | None = None
        if state_id is not None:
            rec = self.state_guard.get(state_id)
            if rec is None:
                _, state_err = self.state_guard.verify(state_id, request_id=req_id)
            else:
                state_err = self._verify_state_record(state_id, rec, req_id, cmd_args, ref=str(cmd_args["ref"]) if cmd_args.get("ref") else None)
        elif cmd_args.get("ref") and (is_mutating or eff_cmd == "uia_action"):
            ref_str = str(cmd_args["ref"])
            ref_rec = self.state_guard.get_ref_state(ref_str)
            if ref_rec is not None:
                state_err = self._verify_state_record(ref_rec.state_id, ref_rec, req_id, cmd_args, ref=ref_str)
        elif eff_cmd == "drag" or (eff_cmd == "click" and cmd_args.get("x") is not None and cmd_args.get("y") is not None):
            sc_warn = self._check_raw_coord_warning(cmd_args)
            if sc_warn is not None:
                warnings_out.append(sc_warn)

        if state_err is not None:
            if reserved_idem and idempotency_key is not None:
                self.idempotency_store.fail_release(idempotency_key)
            return self._finish_envelope(**fin, envelope=state_err)

        prev_owner = getattr(self._req_ctx, "owner", None)
        self._req_ctx.owner = req_id
        try:
            with self.held_input_ledger.guard_owner(req_id, tier4_lowlevel.release_input_item):
                raw_res = self._run_command_inner(
                    eff_cmd, cmd_args, debug=eff_debug, policy=policy,
                    approve_tools=approve_tools, req_id=req_id, include_cursor=include_cursor,
                )
            envelope = normalize_to_v3(raw_res, request_id=req_id, warnings=warnings_out or None)
        except KeyboardInterrupt:
            envelope = err_envelope("USER_INTERRUPT", "Operation interrupted by user.", request_id=req_id, uncertain=is_mutating, warnings=warnings_out or None)
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            code = "USER_INTERRUPT" if (type(exc).__name__ == "UserInterrupt" or "USER_INTERRUPT" in msg) else "INTERNAL_ERROR"
            envelope = err_envelope(code, msg, request_id=req_id, uncertain=is_mutating, details={"exception_type": type(exc).__name__}, warnings=warnings_out or None)
        finally:
            self._req_ctx.owner = prev_owner

        if reserved_idem and idempotency_key is not None:
            try:
                self.idempotency_store.complete(idempotency_key, envelope)
            except Exception:
                pass
        return self._finish_envelope(**fin, envelope=envelope)

    def dispatch(self, cmd: str, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        """Dispatch command through the strict v3.0.0 execute() pipeline."""
        return self.execute(cmd, args, debug=debug)
