"""Comprehensive unit & integration tests for Tier 1 CDP pooling, Browser Toolkit, Daemon pre-warm, Router, and CLI."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import socket
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scripts import bridge_daemon, cli
from scripts.engines import tier1_browser, tier2_uia, tier25_ocr, tier3_vision
from scripts.fallback_router import FallbackRouter, _call_with_supported_kwargs


# ---------------------------------------------------------------------------
# Fake CDP WebSocket Harness
# ---------------------------------------------------------------------------
class FakeCDPWebSocket:
    """In-memory synchronous CDP WebSocket simulating Chrome DevTools Protocol."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._queue: list[str] = []
        self.closed = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_next_send = False

    def send(self, raw: str) -> None:
        if self.closed or self.fail_next_send:
            self.fail_next_send = False
            raise ConnectionResetError("Simulated dropped WebSocket")
        req = json.loads(raw)
        req_id = req["id"]
        method = req["method"]
        params = req.get("params") or {}
        self.calls.append((method, params))
        result = self._handler(method, params)
        if isinstance(result, dict) and "__cdp_error__" in result:
            resp = {"id": req_id, "error": {"message": result["__cdp_error__"]}}
        else:
            resp = {"id": req_id, "result": result if result is not None else {}}
        self._queue.append(json.dumps(resp))

    def recv(self, timeout: float = 1.0) -> str:
        if self.closed:
            raise ConnectionResetError("WebSocket closed")
        return self._queue.pop(0)

    def close(self) -> None:
        self.closed = True


def _make_standard_handler(*, gate: bool = False, wait_ticks: int = 0) -> Any:
    state = {"wait_calls": 0, "url": "https://example.com/app", "title": "Demo App"}

    def _handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            # Gate check
            if "hasWidget" in expr and "cf-turnstile" in expr:
                if gate:
                    return {
                        "result": {
                            "value": {
                                "title": "Just a moment...",
                                "body": "Verify you are human",
                                "iframes": "",
                                "hasWidget": True,
                                "url": "https://protected.example.com",
                            }
                        }
                    }
                return {
                    "result": {
                        "value": {
                            "title": state["title"],
                            "body": "Welcome to Demo App",
                            "iframes": "",
                            "hasWidget": False,
                            "url": state["url"],
                        }
                    }
                }
            # snapshot_dom
            if "INTERACTIVE_SEL" in expr and "window.__agyRefs" in expr:
                return {
                    "result": {
                        "value": {
                            "url": state["url"],
                            "title": state["title"],
                            "total_found": 3,
                            "elements": [
                                {
                                    "ref": "b1",
                                    "tag": "button",
                                    "role": "button",
                                    "name": "Submit",
                                    "selector": "#submit-btn",
                                    "bbox": [100, 200, 80, 32],
                                    "x": 140.0,
                                    "y": 216.0,
                                    "in_viewport": True,
                                },
                                {
                                    "ref": "b2",
                                    "tag": "input",
                                    "role": "textbox",
                                    "name": "Email",
                                    "type": "email",
                                    "selector": "input[name=\"email\"]",
                                    "bbox": [100, 120, 200, 30],
                                    "x": 200.0,
                                    "y": 135.0,
                                    "in_viewport": True,
                                },
                                {
                                    "ref": "b3",
                                    "tag": "select",
                                    "role": "combobox",
                                    "name": "Country",
                                    "selector": "#country",
                                    "bbox": [100, 160, 160, 30],
                                    "x": 180.0,
                                    "y": 175.0,
                                    "in_viewport": True,
                                },
                            ],
                        }
                    }
                }
            # wait_for poll
            if "const urlSub =" in expr and "selOk" in expr:
                state["wait_calls"] += 1
                matched = state["wait_calls"] > wait_ticks
                return {"result": {"value": {"matched": matched, "url": state["url"], "urlOk": matched, "selOk": matched, "txtOk": matched}}}
            # readyState
            if expr == "document.readyState":
                return {"result": {"value": "complete"}}
            # page meta
            if "location.href" in expr and "document.title" in expr and "innerText" not in expr:
                return {"result": {"value": {"url": state["url"], "title": state["title"]}}}
            # fill
            if "HTMLInputElement.prototype" in expr:
                return {"result": {"value": {"found": True, "mode": "input", "length": 12}}}
            # select_option
            if "Array.from(el.options)" in expr:
                return {"result": {"value": {"found": True, "isSelect": True, "optionFound": True, "value": "vn", "label": "Vietnam"}}}
            # click / hover / scroll element lookup
            if "__viewportCenter" in expr:
                return {"result": {"value": {"found": True, "visible": True, "x": 140.0, "y": 216.0}}}
            # viewport center for scroll
            if "window.innerWidth" in expr:
                return {"result": {"value": {"w": 1280, "h": 720}}}
            # type_browser focus
            if "el.focus()" in expr:
                return {"result": {"value": True}}
            # extract_browser
            if "el.textContent" in expr and "location.href" in expr:
                return {"result": {"value": {"url": state["url"], "title": state["title"], "text": "Extracted DOM body text"}}}
            # eval_js error test
            if expr == "throw_err()":
                return {"exceptionDetails": {"text": "Uncaught ReferenceError: throw_err is not defined"}}
            # generic eval_js
            if expr == "1 + 1":
                return {"result": {"value": 2}}
            return {"result": {"value": {"expr": expr}}}

        if method == "Page.navigate":
            state["url"] = str(params.get("url", state["url"]))
            return {"frameId": "F1"}
        if method == "Page.getNavigationHistory":
            return {
                "currentIndex": 1,
                "entries": [
                    {"id": 10, "url": "https://example.com/prev"},
                    {"id": 11, "url": state["url"]},
                    {"id": 12, "url": "https://example.com/next"},
                ],
            }
        if method == "Page.navigateToHistoryEntry":
            if params.get("entryId") == 10:
                state["url"] = "https://example.com/prev"
            elif params.get("entryId") == 12:
                state["url"] = "https://example.com/next"
            return {}
        if method == "Page.reload":
            return {}
        if method == "Page.getLayoutMetrics":
            return {"cssContentSize": {"width": 1280, "height": 2400}}
        if method == "Page.captureScreenshot":
            fake_png = b"\x89PNG\r\n\x1a\nfake-png-bytes"
            return {"data": base64.b64encode(fake_png).decode("ascii")}
        if method == "Target.createTarget":
            return {"targetId": "T_NEW"}
        if method in ("Target.activateTarget", "Target.closeTarget"):
            return {"success": True}
        if method in ("Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Input.insertText"):
            return {}
        return {}

    return _handler


