"""Agent-Eye v3.0.0 integration tests across browser, UIA/vision/win32, router, daemon, and CLI."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

from scripts import bridge_daemon, cli, win32_core
from scripts.contracts import exit_code_for, is_v3_envelope
from scripts.engines import tier1_browser, tier2_uia, tier3_vision, tier4_lowlevel
from scripts.fallback_router import FallbackRouter


# ---------------------------------------------------------------------------
# Fake CDP WebSocket helper for tier1_browser v3 tests
# ---------------------------------------------------------------------------

class _FakeCDPWS:
    def __init__(self, handler: Any, events: list[dict[str, Any]] | None = None) -> None:
        self._handler = handler
        self._queue: list[str] = [json.dumps(ev) for ev in (events or [])]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def send(self, raw: str) -> None:
        req = json.loads(raw)
        method = req["method"]
        params = req.get("params") or {}
        self.calls.append((method, params))
        result = self._handler(method, params)
        if isinstance(result, dict) and "__cdp_error__" in result:
            resp = {"id": req["id"], "error": {"message": result["__cdp_error__"]}}
        else:
            resp = {"id": req["id"], "result": result if result is not None else {}}
        self._queue.append(json.dumps(resp))

    def recv(self, timeout: float = 1.0) -> str:
        if not self._queue:
            raise TimeoutError("no more messages")
        return self._queue.pop(0)

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# 1. tier1_browser v3: DownloadTracker, BrowserContextTracker, Clipboard, nav_gen
# ---------------------------------------------------------------------------

def test_tier1_browser_download_tracker_and_events(tmp_path: Path) -> None:
    tier1_browser.close_cdp_pool()
    try:
        tracker = tier1_browser.DownloadTracker()
        tracker.set_download_dir(str(tmp_path), behavior="allow")
        tracker.handle_cdp_event(
            "Browser.downloadWillBegin",
            {
                "guid": "dl-1",
                "url": "https://example.com/file.zip",
                "suggestedFilename": "../../evil.zip",
            },
        )
        tracker.handle_cdp_event(
            "Browser.downloadProgress",
            {"guid": "dl-1", "state": "inProgress", "receivedBytes": 50, "totalBytes": 200},
        )
        prog = tracker.progress("dl-1")
        assert prog["ok"] is True
        assert prog["progress_pct"] == 25.0
        # Path traversal sanitized to basename
        assert Path(prog["target_path"]).name == "evil.zip"

        tracker.handle_cdp_event(
            "Browser.downloadProgress",
            {"guid": "dl-1", "state": "completed", "receivedBytes": 200, "totalBytes": 200},
        )
        rec = tracker.get("dl-1")
        assert rec is not None and rec["state"] == "completed" and rec["progress_pct"] == 100.0
        assert tracker.progress("missing")["code"] == "DOWNLOAD_NOT_FOUND"
        assert tracker.summary()["count"] == 1
        assert len(tracker.list_downloads()) == 1

        # Older Chromium Page.setDownloadBehavior fallback & event routing
        def _handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
            if method == "Browser.setDownloadBehavior":
                return {"__cdp_error__": "'Browser.setDownloadBehavior' wasn't found"}
            return {}

        ws = _FakeCDPWS(
            _handler,
            events=[
                {"method": "Page.downloadWillBegin", "params": {"guid": "dl-2", "url": "https://e.com/a.pdf", "suggestedFilename": "a.pdf"}},
                {"method": "Page.downloadProgress", "params": {"guid": "dl-2", "state": "inProgress", "receivedBytes": 10, "totalBytes": 40}},
            ],
        )
        ws_url = "ws://127.0.0.1:9222/devtools/page/DL"
        with patch("scripts.engines.tier1_browser.ws_connect", return_value=ws):
            res = tier1_browser.set_download_dir(str(tmp_path), cdp_url=ws_url)
            assert res["ok"] is True
            assert any(m == "Page.setDownloadBehavior" for m, _ in ws.calls)
            listed = tier1_browser.list_downloads()
            assert any(item["guid"] == "dl-2" and item["progress_pct"] == 25.0 for item in listed["items"])
    finally:
        tier1_browser.close_cdp_pool()


def test_tier1_browser_contexts_clipboard_and_nav_generation() -> None:
    tier1_browser.close_cdp_pool()
    try:
        state = {"contexts": ["ctx_1"], "clip_allowed": True, "url": "https://example.com/a"}

        def _handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
            if method == "Target.createBrowserContext":
                state["contexts"].append("ctx_2")
                return {"browserContextId": "ctx_2"}
            if method == "Target.getBrowserContexts":
                return {"browserContextIds": list(state["contexts"])}
            if method == "Target.disposeBrowserContext":
                cid = params["browserContextId"]
                state["contexts"] = [c for c in state["contexts"] if c != cid]
                return {}
            if method == "Target.createTarget":
                return {"targetId": "T_ISO"}
            if method == "Browser.grantPermissions":
                return {}
            if method == "Runtime.evaluate":
                expr = str(params.get("expression", ""))
                if "readText" in expr:
                    if not state["clip_allowed"]:
                        return {"result": {"value": {"ok": False, "error_name": "NotAllowedError", "error": "Read permission denied"}}}
                    return {"result": {"value": {"ok": True, "text": "hello-clip"}}}
                if "writeText" in expr:
                    if not state["clip_allowed"]:
                        return {"result": {"value": {"ok": False, "error_name": "NotAllowedError", "error": "Write permission denied"}}}
                    return {"result": {"value": {"ok": True}}}
                if "INTERACTIVE_SEL" in expr:
                    return {"result": {"value": {"url": state["url"], "title": "T", "total_found": 0, "elements": []}}}
                if "hasWidget" in expr:
                    return {"result": {"value": {"title": "T", "body": "", "iframes": "", "hasWidget": False, "url": state["url"]}}}
                if "location.href" in expr:
                    return {"result": {"value": {"url": state["url"], "title": "T"}}}
                if expr == "document.readyState":
                    return {"result": {"value": "complete"}}
                return {"result": {"value": "https://example.com"}}
            if method == "Page.navigate":
                state["url"] = str(params.get("url"))
                return {"frameId": "F1"}
            if method == "Page.getNavigationHistory":
                return {"currentIndex": 1, "entries": [{"id": 1, "url": "https://example.com/0"}, {"id": 2, "url": state["url"]}, {"id": 3, "url": "https://example.com/2"}]}
            return {}

        ws = _FakeCDPWS(_handler)
        ws_url = "ws://127.0.0.1:9222/devtools/page/CTX1"
        with patch("scripts.engines.tier1_browser.ws_connect", return_value=ws):
            c_res = tier1_browser.create_browser_context(dispose_on_detach=True, cdp_url=ws_url)
            assert c_res["ok"] is True and c_res["browser_context_id"] == "ctx_2"
            assert "ctx_2" in tier1_browser.list_browser_contexts(cdp_url=ws_url)["context_ids"]
            assert tier1_browser.close_browser_context("ctx_2", cdp_url=ws_url)["ok"] is True
            assert "ctx_2" not in tier1_browser.list_browser_contexts(cdp_url=ws_url)["context_ids"]

            # Strict clipboard ok + permission denied (no Input.insertText fallback)
            assert tier1_browser.cdp_clipboard_get(cdp_url=ws_url)["text"] == "hello-clip"
            assert tier1_browser.cdp_clipboard_set("abc", cdp_url=ws_url)["ok"] is True
            state["clip_allowed"] = False
            g_err = tier1_browser.cdp_clipboard_get(cdp_url=ws_url)
            s_err = tier1_browser.cdp_clipboard_set("abc", cdp_url=ws_url)
            assert g_err["ok"] is False and g_err["code"] == "CLIPBOARD_PERMISSION_DENIED"
            assert s_err["ok"] is False and s_err["code"] == "CLIPBOARD_PERMISSION_DENIED"
            assert not any(m == "Input.insertText" for m, _ in ws.calls)

            # nav_generation increments on snapshot/navigate/back/forward/reload
            g0 = tier1_browser.get_nav_generation(ws_url)
            snap = tier1_browser.snapshot_dom(cdp_url=ws_url)
            g1 = tier1_browser.get_nav_generation(ws_url)
            assert snap["nav_generation"] == g1 and g1 > g0
            tier1_browser.navigate("https://example.com/b", cdp_url=ws_url)
            g2 = tier1_browser.get_nav_generation(ws_url)
            assert g2 > g1
            tier1_browser.back(cdp_url=ws_url)
            g3 = tier1_browser.get_nav_generation(ws_url)
            assert g3 > g2
            tier1_browser.forward(cdp_url=ws_url)
            g4 = tier1_browser.get_nav_generation(ws_url)
            assert g4 > g3
            tier1_browser.reload(cdp_url=ws_url)
            assert tier1_browser.get_nav_generation(ws_url) > g4
    finally:
        tier1_browser.close_cdp_pool()


# ---------------------------------------------------------------------------
# 2. win32_core, tier2_uia execute_uia_pattern, tier3_vision hash & cursor
# ---------------------------------------------------------------------------

def test_win32_core_v3_helpers_safe_on_current_platform() -> None:
    g1 = win32_core.get_process_generation(100, pid=200, runtime_id="42,1")
    g2 = win32_core.get_process_generation(100, pid=200, runtime_id="42,2")
    assert len(g1) == 24 and g1 != g2
    assert isinstance(win32_core.get_process_creation_time(0), int)
    assert win32_core.get_dwm_extended_frame_bounds(0) is None
    hit = win32_core.hit_test_point(10, 10)
    assert isinstance(hit, dict)
    img = Image.new("RGB", (64, 64), (10, 20, 30))
    out_img, meta = win32_core.compose_cursor_on_image(img, 0, 0)
    assert out_img is not None and isinstance(meta, dict) and "composed" in meta


def test_tier2_uia_serializers_and_execute_uia_pattern_validations() -> None:
    assert tier2_uia.serialize_toggle_state(0) == "off"
    assert tier2_uia.serialize_toggle_state(1) == "on"
    assert tier2_uia.serialize_toggle_state(2) == "indeterminate"
    assert tier2_uia.serialize_expand_collapse_state(0) == "collapsed"
    assert tier2_uia.serialize_expand_collapse_state(1) == "expanded"
    assert tier2_uia.serialize_expand_collapse_state(2) == "partially_expanded"
    assert tier2_uia.serialize_expand_collapse_state(3) == "leaf"

    class _PatQI:
        def __init__(self, obj: Any) -> None:
            self._obj = obj

        def QueryInterface(self, _iface: Any) -> Any:
            return self._obj

    class _MockEl:
        def __init__(self, patterns: dict[int, Any], *, enabled: bool = True, focusable: bool = True, rid: tuple[int, ...] = (1, 2)) -> None:
            self._patterns = patterns
            self.CurrentIsEnabled = enabled
            self.CurrentIsKeyboardFocusable = focusable
            self._rid = rid
            self.focused = False

        def GetCurrentPattern(self, pid: int) -> Any:
            p = self._patterns.get(pid)
            return _PatQI(p) if p is not None else None

        def GetCurrentPropertyValue(self, prop_id: int) -> Any:
            if prop_id == tier2_uia.UIA_IS_ENABLED_PROPERTY_ID:
                return self.CurrentIsEnabled
            if prop_id == tier2_uia.UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID:
                return self.CurrentIsKeyboardFocusable
            if prop_id == tier2_uia.UIA_RUNTIME_ID_PROPERTY_ID:
                return self._rid
            return None

        def SetFocus(self) -> None:
            self.focused = True

    mod = SimpleNamespace(
        IUIAutomationInvokePattern=object,
        IUIAutomationTogglePattern=object,
        IUIAutomationSelectionItemPattern=object,
        IUIAutomationExpandCollapsePattern=object,
        IUIAutomationValuePattern=object,
        IUIAutomationRangeValuePattern=object,
        IUIAutomationScrollPattern=object,
    )

    # Read-only ValuePattern refused
    ro_val = SimpleNamespace(CurrentIsReadOnly=True, SetValue=lambda _v: None)
    r_ro = tier2_uia._execute_pattern_on_element(_MockEl({tier2_uia.UIA_VALUE_PATTERN_ID: ro_val}), mod, "set_text", value="abc")
    assert r_ro["ok"] is False and r_ro["code"] == "UIA_VALUE_UNSUPPORTED"

    # RangeValue validation: NaN, out-of-bounds, bool, bad SmallChange, valid increment
    rv_vals: list[float] = []
    rv = SimpleNamespace(
        CurrentIsReadOnly=False,
        CurrentMinimum=0.0,
        CurrentMaximum=10.0,
        CurrentSmallChange=2.0,
        CurrentValue=9.0,
        SetValue=lambda v: rv_vals.append(v),
    )
    el_rv = _MockEl({tier2_uia.UIA_RANGE_VALUE_PATTERN_ID: rv})
    assert tier2_uia._execute_pattern_on_element(el_rv, mod, "set_value", value=float("nan"))["code"] == "INVALID_VALUE"
    assert tier2_uia._execute_pattern_on_element(el_rv, mod, "set_value", value=99.0)["code"] == "INVALID_VALUE"
    assert tier2_uia._execute_pattern_on_element(el_rv, mod, "set_value", value=True)["code"] == "INVALID_VALUE"
    r_inc = tier2_uia._execute_pattern_on_element(el_rv, mod, "increment")
    assert r_inc["ok"] is True and r_inc["value"] == 10.0 and rv_vals[-1] == 10.0

    rv_bad_step = SimpleNamespace(CurrentIsReadOnly=False, CurrentMinimum=0.0, CurrentMaximum=10.0, CurrentSmallChange=0.0, CurrentValue=5.0, SetValue=lambda _v: None)
    assert tier2_uia._execute_pattern_on_element(_MockEl({tier2_uia.UIA_RANGE_VALUE_PATTERN_ID: rv_bad_step}), mod, "increment")["code"] == "UIA_INVALID_STEP"

    # Leaf expand/collapse rejected
    leaf = SimpleNamespace(CurrentExpandCollapseState=3, Expand=lambda: None, Collapse=lambda: None)
    assert tier2_uia._execute_pattern_on_element(_MockEl({tier2_uia.UIA_EXPAND_COLLAPSE_PATTERN_ID: leaf}), mod, "expand")["code"] == "UIA_PATTERN_UNSUPPORTED"

    # Non-scrollable ScrollPattern rejected
    noscroll = SimpleNamespace(CurrentVerticallyScrollable=False, CurrentHorizontallyScrollable=False, Scroll=lambda _h, _v: None)
    assert tier2_uia._execute_pattern_on_element(_MockEl({tier2_uia.UIA_SCROLL_PATTERN_ID: noscroll}), mod, "scroll_down")["code"] == "UIA_PATTERN_UNSUPPORTED"

    # Live focus re-check refuses disabled or non-focusable element
    el_disabled = _MockEl({}, enabled=False, focusable=True)
    assert tier2_uia._execute_pattern_on_element(el_disabled, mod, "focus")["code"] == "UIA_NOT_FOCUSABLE"
    el_ok = _MockEl({}, enabled=True, focusable=True)
    assert tier2_uia._execute_pattern_on_element(el_ok, mod, "focus")["ok"] is True and el_ok.focused is True

    # execute_uia_pattern detects PROCESS_GENERATION_MISMATCH and STALE_STATE on cached ref
    tier2_uia.UIA_REF_CACHE.clear()
    tier2_uia.UIA_REF_CACHE.set(
        "e1",
        {"ref": "e1", "hwnd": 555, "process_generation": "gen_old", "runtime_id": (1, 2)},
        element=el_ok,
        ttl_s=60.0,
    )
    assert tier2_uia.execute_uia_pattern("e1", "focus", hwnd=999)["code"] == "STALE_STATE"
    assert tier2_uia.execute_uia_pattern("e1", "focus", expected_process_generation="gen_new")["code"] == "PROCESS_GENERATION_MISMATCH"
    assert tier2_uia.execute_uia_pattern("e999", "invoke")["code"] == "REF_NOT_FOUND"
    assert tier2_uia.execute_uia_pattern("e1", "bogus_op")["code"] == "INVALID_ACTION"


def test_tier3_vision_screen_hash_and_include_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    img_a = Image.new("RGB", (320, 180), (15, 25, 35))
    img_b = Image.new("RGB", (320, 180), (200, 30, 30))
    ha = tier3_vision.compute_screen_hash(img_a)
    hb = tier3_vision.compute_screen_hash(img_b)
    assert len(ha) == 24 and ha == tier3_vision.compute_screen_hash(img_a) and ha != hb

    fake_mons = [{"index": 0, "left": 0, "top": 0, "right": 320, "bottom": 180, "width": 320, "height": 180, "is_primary": True}]
    with (
        patch("scripts.engines.tier3_vision.list_monitors", return_value=fake_mons),
        patch("scripts.engines.tier3_vision.get_monitor", return_value=fake_mons[0]),
        patch("scripts.engines.tier3_vision.capture_region_pil", return_value=img_a),
        patch("scripts.win32_core.compose_cursor_on_image", return_value=(img_b, {"composed": True, "x": 10, "y": 20})) as mock_comp,
    ):
        r_no_cur = tier3_vision.snapshot(monitor_index=0, grid=False, include_cursor=False)
        r_cur = tier3_vision.snapshot(monitor_index=0, grid=False, include_cursor=True)
        assert r_no_cur["screen_hash"] == ha
        assert "cursor" not in r_no_cur
        # Hash is computed pre-cursor overlay so cursor motion alone does not change screen_hash!
        assert r_cur["screen_hash"] == ha
        assert r_cur["cursor"] == {"composed": True, "x": 10, "y": 20}
        mock_comp.assert_called_once()


# ---------------------------------------------------------------------------
# 3. FallbackRouter v3 Pipeline
# ---------------------------------------------------------------------------

def test_router_v3_state_checks_raw_coord_warning_trace_and_interrupt(tmp_path: Path) -> None:
    router = FallbackRouter(integrity_tag="medium", state_dir=tmp_path)
    try:
        # 1. Explicit state_id & bound ref verification (PROCESS_GENERATION_MISMATCH)
        rec = router.state_guard.issue("uia", window_hwnd=77, pid=88, process_generation="gen_a", ttl_s=60.0)
        router.state_guard.bind_ref("e1", rec.state_id)
        with patch("scripts.fallback_router.get_window_info", return_value={"hwnd": 77, "pid": 88, "process_generation": "gen_b"}):
            stale_ref = router.execute("click", {"ref": "e1"})
            assert is_v3_envelope(stale_ref) and stale_ref["ok"] is False
            assert stale_ref["error"]["code"] == "PROCESS_GENERATION_MISMATCH"
            assert exit_code_for(stale_ref) == 3

            stale_sid = router.execute("click", {"state_id": rec.state_id, "x": 10, "y": 10})
            assert stale_sid["ok"] is False and stale_sid["error"]["code"] == "STALE_STATE" or stale_sid["error"]["code"] == "PROCESS_GENERATION_MISMATCH"

        # 2. Raw-coord click emits non-blocking SCREEN_CHANGED warning when hwnd changed
        router.state_guard.issue("vision", window_hwnd=101, process_generation="gen_v1", screen_hash="h1", ttl_s=60.0)
        with (
            patch("scripts.fallback_router.get_foreground_window", return_value=202),
            patch("scripts.fallback_router.get_window_info", return_value={"hwnd": 202, "pid": 500, "process_generation": "gen_v2"}),
            patch("scripts.engines.tier3_vision.click_vision", return_value={"ok": True, "tier": "tier3_vision", "phys_xy": [10, 20]}),
        ):
            raw_click = router.execute("click", {"x": 100, "y": 200})
            assert raw_click["ok"] is True
            assert any(w["code"] == "SCREEN_CHANGED" for w in raw_click["warnings"])

        # 3. trace preserves data.request_id separately from envelope request_id
        doc = router.execute("doctor", {"request_id": "trace_target_01"})
        assert doc["ok"] is True and doc["data"]["schema_version"] == "3.0.0"
        assert "held_inputs" in doc["data"]
        assert "audit_stats" in doc["data"]
        assert "state_guard_stats" in doc["data"]
        assert "active_operations" in doc["data"]

        tr = router.execute("trace", {"request_id": "trace_target_01"})
        assert is_v3_envelope(tr) and tr["ok"] is True
        assert tr["data"]["request_id"] == "trace_target_01"
        assert tr["request_id"] != "trace_target_01"
        assert tr["data"]["count"] == 1

        # 4. batch early-stop on POLICY_DENIED / STALE_STATE / UNCERTAIN_ACTION even with continue_on_error=True
        pol_batch = router.execute(
            "batch",
            {
                "policy": "strict",
                "approve_tools": False,
                "continue_on_error": True,
                "steps": [{"action": "sleep", "ms": 1}, {"action": "click", "x": 1, "y": 1}, {"action": "sleep", "ms": 1}],
            },
        )
        assert pol_batch["ok"] is False and pol_batch["error"]["code"] == "POLICY_DENIED"

        # Step returning STALE_STATE / UNCERTAIN_ACTION stops even with continue_on_error=True
        with patch.object(router, "click", return_value={"ok": False, "code": "STALE_STATE", "error": "stale"}):
            st_batch = router.execute(
                "batch",
                {
                    "continue_on_error": True,
                    "steps": [{"action": "click", "ref": "e1"}, {"action": "sleep", "ms": 1}],
                },
            )
            assert st_batch["ok"] is False and st_batch["error"]["code"] == "STALE_STATE"
            assert len(st_batch["error"]["details"]["results"]) == 1

        with patch.object(router, "click", return_value={"ok": False, "code": "UNCERTAIN_ACTION", "error": "unc"}):
            unc_batch = router.execute(
                "batch",
                {
                    "continue_on_error": True,
                    "steps": [{"action": "click", "ref": "e1"}, {"action": "sleep", "ms": 1}],
                },
            )
            assert unc_batch["ok"] is False and unc_batch["error"]["code"] == "UNCERTAIN_ACTION"
            assert len(unc_batch["error"]["details"]["results"]) == 1

        # 5. USER_INTERRUPT marks mutating op uncertain=True (exit 2) and releases held inputs LIFO
        released: list[tuple[str, int | str]] = []

        def _interrupt_click(_args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
            owner = router._req_ctx.owner
            router.held_input_ledger.key_down(owner, "ctrl")
            router.held_input_ledger.mouse_down(owner, "left")
            raise KeyboardInterrupt("aborted")

        with (
            patch.object(router, "click", side_effect=_interrupt_click),
            patch.object(tier4_lowlevel, "release_input_item", side_effect=lambda k, i: (released.append((k, i)), True)[1]),
        ):
            intr = router.execute("click", {"x": 5, "y": 5})
            assert intr["ok"] is False
            assert intr["error"]["code"] == "USER_INTERRUPT"
            assert intr["error"]["uncertain"] is True
            assert exit_code_for(intr) == 2
            assert released == [("mouse", "left"), ("key", "ctrl")]
            assert router.held_input_ledger.snapshot()["total_held"] == 0
    finally:
        router.shutdown()


# ---------------------------------------------------------------------------
# 4. Live bridge_daemon TCP Loopback & CLI Checks
# ---------------------------------------------------------------------------

def test_live_bridge_daemon_tcp_loopback_v3_envelopes(tmp_path: Path) -> None:
    router = FallbackRouter(integrity_tag="medium", state_dir=tmp_path)
    key = "a" * 64
    server = bridge_daemon._DaemonServer(("127.0.0.1", 0), bridge_daemon._RequestHandler, router, key, integrity_tag="medium")
    port = int(server.server_address[1])
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()

    def _rpc(raw_line: str) -> dict[str, Any]:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall((raw_line + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
            return json.loads(data.split(b"\n", 1)[0].decode("utf-8"))

    try:
        bad = _rpc("{not-json")
        assert is_v3_envelope(bad) and bad["error"]["code"] == "INVALID_JSON"
        assert "daemon_ms" in bad["error"]["details"]

        auth = _rpc(json.dumps({"key": "wrong", "cmd": "ping"}))
        assert is_v3_envelope(auth) and auth["error"]["code"] == "AUTH_FAILED"
        assert "daemon_ms" in auth["error"]["details"]

        ping = _rpc(json.dumps({"key": key, "cmd": "ping", "request_id": "p1"}))
        assert is_v3_envelope(ping) and ping["ok"] is True and ping["request_id"] == "p1"
        assert ping["data"]["schema_version"] == "3.0.0"
        assert "daemon_ms" in ping["data"]

        doc = _rpc(json.dumps({"key": key, "cmd": "doctor"}))
        assert is_v3_envelope(doc) and doc["ok"] is True
        assert doc["data"]["schema_version"] == "3.0.0"

        shut = _rpc(json.dumps({"key": key, "cmd": "shutdown"}))
        assert is_v3_envelope(shut) and shut["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2.0)
        router.shutdown()


def test_cli_v3_parser_exit_codes_and_compact_formatting() -> None:
    parser = cli.build_parser()

    # Global flags accepted before OR after subcommand
    ns_before = parser.parse_args(["--policy", "strict", "--approve-tools", "--idempotency-key", "ik1", "--state-id", "st1", "--request-id", "rq1", "--include-cursor", "snapshot", "--mode", "vision"])
    assert ns_before.policy == "strict" and ns_before.approve_tools is True and ns_before.idempotency_key == "ik1"
    assert ns_before.state_id == "st1" and ns_before.request_id == "rq1" and ns_before.include_cursor is True

    ns_after = parser.parse_args(["click", "--ref", "b1", "--policy", "strict", "--approve-tools", "--compact"])
    assert ns_after.policy == "strict" and ns_after.approve_tools is True and ns_after.compact is True

    # New v3 subcommands parse cleanly
    for argv in (
        ["mcp", "--mode", "lazy"],
        ["uia_action", "--ref", "e1", "--op", "set_value", "--value", "5"],
        ["downloads", "set_dir", "--dir", "/tmp"],
        ["context", "create", "--dispose-on-detach"],
        ["cdp_clipboard", "get"],
        ["terminal_run", "--command", "echo hi", "--background", "--timeout-s", "10"],
        ["op_status", "--operation-id", "op_1", "--offset", "0", "--limit", "100"],
        ["op_list"],
        ["op_cancel", "--operation-id", "op_1"],
        ["file_read", "--path", "a.txt", "--offset", "0", "--limit", "50"],
        ["file_write", "--path", "a.txt", "--content", "hi", "--overwrite", "--mkdirs"],
        ["file_copy", "--src", "a.txt", "--dst", "b.txt", "--overwrite"],
        ["file_move", "--src", "a.txt", "--dst", "b.txt"],
        ["file_list", "--path", ".", "--max-entries", "50"],
        ["events", "--after-seq", "0", "--limit", "20", "--ok", "false", "--filter-request-id", "r1"],
        ["trace", "--target-request-id", "r1"],
        ["stats"],
        ["recall_context", "--archive-id", "arc_1", "--offset", "0", "--limit", "6000"],
        ["list_archives"],
        ["compact", "--objective", "done", "--max-events", "100"],
    ):
        assert parser.parse_args(argv).command == argv[0]

    # _format_output(compact=True) drops bulky keys but preserves v3 envelope & state keys
    full_env = {
        "ok": True,
        "request_id": "req_c",
        "data": {
            "tier": "tier3_vision",
            "state_id": "st_v1",
            "process_generation": "pg1",
            "screen_hash": "sh1",
            "monitors": [{"index": 0}],
            "desktop_environment": {"x": 1},
            "cdp_pool": {"active": 0},
            "browsers_installed": {"chrome": "x"},
            "extra_none": None,
            "count": 2,
        },
        "warnings": [{"code": "SCREEN_CHANGED", "message": "changed", "details": {}}],
    }
    compacted = json.loads(cli._format_output(full_env, compact=True))
    assert is_v3_envelope(compacted)
    assert compacted["request_id"] == "req_c"
    assert compacted["warnings"] == full_env["warnings"]
    assert compacted["data"]["state_id"] == "st_v1"
    assert compacted["data"]["process_generation"] == "pg1"
    assert compacted["data"]["screen_hash"] == "sh1"
    assert compacted["data"]["count"] == 2
    for dropped in ("monitors", "desktop_environment", "cdp_pool", "browsers_installed", "extra_none"):
        assert dropped not in compacted["data"]

    # Regression: terminal_run --command must dispatch cmd='terminal_run' with args['command']='echo hi'
    captured: list[tuple[str, dict[str, Any]]] = []
    with patch(
        "scripts.cli._send_rpc",
        side_effect=lambda cmd, args, debug=False, timeout=30.0: (
            captured.append((cmd, args)),
            {"ok": True, "request_id": "r_t", "data": {}, "warnings": []},
        )[1],
    ):
        assert cli.main(["terminal_run", "--command", "echo hi", "--background"]) == 0
    assert captured == [("terminal_run", {"cdp_port": None, "cdp_url": None, "command": "echo hi", "cwd": None, "shell": False, "timeout_s": None, "background": True, "action": "run", "operation_id": None, "offset": 0, "limit": 6000})]


def test_router_screen_hash_unpacks_capture_monitor_pil_tuple(tmp_path: Path) -> None:
    """Regression: capture_monitor_pil returns (img, mon, mons), not a bare Image."""
    router = FallbackRouter(integrity_tag="medium", state_dir=tmp_path)
    try:
        old_img = Image.new("RGB", (64, 64), (10, 10, 10))
        new_img = Image.new("RGB", (64, 64), (240, 20, 20))
        old_hash = tier3_vision.compute_screen_hash(old_img)
        fake_mon = {"index": 0, "left": 0, "top": 0, "right": 64, "bottom": 64, "width": 64, "height": 64}
        rec = router.state_guard.issue("vision", screen_hash=old_hash, ttl_s=60.0)

        with (
            patch("scripts.engines.tier3_vision.capture_monitor_pil", return_value=(new_img, fake_mon, [fake_mon])),
            patch("scripts.fallback_router.get_foreground_window", return_value=0),
            patch("scripts.engines.tier3_vision.click_vision", return_value={"ok": True, "tier": "tier3_vision"}),
        ):
            # Explicit state_id verification catches pixel-hash change -> STALE_STATE
            stale = router.execute("click", {"state_id": rec.state_id, "x": 10, "y": 10})
            assert stale["ok"] is False
            assert stale["error"]["code"] == "STALE_STATE"
            assert exit_code_for(stale) == 3

            # Raw-coord click emits SCREEN_CHANGED warning from pixel-hash diff
            raw = router.execute("click", {"x": 10, "y": 10})
            assert raw["ok"] is True
            assert any(w["code"] == "SCREEN_CHANGED" for w in raw["warnings"])
    finally:
        router.shutdown()
