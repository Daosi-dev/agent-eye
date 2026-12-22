"""Tier 5 terminal/file ops, audit queries, context archive, doctor, and HUD control."""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from typing import Any

from scripts.contracts import SCHEMA_VERSION, ok_envelope
from scripts.engines import tier2_uia, tier25_ocr, tier4_lowlevel, tier5_terminal
from scripts.router.helpers import (
    check_uipi_access,
    classify_window,
    elapsed_ms,
    find_windows,
    get_tier1_browser,
    hud_funcs,
    poll_for_window,
    safe_list_monitors,
)
from scripts.win32_core import (
    close_window_safe,
    enable_dpi_awareness,
    get_desktop_environment,
    get_process_integrity_level,
)


class RouterOpsMixin:
    """HUD cache, diagnostics, terminal/file ops, audit endpoints, and context archiving."""

    def _invalidate_hud_cache(self) -> None:
        with self._hud_lock:
            self._hud_cache_mtime_ns = None
            self._hud_cache_info = None

    def _get_hud_info_cached(self) -> dict[str, Any] | None:
        """Read hud.json cached by mtime so hot-path actions avoid repeated disk JSON parses."""
        get_path, read_info, _, _, _ = hud_funcs()
        if get_path is None or read_info is None:
            return None
        hud_path = get_path()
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

        info = read_info()
        with self._hud_lock:
            self._hud_cache_path = path_str
            self._hud_cache_mtime_ns = mtime_ns
            self._hud_cache_info = info
        return info

    def _hud(self, debug: bool, payload: dict[str, Any]) -> None:
        _, _, send_event, start_proc, _ = hud_funcs()
        if send_event is None or start_proc is None:
            return
        if debug:
            if not self._get_hud_info_cached():
                start_proc()
                self._invalidate_hud_cache()
            send_event(payload)
        elif self._get_hud_info_cached():
            send_event(payload)

    def hud_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "status"))
        if action == "status":
            info = self._get_hud_info_cached()
            return {"ok": True, "running": bool(info), **(info or {})}
        _, _, send_event, start_proc, stop_proc = hud_funcs()
        if start_proc is None or stop_proc is None or send_event is None:
            return {"ok": False, "code": "INTERNAL_ERROR", "error": "HUD module is unavailable in this environment."}
        if action == "on":
            res = start_proc()
            self._invalidate_hud_cache()
            return res
        if action == "off":
            res = stop_proc()
            self._invalidate_hud_cache()
            return res
        if action == "demo":
            res = start_proc()
            self._invalidate_hud_cache()
            send_event(
                {
                    "tier": "HUD DEMO: ALL TIERS READY",
                    "points": [[120, 120], [240, 160], [380, 210], [500, 260]],
                    "click": [500, 260],
                }
            )
            return res
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown hud action: '{action}'"}

    def doctor(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        req = args or {}
        browser = get_tier1_browser()
        if browser is not None:
            browsers = browser.discover_browsers()
            cdp = browser.find_cdp_endpoint(cdp_port=req.get("cdp_port"), cdp_url=req.get("cdp_url"))
            pool_stats = browser.CDP_POOL.stats() if hasattr(browser, "CDP_POOL") else {}
        else:
            browsers, cdp, pool_stats = [], None, {}
        try:
            ocr_info = tier25_ocr.get_ocr_worker().get_info()
        except Exception as exc:
            ocr_info = {"ok": False, "code": "OCR_UNAVAILABLE", "error": str(exc)}
        rid, integrity = get_process_integrity_level(None)
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "integrity_tag": self.integrity_tag,
            "dpi_awareness": enable_dpi_awareness(),
            "integrity": integrity,
            "integrity_rid": rid,
            "monitors": safe_list_monitors(),
            "browsers_installed": browsers,
            "cdp_active": bool(cdp),
            "cdp_port": cdp["port"] if cdp else None,
            "cdp_pool": pool_stats,
            "uia_available": tier2_uia.check_uia_available(),
            "winrt_ocr": ocr_info,
            "desktop_environment": get_desktop_environment(),
            "hud_active": bool(self._get_hud_info_cached()),
            "held_inputs": self.held_input_ledger.snapshot(),
            "audit_stats": self.audit_store.stats(),
            "state_guard_stats": self.state_guard.stats(),
            "active_operations": self.terminal_mgr.op_list(),
            "elapsed_ms": elapsed_ms(t0),
        }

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
        return self.terminal_mgr.op_status(op_id, offset=int(args.get("offset", 0)), limit=int(args.get("limit", 6000)))

    def op_cancel_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        op_id = str(args.get("operation_id") or "").strip()
        if not op_id:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --operation-id."}
        return self.terminal_mgr.op_cancel(op_id)

    def file_read_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return tier5_terminal.file_read(
            str(args.get("path") or ""),
            base_dir=args.get("base_dir"),
            offset=int(args.get("offset", 0)),
            limit=int(args.get("limit", 65536)),
            encoding=str(args.get("encoding") or "utf-8"),
        )

    def file_write_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return tier5_terminal.file_write(
            str(args.get("path") or ""),
            str(args.get("content", "")),
            base_dir=args.get("base_dir"),
            overwrite=bool(args.get("overwrite", False)),
            mkdirs=bool(args.get("mkdirs", False)),
            encoding=str(args.get("encoding") or "utf-8"),
        )

    def file_copy_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return tier5_terminal.file_copy(
            str(args.get("src") or ""),
            str(args.get("dst") or ""),
            base_dir=args.get("base_dir"),
            overwrite=bool(args.get("overwrite", False)),
        )

    def file_move_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return tier5_terminal.file_move(
            str(args.get("src") or ""),
            str(args.get("dst") or ""),
            base_dir=args.get("base_dir"),
            overwrite=bool(args.get("overwrite", False)),
        )

    def file_list_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return tier5_terminal.file_list(
            str(args.get("path") or "."),
            base_dir=args.get("base_dir"),
            max_entries=int(args.get("max_entries", 200)),
        )

    def events_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self.audit_store.events(
            after_seq=int(args.get("after_seq", 0)),
            limit=int(args.get("limit", 100)),
            cmd=args.get("cmd"),
            ok=args.get("ok"),
            request_id=args.get("filter_request_id"),
        )
        return {"ok": True, **res}

    def trace_cmd(self, args: dict[str, Any], req_id: str) -> dict[str, Any]:
        target_rid = str(args.get("target_request_id") or "").strip()
        if not target_rid:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide target_request_id for trace."}
        return ok_envelope(self.audit_store.trace(target_rid), request_id=req_id)

    def stats_cmd(self, _args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, **self.audit_store.stats()}

    def list_archives_cmd(self, _args: dict[str, Any]) -> dict[str, Any]:
        items = self.context_archive.list_archives()
        return {"ok": True, "archives": items, "count": len(items)}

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
            return {"ok": False, "code": msg if msg in ("PATH_TRAVERSAL_BLOCKED", "SYMLINK_BLOCKED") else "INVALID_PATH", "error": msg}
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

    def list_windows_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        enriched: list[dict[str, Any]] = []
        for w in find_windows(title_query=args.get("title"), process_query=args.get("process"), visible_only=True):
            if not w.get("title") and not w.get("process_name"):
                continue
            uipi = check_uipi_access(int(w["hwnd"]))
            enriched.append({**w, "category": classify_window(w), "integrity": uipi.get("target_label", "unknown"), "uipi_allowed": bool(uipi.get("allowed", True))})
        return {"ok": True, "count": len(enriched), "windows": enriched, "elapsed_ms": elapsed_ms(t0)}

    def launch(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        target = str(args.get("target", "")).strip()
        if not target:
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --target executable path or name."}
        extra = shlex.split(str(args.get("args", "")), posix=(os.name != "nt")) if args.get("args") else []
        popen_kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        popen_kw["creationflags" if os.name == "nt" else "start_new_session"] = 0x00000200 if os.name == "nt" else True
        try:
            proc = subprocess.Popen([target, *extra], **popen_kw)
        except OSError as exc:
            return {"ok": False, "code": "LAUNCH_FAILED", "error": str(exc)}
        matched = poll_for_window(str(args["wait_title"]), int(args.get("timeout_ms", 4000))) if args.get("wait_title") else None
        return {"ok": True, "pid": proc.pid, "target": target, "window": matched, "elapsed_ms": elapsed_ms(t0)}

    def focus_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        hwnd = int(args.get("hwnd") or 0) or int(self._resolve_target(args.get("title")).get("hwnd") or 0)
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
        window_q, text_q = args.get("window"), args.get("text")
        selector_q, url_q = args.get("selector"), args.get("url") or args.get("url_contains")
        monitor, timeout_ms = int(args.get("monitor", 0)), int(args.get("timeout_ms", 3000))
        cdp_port, cdp_url = args.get("cdp_port"), args.get("cdp_url")
        if not (window_q or text_q or selector_q or url_q):
            return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --window, --text, --selector, or --url to wait for."}
        browser = get_tier1_browser()
        if selector_q or url_q:
            return self._call_browser("wait_for", selector=selector_q, text=text_q, url_contains=url_q, timeout_ms=timeout_ms, cdp_port=cdp_port, cdp_url=cdp_url)
        if text_q and not window_q and browser is not None and (cdp_port is not None or cdp_url is not None):
            return browser.wait_for(text=str(text_q), timeout_ms=timeout_ms, cdp_port=cdp_port, cdp_url=cdp_url)

        deadline = time.perf_counter() + (timeout_ms / 1000.0)
        while time.perf_counter() < deadline:
            if window_q and not text_q:
                found = find_windows(title_query=str(window_q), visible_only=True)
                if found:
                    return {"ok": True, "window": found[0], "elapsed_ms": elapsed_ms(t0)}
            if text_q:
                probe = tier25_ocr.find_text_on_screen(str(text_q), window_title=window_q, monitor_index=monitor)
                if probe.get("code") == "DESKTOP_CAPTURE_UNAVAILABLE":
                    return probe
                if probe.get("ok"):
                    return {"ok": True, "matched_text": probe.get("matched_text"), "center_phys": probe.get("center_phys"), "elapsed_ms": elapsed_ms(t0)}
            time.sleep(0.06)
        return {"ok": False, "code": "WAIT_TIMEOUT", "error": f"Timed out after {timeout_ms}ms waiting for target.", "elapsed_ms": elapsed_ms(t0)}

    def clipboard_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "get")).lower()
        if action == "get":
            has_txt, val = tier4_lowlevel.get_clipboard_text()
            return {"ok": True, "has_text": has_txt, "text": val}
        if action == "set":
            return {"ok": tier4_lowlevel.set_clipboard_text(str(args.get("text", "")))}
        if action == "clear":
            return {"ok": tier4_lowlevel.set_clipboard_text(None)}
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown clipboard action '{action}'"}