@pytest.fixture(autouse=True)
def _clean_cdp_globals():
    tier1_browser.close_cdp_pool()
    tier1_browser.CDP_POOL.connect_count = 0
    tier1_browser.CDP_POOL.reuse_count = 0
    yield
    tier1_browser.close_cdp_pool()


# ---------------------------------------------------------------------------
# 1. Parallel Port Probe, 2-Second Negative Cache & Smart Tab Filtering
# ---------------------------------------------------------------------------
def test_parallel_port_probe_detects_open_port_fast() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    open_port = srv.getsockname()[1]

    # Pick two guaranteed-closed ephemeral ports
    closed_ports: list[int] = []
    for _ in range(2):
        tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tmp.bind(("127.0.0.1", 0))
        closed_ports.append(tmp.getsockname()[1])
        tmp.close()

    try:
        t0 = time.perf_counter()
        found = tier1_browser._probe_open_ports([closed_ports[0], open_port, closed_ports[1]], timeout_s=0.04)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert found == [open_port]
        assert elapsed_ms < 250.0
    finally:
        srv.close()


def test_negative_cache_eliminates_repeat_closed_port_probing() -> None:
    with patch("scripts.engines.tier1_browser._probe_open_ports", return_value=[]) as mock_probe:
        ep1 = tier1_browser.find_cdp_endpoint(cdp_port=19876)
        assert ep1 is None
        assert mock_probe.call_count == 1

        # Second call within 2s TTL hits negative cache in <5ms without re-probing!
        t0 = time.perf_counter()
        ep2 = tier1_browser.find_cdp_endpoint(cdp_port=19876)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert ep2 is None
        assert mock_probe.call_count == 1
        assert elapsed_ms < 5.0

        # Invalidating cache forces fresh probe
        tier1_browser.invalidate_cdp_cache()
        ep3 = tier1_browser.find_cdp_endpoint(cdp_port=19876)
        assert ep3 is None
        assert mock_probe.call_count == 2


def test_filter_targets_excludes_devtools_and_extensions_and_tracks_active_tab() -> None:
    targets = [
        {"id": "DEV1", "type": "page", "url": "devtools://devtools/bundled/inspector.html", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/dev"},
        {"id": "EXT1", "type": "page", "url": "chrome-extension://abcdef/background.html", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/ext"},
        {"id": "SW1", "type": "service_worker", "url": "https://example.com/sw.js", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/sw"},
        {"id": "TAB1", "type": "page", "title": "Docs", "url": "https://docs.example.com", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/tab1"},
        {"id": "TAB2", "type": "page", "title": "Dashboard", "url": "https://app.example.com/dash", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/tab2"},
    ]
    fake_ws = FakeCDPWebSocket(_make_standard_handler())

    with (
        patch("scripts.engines.tier1_browser._probe_open_ports", return_value=[9222]),
        patch("scripts.engines.tier1_browser._probe_cdp_http", return_value=targets),
        patch("scripts.engines.tier1_browser.ws_connect", return_value=fake_ws),
    ):
        tabs_res = tier1_browser.list_tabs(cdp_port=9222)
        assert tabs_res["ok"] is True
        assert tabs_res["count"] == 2
        assert [t["id"] for t in tabs_res["tabs"]] == ["TAB1", "TAB2"]
        assert tabs_res["active_target_id"] == "TAB1"

        # Switch tab by substring query
        sw_res = tier1_browser.switch_tab("dashboard", cdp_port=9222)
        assert sw_res["ok"] is True
        assert sw_res["target_id"] == "TAB2"
        assert sw_res["index"] == 1

        # Subsequent endpoint lookup remembers TAB2!
        ep = tier1_browser.find_cdp_endpoint(cdp_port=9222)
        assert ep is not None
        assert ep["page"]["id"] == "TAB2"


def test_direct_ws_cdp_url_parsing_and_brave_active_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ep = tier1_browser.find_cdp_endpoint(cdp_url="ws://127.0.0.1:9333/devtools/page/DIRECT1")
    assert ep is not None
    assert ep["port"] == 9333
    assert ep["ws_url"] == "ws://127.0.0.1:9333/devtools/page/DIRECT1"

    # Verify Brave DevToolsActivePort is collected
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path / "home"))
    brave_dir = tmp_path / "BraveSoftware" / "Brave-Browser" / "User Data"
    brave_dir.mkdir(parents=True)
    (brave_dir / "DevToolsActivePort").write_text("9444\n/devtools/browser/abc\n", encoding="utf-8")
    ports = tier1_browser._collect_candidate_ports()
    assert ports[0] == 9444
    assert 9222 in ports and 9229 in ports and 9333 in ports


# ---------------------------------------------------------------------------
# 2. CDP WebSocket Session Pool Reuse, Reconnect & Shutdown
# ---------------------------------------------------------------------------
def test_cdp_session_pool_reuses_websocket_and_auto_reconnects() -> None:
    created_sockets: list[FakeCDPWebSocket] = []

    def _fake_connect(_ws_url: str, **_kwargs: Any) -> FakeCDPWebSocket:
        ws = FakeCDPWebSocket(_make_standard_handler())
        created_sockets.append(ws)
        return ws

    ws_url = "ws://127.0.0.1:9222/devtools/page/POOL1"
    with patch("scripts.engines.tier1_browser.ws_connect", side_effect=_fake_connect):
        r1 = tier1_browser.eval_js("1 + 1", cdp_url=ws_url)
        r2 = tier1_browser.click_browser(selector="#submit-btn", cdp_url=ws_url)
        r3 = tier1_browser.hover(selector="#submit-btn", cdp_url=ws_url)
        assert r1["ok"] is True and r1["result"] == 2
        assert r2["ok"] is True
        assert r3["ok"] is True

        # Only ONE WebSocket connection was ever opened across 3 commands!
        assert len(created_sockets) == 1
        stats = tier1_browser.CDP_POOL.stats()
        assert stats["connect_count"] == 1
        assert stats["reuse_count"] == 2
        assert stats["active_sessions"] == 1

        # Simulate dropped socket -> auto-reconnects cleanly and succeeds!
        created_sockets[0].fail_next_send = True
        r4 = tier1_browser.eval_js("1 + 1", cdp_url=ws_url)
        assert r4["ok"] is True and r4["result"] == 2
        assert len(created_sockets) == 2

        # Clean shutdown closes pooled sockets
        tier1_browser.close_cdp_pool()
        assert created_sockets[1].closed is True
        assert tier1_browser.CDP_POOL.stats()["active_sessions"] == 0


# ---------------------------------------------------------------------------
# 3. DOM Snapshot, RefCache & Complete Browser Toolkit Primitives
# ---------------------------------------------------------------------------
def test_dom_snapshot_ref_cache_and_browser_primitives(tmp_path: Path) -> None:
    fake_ws = FakeCDPWebSocket(_make_standard_handler(wait_ticks=1))
    ws_url = "ws://127.0.0.1:9222/devtools/page/TOOLKIT"

    with patch("scripts.engines.tier1_browser.ws_connect", return_value=fake_ws):
        # 1. DOM Snapshot populates DOM_REF_CACHE
        snap = tier1_browser.snapshot_dom(max_elements=150, cdp_url=ws_url)
        assert snap["ok"] is True
        assert snap["mode"] == "dom"
        assert snap["count"] == 3
        assert snap["elements"][0]["ref"] == "b1"
        assert tier1_browser.resolve_dom_ref("b1")["selector"] == "#submit-btn"
        assert tier1_browser.resolve_dom_ref("b999") is None

        # 2. Ref-based click, fill, hover, select, scroll
        c_res = tier1_browser.click_browser(ref="b1", cdp_url=ws_url)
        assert c_res["ok"] is True and c_res["ref"] == "b1"

        f_res = tier1_browser.fill(ref="b2", text="agent@example.com", clear=True, enter=True, cdp_url=ws_url)
        assert f_res["ok"] is True and f_res["ref"] == "b2" and f_res["cleared"] is True
        assert any(m == "Input.dispatchKeyEvent" and p.get("key") == "Enter" for m, p in fake_ws.calls)

        h_res = tier1_browser.hover(ref="b1", cdp_url=ws_url)
        assert h_res["ok"] is True and h_res["ref"] == "b1"

        s_res = tier1_browser.select_option(ref="b3", value="vn", cdp_url=ws_url)
        assert s_res["ok"] is True and s_res["selected_value"] == "vn"

        # 3. scroll_browser dispatches CDP Input.dispatchMouseEvent(mouseWheel) at element center
        sc_res = tier1_browser.scroll_browser(delta_y=360, delta_x=0, selector="#feed", cdp_url=ws_url)
        assert sc_res["ok"] is True
        assert sc_res["delta_y"] == 360.0
        wheel_calls = [p for m, p in fake_ws.calls if m == "Input.dispatchMouseEvent" and p.get("type") == "mouseWheel"]
        assert len(wheel_calls) >= 1
        assert wheel_calls[-1]["deltaY"] == 360.0
        assert wheel_calls[-1]["x"] == 140.0 and wheel_calls[-1]["y"] == 216.0

        # 4. press_key combo sets modifiers properly
        p_res = tier1_browser.press_key("Control+a", cdp_url=ws_url)
        assert p_res["ok"] is True and p_res["modifiers"] == 2

        # 5. wait_for polls until matched
        w_res = tier1_browser.wait_for(selector="#ready", url_contains="example.com", timeout_ms=1000, poll_ms=10, cdp_url=ws_url)
        assert w_res["ok"] is True

        # 6. eval_js handles error cleanly
        err_res = tier1_browser.eval_js("throw_err()", cdp_url=ws_url)
        assert err_res["ok"] is False and err_res["code"] == "JS_EVAL_ERROR"

        # 7. screenshot_browser saves PNG bytes cleanly in background
        shot_out = tmp_path / "bg_shot.png"
        sh_res = tier1_browser.screenshot_browser(out_path=str(shot_out), full_page=True, cdp_url=ws_url)
        assert sh_res["ok"] is True
        assert sh_res["background"] is True
        assert sh_res["full_page"] is True
        assert shot_out.exists()
        assert shot_out.read_bytes().startswith(b"\x89PNG")

        # 8. navigate invalidates DOM_REF_CACHE; back / forward / reload work
        nav_res = tier1_browser.navigate("example.org/dashboard", cdp_url=ws_url)
        assert nav_res["ok"] is True
        assert nav_res["url"] == "https://example.org/dashboard"
        assert tier1_browser.resolve_dom_ref("b1") is None  # invalidated on navigation

        assert tier1_browser.click_browser(ref="b1", cdp_url=ws_url)["code"] == "REF_NOT_FOUND"
        assert tier1_browser.back(cdp_url=ws_url)["url"] == "https://example.com/prev"
        assert tier1_browser.forward(cdp_url=ws_url)["url"] == "https://example.com/next"
        assert tier1_browser.reload(ignore_cache=True, cdp_url=ws_url)["ok"] is True


def test_human_handoff_required_preserved_across_browser_commands() -> None:
    fake_ws = FakeCDPWebSocket(_make_standard_handler(gate=True))
    ws_url = "ws://127.0.0.1:9222/devtools/page/GATED"

    with patch("scripts.engines.tier1_browser.ws_connect", return_value=fake_ws):
        for res in (
            tier1_browser.snapshot_dom(cdp_url=ws_url),
            tier1_browser.click_browser(selector="#btn", cdp_url=ws_url),
            tier1_browser.fill(selector="#email", text="a@b.com", cdp_url=ws_url),
            tier1_browser.eval_js("1 + 1", cdp_url=ws_url),
            tier1_browser.hover(selector="#btn", cdp_url=ws_url),
            tier1_browser.select_option(selector="#sel", value="1", cdp_url=ws_url),
            tier1_browser.press_key("Enter", cdp_url=ws_url),
            tier1_browser.scroll_browser(delta_y=120, cdp_url=ws_url),
            tier1_browser.wait_for(selector="#ok", timeout_ms=200, cdp_url=ws_url),
            tier1_browser.navigate("https://protected.example.com", cdp_url=ws_url),
            tier1_browser.screenshot_browser(cdp_url=ws_url),
        ):
            assert res["ok"] is False
            assert res["code"] == "HUMAN_HANDOFF_REQUIRED"


# ---------------------------------------------------------------------------
# 4. Bridge Daemon Pre-Warm & Clean Pool Shutdown
# ---------------------------------------------------------------------------
def test_daemon_prewarm_and_router_close_cleanup() -> None:
    uia_called = []
    ocr_called = []

    with (
        patch.object(tier2_uia, "warm_uia_client", create=True, side_effect=lambda: (uia_called.append(1), True)[1]),
        patch.object(tier25_ocr, "warm_ocr_worker", create=True, side_effect=lambda: (ocr_called.append(1), True)[1]),
    ):
        res = bridge_daemon._prewarm_engines()
        assert res == {"uia": True, "ocr": True}
        assert len(uia_called) == 1 and len(ocr_called) == 1

    # Respects shutdown_event immediately without running warms
    ev = threading.Event()
    ev.set()
    res_skip = bridge_daemon._prewarm_engines(shutdown_event=ev)
    assert res_skip == {"uia": False, "ocr": False}

    # Router.close() closes both OCR worker and CDP session pool
    router = FallbackRouter()
    with (
        patch.object(tier25_ocr.get_ocr_worker(), "close") as mock_ocr_close,
        patch("scripts.engines.tier1_browser.close_cdp_pool") as mock_cdp_close,
    ):
        router.close()
        mock_ocr_close.assert_called_once()
        mock_cdp_close.assert_called_once()


# ---------------------------------------------------------------------------
# 5. FallbackRouter: Auto Browser->DOM Snapshot, Ref Dispatch, HUD Cache & Batch
# ---------------------------------------------------------------------------
def test_router_snapshot_auto_prefers_dom_for_browser_and_falls_back_gracefully() -> None:
    router = FallbackRouter()
    chrome_win = {"hwnd": 777, "title": "Example - Chrome", "process_name": "chrome.exe", "class_name": "Chrome_WidgetWin_1"}

    # Browser + reachable CDP -> Tier 1 DOM snapshot (never calls slow UIA!)
    with (
        patch.object(router, "_resolve_target", return_value=chrome_win),
        patch("scripts.engines.tier1_browser.find_cdp_endpoint", return_value={"port": 9222, "page": {"id": "P1"}}),
        patch(
            "scripts.engines.tier1_browser.snapshot_dom",
            return_value={"ok": True, "tier": "tier1_browser", "mode": "dom", "count": 4, "elements": [{"ref": "b1"}]},
        ) as mock_dom,
        patch("scripts.engines.tier2_uia.snapshot_uia_tree") as mock_uia,
    ):
        res = router.snapshot({"mode": "auto"})
        assert res["ok"] is True
        assert res["tier"] == "tier1_browser"
        assert res["mode"] == "dom"
        mock_dom.assert_called_once()
        mock_uia.assert_not_called()

    # Browser WITHOUT CDP -> gracefully falls back UIA -> Vision
    with (
        patch.object(router, "_resolve_target", return_value=chrome_win),
        patch("scripts.engines.tier1_browser.find_cdp_endpoint", return_value=None),
        patch("scripts.engines.tier2_uia.snapshot_uia_tree", return_value={"ok": True, "count": 1, "elements": []}),
        patch(
            "scripts.engines.tier3_vision.snapshot",
            return_value={"ok": True, "tier": "tier3_vision", "image_path": "browser_vis.png", "elapsed_ms": 20.0},
        ),
    ):
        res_fb = router.snapshot({"mode": "auto"})
        assert res_fb["ok"] is True
        assert res_fb["tier"] == "tier3_vision"


def test_router_ref_dispatch_for_browser_and_uia_refs() -> None:
    router = FallbackRouter()

    # Browser b* ref -> tier1_browser
    with patch("scripts.engines.tier1_browser.click_browser", return_value={"ok": True, "tier": "tier1_browser", "ref": "b2"}) as mock_bclick:
        res_b = router.click({"ref": "b2", "clicks": 2})
        assert res_b["ok"] is True and res_b["tier"] == "tier1_browser"
        mock_bclick.assert_called_once()
        assert mock_bclick.call_args.kwargs["clicks"] == 2

    # UIA e* ref -> click_uia_ref with UIA_NO_PATTERN_HAS_BOUNDS falling back to Tier 3 physical click
    with (
        patch.object(
            tier2_uia,
            "click_uia_ref",
            create=True,
            return_value={"ok": False, "code": "UIA_NO_PATTERN_HAS_BOUNDS", "hwnd": 321, "center_phys": [400, 300]},
        ),
        patch(
            "scripts.engines.tier3_vision.click_vision_physical",
            return_value={"ok": True, "tier": "tier3_vision", "phys_xy": [400, 300]},
        ) as mock_phys,
    ):
        res_e = router.click({"ref": "e3"})
        assert res_e["ok"] is True
        assert res_e["located_by"] == "tier2_uia_ref_bounds"
        assert res_e["ref"] == "e3"
        mock_phys.assert_called_once()

    # UIA e* ref on hover uses resolve_uia_ref + move_mouse_abs
    with (
        patch.object(
            tier2_uia,
            "resolve_uia_ref",
            create=True,
            return_value={"ref": "e1", "hwnd": 321, "center_phys": [512, 256]},
        ),
        patch("scripts.fallback_router.check_uipi_access", return_value={"allowed": True}),
        patch("scripts.engines.tier4_lowlevel.move_mouse_abs") as mock_move,
    ):
        res_hov = router.hover({"ref": "e1"})
        assert res_hov["ok"] is True
        assert res_hov["phys_xy"] == [512, 256]
        mock_move.assert_called_once_with(512, 256)


def test_router_hud_json_mtime_cache_and_safe_kwarg_forwarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    router = FallbackRouter()
    hud_file = tmp_path / "hud.json"
    hud_file.write_text(json.dumps({"port": 50001, "pid": 1234}), encoding="utf-8")

    with (
        patch("scripts.fallback_router.get_hud_info_path", return_value=hud_file),
        patch("scripts.fallback_router.read_hud_info", wraps=lambda: json.loads(hud_file.read_text(encoding="utf-8"))) as mock_read,
    ):
        i1 = router._get_hud_info_cached()
        i2 = router._get_hud_info_cached()
        assert i1 == {"port": 50001, "pid": 1234}
        assert i2 == i1
        assert mock_read.call_count == 1  # cached by mtime!

        # Rewrite with newer mtime -> invalidates automatically
        time.sleep(0.02)
        hud_file.write_text(json.dumps({"port": 50002, "pid": 5678}), encoding="utf-8")
        i3 = router._get_hud_info_cached()
        assert i3 == {"port": 50002, "pid": 5678}
        assert mock_read.call_count == 2

    # Safe optional kwarg forwarding works for BOTH pre-merge & post-merge signatures
    def pre_merge_fn(title: str | None = None, max_elements: int = 120) -> dict[str, Any]:
        return {"title": title, "max_elements": max_elements}

    def post_merge_fn(title: str | None = None, hwnd: int | None = None, max_depth: int = 8) -> dict[str, Any]:
        return {"title": title, "hwnd": hwnd, "max_depth": max_depth}

    assert _call_with_supported_kwargs(pre_merge_fn, title="App", hwnd=42, max_depth=6, max_elements=50) == {
        "title": "App",
        "max_elements": 50,
    }
    assert _call_with_supported_kwargs(post_merge_fn, title="App", hwnd=42, max_depth=6, max_elements=50) == {
        "title": "App",
        "hwnd": 42,
        "max_depth": 6,
    }


def test_router_expanded_batch_actions() -> None:
    router = FallbackRouter()
    fake_ws = FakeCDPWebSocket(_make_standard_handler(wait_ticks=0))
    ws_url = "ws://127.0.0.1:9222/devtools/page/BATCH"

    with patch("scripts.engines.tier1_browser.ws_connect", return_value=fake_ws):
        res = router.batch(
            {
                "cdp_url": ws_url,
                "steps": [
                    {"action": "navigate", "url": "https://example.com/form"},
                    {"action": "wait_url", "url": "example.com/form", "timeout_ms": 500},
                    {"action": "wait_selector", "selector": "#email", "timeout_ms": 500},
                    {"action": "snapshot", "mode": "dom"},
                    {"action": "fill", "ref": "b2", "text": "test@example.com"},
                    {"action": "select", "ref": "b3", "value": "vn"},
                    {"action": "hover", "ref": "b1"},
                    {"action": "click", "ref": "b1"},
                    {"action": "press", "key": "Enter"},
                    {"action": "eval", "expr": "1 + 1"},
                ],
            }
        )
        assert res["ok"] is True
        assert res["steps_executed"] == 10
        assert res["results"][3]["count"] == 3
        assert res["results"][-1]["result"] == 2


# ---------------------------------------------------------------------------
# 6. CLI Direct-RPC Fast Path, Tray Wiring, Batch Files & New Subcommands
# ---------------------------------------------------------------------------
def _assert_v3_ok(res: dict[str, Any]) -> dict[str, Any]:
    assert res["ok"] is True
    assert isinstance(res.get("request_id"), str) and res["request_id"]
    assert isinstance(res.get("data"), dict)
    assert isinstance(res.get("warnings"), list)
    return res["data"]


def test_cli_direct_rpc_first_and_autostart_fallback(capsys: pytest.CaptureFixture[str]) -> None:
    # Warm daemon running -> direct _send_rpc succeeds on first try; _ensure_daemon_running is NEVER called!
    with (
        patch("scripts.cli._send_rpc", return_value={"ok": True, "count": 0, "windows": []}) as mock_rpc,
        patch("scripts.cli._ensure_daemon_running") as mock_ensure,
    ):
        rc = cli.main(["windows"])
        assert rc == 0
        mock_rpc.assert_called_once()
        mock_ensure.assert_not_called()
        out = json.loads(capsys.readouterr().out)
        data = _assert_v3_ok(out)
        assert data["count"] == 0
        assert data["windows"] == []

    # Cold daemon -> first _send_rpc raises ConnectionRefusedError -> calls _ensure_daemon_running and retries!
    rpc_calls = {"n": 0}

    def _flaky_rpc(cmd: str, args: dict[str, Any], debug: bool = False, timeout: float = 30.0) -> dict[str, Any]:
        rpc_calls["n"] += 1
        if rpc_calls["n"] == 1:
            raise ConnectionRefusedError("Daemon offline")
        return {"ok": True, "cmd": cmd}

    with (
        patch("scripts.cli._send_rpc", side_effect=_flaky_rpc),
        patch("scripts.cli._ensure_daemon_running", return_value={"ok": True}) as mock_ensure,
    ):
        rc2 = cli.main(["windows"])
        assert rc2 == 0
        assert rpc_calls["n"] == 2
        mock_ensure.assert_called_once()
        out2 = json.loads(capsys.readouterr().out)
        assert _assert_v3_ok(out2)["cmd"] == "windows"


def test_cli_tray_subcommand_wiring(capsys: pytest.CaptureFixture[str]) -> None:
    import sys
    import types

    m_st = MagicMock(return_value={"ok": True, "running": False, "pid": None})
    m_start = MagicMock(return_value={"ok": True, "action": "start", "pid": 4321, "running": True})
    m_stop = MagicMock(return_value={"ok": True, "action": "stop", "stopped": True, "running": False})
    fake_tray = types.ModuleType("scripts.tray_icon")
    fake_tray.tray_status = m_st  # type: ignore[attr-defined]
    fake_tray.tray_start = m_start  # type: ignore[attr-defined]
    fake_tray.tray_stop = m_stop  # type: ignore[attr-defined]

    with (
        patch.dict(sys.modules, {"scripts.tray_icon": fake_tray}),
        patch("scripts.cli._send_rpc") as mock_rpc,
    ):
        assert cli.main(["tray", "status"]) == 0
        assert _assert_v3_ok(json.loads(capsys.readouterr().out))["running"] is False
        m_st.assert_called_once()

        assert cli.main(["tray", "start"]) == 0
        assert _assert_v3_ok(json.loads(capsys.readouterr().out))["pid"] == 4321
        m_start.assert_called_once()

        assert cli.main(["tray", "stop"]) == 0
        assert _assert_v3_ok(json.loads(capsys.readouterr().out))["stopped"] is True
        m_stop.assert_called_once()

        mock_rpc.assert_not_called()


def test_cli_batch_steps_file_at_syntax_global_flags_and_compact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    steps_file = tmp_path / "pipeline.json"
    steps_data = [{"action": "navigate", "url": "https://example.com"}, {"action": "snapshot", "mode": "dom"}]
    steps_file.write_text(json.dumps(steps_data), encoding="utf-8")

    captured: list[tuple[str, dict[str, Any]]] = []

    def _capture_rpc(cmd: str, args: dict[str, Any], debug: bool = False, timeout: float = 30.0) -> dict[str, Any]:
        captured.append((cmd, args))
        return {
            "ok": True,
            "tier": "tier1_browser",
            "elapsed_ms": 8.5,
            "monitors": [{"index": 0, "width": 1920}],
            "optional_none": None,
            "steps_executed": len(args.get("steps", [])),
        }

    with patch("scripts.cli._send_rpc", side_effect=_capture_rpc):
        # 1. --steps-file with global --cdp-port before subcommand
        assert cli.main(["--cdp-port", "9333", "batch", "--steps-file", str(steps_file)]) == 0
        assert captured[-1][0] == "batch"
        assert captured[-1][1]["cdp_port"] == 9333
        assert captured[-1][1]["steps"] == steps_data
        capsys.readouterr()

        # 2. --steps @path/to/file.json with --compact after subcommand
        assert cli.main(["batch", "--steps", f"@{steps_file}", "--compact"]) == 0
        assert captured[-1][1]["steps"] == steps_data
        compact_out = json.loads(capsys.readouterr().out)
        compact_data = _assert_v3_ok(compact_out)
        assert compact_data["tier"] == "tier1_browser"
        assert compact_data["elapsed_ms"] == 8.5
        assert "monitors" not in compact_data
        assert "optional_none" not in compact_data

        # 3. Verify all new browser subcommands parse cleanly
        assert cli.main(["snapshot", "--mode", "dom", "--max-elements", "80", "--save-raw", "--cdp-port", "9222"]) == 0
        assert captured[-1] == (
            "snapshot",
            {
                "cdp_port": 9222,
                "cdp_url": None,
                "monitor": 0,
                "window": None,
                "mode": "dom",
                "no_grid": False,
                "save_raw": True,
                "max_elements": 80,
                "max_depth": 8,
                "out": None,
            },
        )
        capsys.readouterr()

        assert cli.main(["navigate", "--url", "https://example.com", "--wait-until", "domcontentloaded"]) == 0
        assert captured[-1][0] == "navigate" and captured[-1][1]["url"] == "https://example.com"
        capsys.readouterr()

        assert cli.main(["tabs", "--switch", "1"]) == 0
        assert captured[-1][0] == "tabs" and captured[-1][1]["switch"] == "1"
        capsys.readouterr()

        assert cli.main(["fill", "--ref", "b2", "--text", "hello", "--no-clear", "--enter"]) == 0
        assert captured[-1][0] == "fill" and captured[-1][1]["ref"] == "b2" and captured[-1][1]["no_clear"] is True
        capsys.readouterr()

        assert cli.main(["eval", "--expr", "document.title"]) == 0
        assert captured[-1][0] == "eval" and captured[-1][1]["expr"] == "document.title"
        capsys.readouterr()

        assert cli.main(["hover", "--ref", "b1"]) == 0
        assert captured[-1][0] == "hover" and captured[-1][1]["ref"] == "b1"
        capsys.readouterr()

        assert cli.main(["select", "--ref", "b3", "--label", "Vietnam"]) == 0
        assert captured[-1][0] == "select" and captured[-1][1]["label"] == "Vietnam"
        capsys.readouterr()

        assert cli.main(["press", "--key", "Escape"]) == 0
        assert captured[-1][0] == "press" and captured[-1][1]["key"] == "Escape"
        capsys.readouterr()

        assert cli.main(["wait", "--selector", "#done", "--url", "success", "--timeout-ms", "2000"]) == 0
        assert captured[-1][0] == "wait" and captured[-1][1]["selector"] == "#done" and captured[-1][1]["url"] == "success"
        capsys.readouterr()

        assert cli.main(["browser_screenshot", "--full-page"]) == 0
        assert captured[-1][0] == "browser_screenshot" and captured[-1][1]["full_page"] is True
        capsys.readouterr()
