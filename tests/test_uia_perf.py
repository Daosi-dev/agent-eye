"""Unit & performance regression tests for P0/P2 desktop optimizations (UIA, OCR, Vision, Display, Win32)."""

from __future__ import annotations

from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

pytest.importorskip("numpy")

from scripts import display_mapper, win32_core
from scripts.engines import tier2_uia, tier25_ocr, tier3_vision


# ---------------------------------------------------------------------------
# Fake UIA tree helpers for deterministic cached-BFS testing
# ---------------------------------------------------------------------------

class _FakeRect:
    def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class _FakeElementArray:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    @property
    def Length(self) -> int:
        return len(self._items)

    def GetElement(self, idx: int) -> Any:
        return self._items[idx]


class _FakeUiaElement:
    def __init__(
        self,
        name: str = "",
        control_type: int = 50033,
        rect: tuple[int, int, int, int] = (10, 10, 110, 40),
        is_offscreen: bool = False,
        is_enabled: bool = True,
        is_focusable: bool = True,
        automation_id: str = "",
        value: str = "",
        runtime_id: tuple[int, ...] = (42, 1),
        children: list[_FakeUiaElement] | None = None,
        delay_s: float = 0.0,
        invoke_cb: Any = None,
    ) -> None:
        self.CachedName = name
        self.CurrentName = name
        self.CachedControlType = control_type
        self.CurrentControlType = control_type
        self.CachedBoundingRectangle = _FakeRect(*rect)
        self.CurrentBoundingRectangle = _FakeRect(*rect)
        self.CachedIsOffscreen = is_offscreen
        self.CurrentIsOffscreen = is_offscreen
        self.CachedIsEnabled = is_enabled
        self.CachedIsKeyboardFocusable = is_focusable
        self.CachedAutomationId = automation_id
        self._value = value
        self._runtime_id = runtime_id
        self._children = children or []
        self._delay_s = delay_s
        self._invoke_cb = invoke_cb
        self.find_all_build_cache_calls = 0

    def GetCachedPropertyValueEx(self, prop_id: int, _ignore_default: bool = True) -> Any:
        if prop_id == tier2_uia.UIA_VALUE_VALUE_PROPERTY_ID:
            return self._value if self._value else object()
        if prop_id == tier2_uia.UIA_RUNTIME_ID_PROPERTY_ID:
            return self._runtime_id
        return object()

    def FindAllBuildCache(self, _scope: int, _cond: Any, _cache_req: Any) -> _FakeElementArray:
        self.find_all_build_cache_calls += 1
        if self._delay_s > 0:
            time.sleep(self._delay_s)
        return _FakeElementArray(self._children)

    def FindFirst(self, _scope: int, _cond: Any) -> Any:
        return None

    def GetCurrentPattern(self, pat_id: int) -> Any:
        if pat_id == tier2_uia.UIA_INVOKE_PATTERN_ID and self._invoke_cb is not None:
            cb = self._invoke_cb

            class _Pat:
                def QueryInterface(self, _iface: Any) -> Any:
                    return SimpleNamespace(Invoke=cb)

            return _Pat()
        return None


class _FakeCacheRequest:
    def __init__(self) -> None:
        self.properties: list[int] = []
        self.TreeScope = 1

    def AddProperty(self, prop_id: int) -> None:
        self.properties.append(prop_id)


class _FakeUiaClient:
    def __init__(self, root: _FakeUiaElement) -> None:
        self._root = root
        self.cache_requests: list[_FakeCacheRequest] = []
        self.ex_calls: list[tuple[int, Any, int]] = []

    def CreateCacheRequest(self) -> _FakeCacheRequest:
        cr = _FakeCacheRequest()
        self.cache_requests.append(cr)
        return cr

    def CreateTrueCondition(self) -> str:
        return "TRUE"

    def CreatePropertyCondition(self, prop_id: int, value: Any) -> tuple[str, int, Any]:
        return ("PROP", prop_id, value)

    def CreatePropertyConditionEx(self, prop_id: int, value: Any, flags: int) -> tuple[str, int, Any, int]:
        self.ex_calls.append((prop_id, value, flags))
        return ("PROP_EX", prop_id, value, flags)

    def ElementFromHandleBuildCache(self, _hwnd: int, _cr: Any) -> _FakeUiaElement:
        return self._root

    def ElementFromHandle(self, _hwnd: int) -> _FakeUiaElement:
        return self._root

    def GetRootElement(self) -> _FakeUiaElement:
        return self._root

    def ElementFromPoint(self, _pt: Any) -> Any:
        return None


_FAKE_MOD = SimpleNamespace(
    TreeScope_Element=1,
    TreeScope_Children=2,
    TreeScope_Descendants=4,
    PropertyConditionFlags_IgnoreCase=1,
    PropertyConditionFlags_MatchSubstring=2,
    IUIAutomation=object,
    IUIAutomation2=object,
    IUIAutomationInvokePattern=object,
    IUIAutomationTogglePattern=object,
    IUIAutomationSelectionItemPattern=object,
)


# ---------------------------------------------------------------------------
# 1. CUIAutomation8 Setup, Timeouts, Fallback & Warmup
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Requires Win32 ole32/COM")
def test_uia_client_prefers_cuiautomation8_and_sets_timeouts(monkeypatch) -> None:
    created: list[tuple[str, Any]] = []

    class _MockUia2:
        TransactionTimeout = 20000
        ConnectionTimeout = 2000

    mock_uia2 = _MockUia2()

    def _fake_create(clsid: str, interface: Any = None) -> Any:
        created.append((clsid, interface))
        return mock_uia2

    monkeypatch.setattr(tier2_uia, "_THREAD_LOCAL", threading.local())
    monkeypatch.setattr(tier2_uia, "_UIA_MOD_CACHE", _FAKE_MOD)
    with (
        patch("ctypes.windll.ole32.CoInitializeEx", return_value=0),
        patch("comtypes.client.CreateObject", side_effect=_fake_create),
    ):
        uia, mod = tier2_uia._ensure_uia_client()
        assert uia is mock_uia2
        assert mod is _FAKE_MOD
        assert created == [(tier2_uia.CLSID_CUIAutomation8, _FAKE_MOD.IUIAutomation2)]
        assert mock_uia2.TransactionTimeout == 1200
        assert mock_uia2.ConnectionTimeout == 500


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Win32 ole32/COM")
def test_uia_client_falls_back_to_legacy_cuiautomation_when_v8_unavailable(monkeypatch) -> None:
    calls: list[str] = []
    legacy_obj = object()

    def _fake_create(clsid: str, interface: Any = None) -> Any:
        calls.append(clsid)
        if clsid == tier2_uia.CLSID_CUIAutomation8:
            raise OSError("Class not registered")
        return legacy_obj

    monkeypatch.setattr(tier2_uia, "_THREAD_LOCAL", threading.local())
    monkeypatch.setattr(tier2_uia, "_UIA_MOD_CACHE", _FAKE_MOD)
    with (
        patch("ctypes.windll.ole32.CoInitializeEx", return_value=0),
        patch("comtypes.client.CreateObject", side_effect=_fake_create),
    ):
        uia, _ = tier2_uia._ensure_uia_client()
        assert uia is legacy_obj
        assert calls == [tier2_uia.CLSID_CUIAutomation8, tier2_uia.CLSID_CUIAutomation]


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows UIA COM")
def test_warm_uia_client_returns_bool() -> None:
    assert tier2_uia.warm_uia_client(timeout_ms=5000) is True


# ---------------------------------------------------------------------------
# 2. Cached BFS Traversal, Hoisted list_monitors, Offscreen Pruning & Partial Deadline
# ---------------------------------------------------------------------------

def test_snapshot_uia_tree_bfs_uses_cache_request_hoists_monitors_and_prunes_offscreen() -> None:
    hidden_child = _FakeUiaElement(name="HiddenBtn", control_type=50000, rect=(20, 20, 80, 50))
    offscreen_pane = _FakeUiaElement(
        name="OffscreenPane",
        control_type=50033,
        rect=(0, 0, 500, 500),
        is_offscreen=True,
        children=[hidden_child],
    )
    zero_area_nested = _FakeUiaElement(name="DeepInZero", control_type=50000, rect=(10, 10, 60, 30))
    zero_area_box = _FakeUiaElement(
        name="ZeroBox",
        control_type=50008,  # List (not transparent wrapper)
        rect=(0, 0, 0, 0),
        children=[zero_area_nested],
    )
    btn_save = _FakeUiaElement(
        name="Save",
        control_type=50000,
        rect=(100, 50, 200, 90),
        automation_id="btnSave",
        runtime_id=(42, 101),
    )
    edit_box = _FakeUiaElement(
        name="File Name",
        control_type=50004,
        rect=(100, 100, 400, 130),
        automation_id="txtFile",
        value="report.pdf",
        runtime_id=(42, 102),
    )
    root = _FakeUiaElement(
        name="MainWindow",
        control_type=50032,
        rect=(0, 0, 800, 600),
        children=[btn_save, edit_box, offscreen_pane, zero_area_box],
    )
    fake_uia = _FakeUiaClient(root)
    fake_mons = [
        {"index": 0, "left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080, "is_primary": True}
    ]

    tier2_uia.UIA_REF_CACHE.clear()
    with (
        patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(fake_uia, _FAKE_MOD)),
        patch("scripts.display_mapper.list_monitors", return_value=fake_mons) as mock_list_mons,
    ):
        res = tier2_uia.snapshot_uia_tree(hwnd=12345, max_elements=80, timeout_ms=600)

    assert res["ok"] is True
    assert res["partial"] is False
    assert res["count"] == 2
    assert mock_list_mons.call_count == 1  # Hoisted ONCE outside loop!
    assert offscreen_pane.find_all_build_cache_calls == 0  # Pruned!
    assert zero_area_box.find_all_build_cache_calls == 0  # Zero-area pruned!
    assert fake_uia.cache_requests and tier2_uia.UIA_NAME_PROPERTY_ID in fake_uia.cache_requests[0].properties
    assert tier2_uia.UIA_VALUE_VALUE_PROPERTY_ID in fake_uia.cache_requests[0].properties

    names = [e["name"] for e in res["elements"]]
    assert names == ["Save", "File Name"]
    assert res["elements"][0]["ref"] == "e1"
    assert res["elements"][0]["automation_id"] == "btnSave"
    assert res["elements"][1]["ref"] == "e2"
    assert res["elements"][1]["value"] == "report.pdf"

    # Refs must be populated in UIA_REF_CACHE
    ref1 = tier2_uia.resolve_uia_ref("e1")
    assert ref1 is not None
    assert ref1["name"] == "Save"
    assert ref1["hwnd"] == 12345
    assert ref1["center_phys"] == [150, 70]


def test_snapshot_uia_tree_cooperative_deadline_returns_partial_valid_elements() -> None:
    fast_btn = _FakeUiaElement(name="FastButton", control_type=50000, rect=(20, 20, 120, 60))
    slow_container = _FakeUiaElement(
        name="SlowContainer",
        control_type=50033,
        rect=(0, 0, 800, 600),
        delay_s=0.12,
        children=[_FakeUiaElement(name="LateButton", control_type=50000, rect=(20, 100, 120, 140))],
    )
    second_slow = _FakeUiaElement(
        name="SlowContainer2",
        control_type=50033,
        rect=(0, 0, 800, 600),
        delay_s=0.12,
        children=[_FakeUiaElement(name="NeverVisited", control_type=50000, rect=(20, 180, 120, 220))],
    )
    root = _FakeUiaElement(
        name="SlowApp",
        control_type=50032,
        rect=(0, 0, 800, 600),
        children=[fast_btn, slow_container, second_slow],
    )
    fake_uia = _FakeUiaClient(root)
    fake_mons = [
        {"index": 0, "left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080, "is_primary": True}
    ]

    tier2_uia.UIA_REF_CACHE.clear()
    with (
        patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(fake_uia, _FAKE_MOD)),
        patch("scripts.display_mapper.list_monitors", return_value=fake_mons),
    ):
        res = tier2_uia.snapshot_uia_tree(hwnd=5555, max_elements=80, timeout_ms=90)

    assert res["ok"] is True
    assert res["partial"] is True
    assert res["truncated"] is True
    assert res["count"] >= 1
    assert res["elements"][0]["name"] == "FastButton"
    assert tier2_uia.resolve_uia_ref("e1") is not None


def test_uia_find_by_text_uses_ignore_case_and_cached_fallback() -> None:
    target = _FakeUiaElement(name="Save Project", control_type=50000, rect=(10, 10, 90, 40))
    root = _FakeUiaElement(name="App", control_type=50032, rect=(0, 0, 500, 500), children=[target])
    fake_uia = _FakeUiaClient(root)

    found = tier2_uia._uia_find_by_text(root, fake_uia, _FAKE_MOD, "save proj")
    assert found is target
    # Verified IgnoreCase flag was passed to CreatePropertyConditionEx
    assert any(flags & tier2_uia.PROPERTY_CONDITION_FLAGS_IGNORE_CASE for _, _, flags in fake_uia.ex_calls)


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Win32 user32 ctypes")
def test_file_dialog_fastpath_prefers_comboboxex32_chain() -> None:
    sent_messages: list[tuple[int, int]] = []
    posted_messages: list[tuple[int, int]] = []

    class_map = {
        100: "#32770",
        200: "ComboBoxEx32",
        201: "ComboBox",
        202: "Edit",
        300: "Button",
    }

    def _fake_get_dlg_item(hwnd: int, ctrl_id: int) -> int:
        if hwnd == 100 and ctrl_id == 1148:
            return 200
        if hwnd == 100 and ctrl_id == 1:
            return 300
        return 0

    def _fake_find_window_ex(parent: int, _after: Any, cls: str, _title: Any) -> int:
        if parent == 200 and cls == "ComboBox":
            return 201
        if parent == 201 and cls == "Edit":
            return 202
        return 0

    with (
        patch("scripts.engines.tier2_uia.check_uipi_access", return_value={"allowed": True}),
        patch("scripts.engines.tier2_uia._get_hwnd_class", side_effect=lambda h: class_map.get(h, "")),
        patch.object(win32_core.user32, "GetDlgItem", side_effect=_fake_get_dlg_item),
        patch.object(win32_core.user32, "FindWindowExW", side_effect=_fake_find_window_ex),
        patch.object(
            win32_core.user32,
            "SendMessageW",
            side_effect=lambda h, msg, wp, lp: sent_messages.append((int(h), int(msg))) or 1,
        ),
        patch.object(
            win32_core.user32,
            "PostMessageW",
            side_effect=lambda h, msg, wp, lp: posted_messages.append((int(h), int(msg))) or 1,
        ),
    ):
        res = tier2_uia.handle_file_dialog_fastpath(100, text=r"C:\tmp\demo.txt", submit=True)

    assert res["ok"] is True
    assert res["edit_hwnd"] == 202
    assert sent_messages == [(202, win32_core.WM_SETTEXT)]
    assert posted_messages == [(300, win32_core.BM_CLICK)]


# ---------------------------------------------------------------------------
# 3. UIA_REF_CACHE & click_uia_ref
# ---------------------------------------------------------------------------

def test_uia_ref_cache_ttl_and_click_uia_ref() -> None:
    invoked: list[bool] = []
    el_invokable = _FakeUiaElement(
        name="Confirm",
        control_type=50000,
        rect=(10, 20, 110, 60),
        invoke_cb=lambda: invoked.append(True),
    )
    el_no_pattern = _FakeUiaElement(name="CanvasItem", control_type=50007, rect=(200, 300, 260, 340))

    tier2_uia.UIA_REF_CACHE.clear()
    tier2_uia.UIA_REF_CACHE.set(
        "e1",
        {
            "ref": "e1",
            "hwnd": 777,
            "name": "Confirm",
            "role": "Button",
            "rect": [10, 20, 110, 60],
            "center_phys": [60, 40],
            "norm_xy": [31.25, 37.04],
            "monitor": 0,
        },
        element=el_invokable,
        ttl_s=60.0,
    )
    tier2_uia.UIA_REF_CACHE.set(
        "e2",
        {
            "ref": "e2",
            "hwnd": 777,
            "name": "CanvasItem",
            "role": "ListItem",
            "rect": [200, 300, 260, 340],
            "center_phys": [230, 320],
            "norm_xy": [119.79, 296.3],
            "monitor": 0,
        },
        element=el_no_pattern,
        ttl_s=60.0,
    )
    tier2_uia.UIA_REF_CACHE.set(
        "e9",
        {"ref": "e9", "hwnd": 777, "name": "Expired", "rect": [0, 0, 10, 10], "center_phys": [5, 5]},
        ttl_s=0.01,
    )
    time.sleep(0.03)
    assert tier2_uia.resolve_uia_ref("e9") is None

    fake_uia = _FakeUiaClient(el_invokable)
    with (
        patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(fake_uia, _FAKE_MOD)),
        patch("scripts.engines.tier2_uia.check_uipi_access", return_value={"allowed": True}),
    ):
        r1 = tier2_uia.click_uia_ref("e1", timeout_ms=250)
        assert r1["ok"] is True
        assert r1["pattern"] == "Invoke"
        assert r1["ref"] == "e1"
        assert invoked == [True]

        r2 = tier2_uia.click_uia_ref("e2", timeout_ms=250)
        assert r2["ok"] is False
        assert r2["code"] == "UIA_NO_PATTERN_HAS_BOUNDS"
        assert r2["center_phys"] == [230, 320]

        r_miss = tier2_uia.click_uia_ref("e999", timeout_ms=250)
        assert r_miss["ok"] is False
        assert r_miss["code"] == "REF_NOT_FOUND"


def test_uia_pool_recovers_after_repeated_timeouts() -> None:
    def _hang() -> dict[str, Any]:
        time.sleep(0.25)
        return {"ok": True}

    def _fast() -> dict[str, Any]:
        return {"ok": True, "fast": True}

    # Trigger more timeouts than old max_workers=2 -> pool must stay responsive
    for _ in range(3):
        res = tier2_uia._run_with_deadline(_hang, timeout_ms=25)
        assert res["code"] == "UIA_TIMEOUT"

    fast_res = tier2_uia._run_with_deadline(_fast, timeout_ms=200)
    assert fast_res == {"ok": True, "fast": True}


# ---------------------------------------------------------------------------
# 4. display_mapper Ruler LRU Cache & Optional monitors Parameter
# ---------------------------------------------------------------------------

def test_display_mapper_ruler_lru_cache_hits_and_renders_fast() -> None:
    display_mapper.clear_ruler_cache()
    img1 = Image.new("RGB", (640, 480), (30, 35, 45))
    img2 = Image.new("RGB", (640, 480), (50, 60, 70))

    out1 = display_mapper.render_outer_ruler_grid(img1, margin=28)
    info1 = display_mapper._get_outer_ruler_template.cache_info()
    assert out1.size == (696, 536)
    assert info1.misses == 1 and info1.hits == 0

    out2 = display_mapper.render_outer_ruler_grid(img2, margin=28)
    info2 = display_mapper._get_outer_ruler_template.cache_info()
    assert out2.size == (696, 536)
    assert info2.hits == 1 and info2.misses == 1
    # Verify non-grid interior pixel preserves exact RGB
    assert out2.getpixel((28 + 13, 28 + 13)) == (50, 60, 70)


def test_display_mapper_sendinput_abs_accepts_monitors() -> None:
    mons = [
        {"index": 0, "left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080},
    ]
    with patch("scripts.display_mapper.get_virtual_screen_bounds") as mock_vs:
        ax, ay = display_mapper.physical_to_sendinput_abs(960, 540, monitors=mons)
        assert mock_vs.call_count == 0
        assert 32000 <= ax <= 33500
        assert 32000 <= ay <= 33500


# ---------------------------------------------------------------------------
# 5. tier3_vision save_raw=False, compress_level=1 & Snapshot Auto-Pruning
# ---------------------------------------------------------------------------

def test_tier3_vision_snapshot_save_raw_flag_and_auto_prune(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    fake_img = Image.new("RGB", (320, 240), (18, 22, 28))
    fake_mons = [
        {"index": 0, "left": 0, "top": 0, "right": 320, "bottom": 240, "width": 320, "height": 240, "is_primary": True}
    ]

    with (
        patch("scripts.engines.tier3_vision.list_monitors", return_value=fake_mons),
        patch("scripts.engines.tier3_vision.capture_region_pil", return_value=fake_img),
    ):
        res_default = tier3_vision.snapshot(monitor_index=0, grid=True)
        assert res_default["ok"] is True
        assert res_default["raw_image_path"] is None
        assert Path(res_default["image_path"]).exists()
        snap_dir = tmp_path / "snapshots"
        assert len(list(snap_dir.glob("*_raw.png"))) == 0
        assert len(list(snap_dir.glob("*_grid.png"))) == 1

        res_raw = tier3_vision.snapshot(monitor_index=0, grid=True, save_raw=True)
        assert res_raw["ok"] is True
        assert res_raw["raw_image_path"] is not None
        assert Path(res_raw["raw_image_path"]).exists()

        # Verify auto-pruning caps snapshots at MAX_SAVED_SNAPSHOTS (30)
        for _ in range(34):
            tier3_vision.snapshot(monitor_index=0, grid=False)
        remaining = list(snap_dir.glob("*.png"))
        assert len(remaining) == tier3_vision.MAX_SAVED_SNAPSHOTS


# ---------------------------------------------------------------------------
# 6. win32_core Import-Time Prototypes, Cached Integrity & Filtered find_windows
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Requires Win32 user32 ctypes")
def test_win32_core_import_time_ctypes_and_cached_self_integrity(monkeypatch) -> None:
    # Verify 64-bit-safe prototypes configured at module import time
    assert win32_core.user32.GetDlgItem.restype == win32_core.HWND
    assert win32_core.user32.EnumWindows.argtypes is not None
    assert win32_core.user32.EnumChildWindows.argtypes is not None
    assert win32_core.user32.GetAncestor.restype == win32_core.HWND
    assert win32_core.user32.EnumDisplayMonitors.argtypes is not None
    assert win32_core.user32.GetProcessWindowStation.restype == win32_core.HANDLE
    assert win32_core.user32.GetThreadDesktop.restype == win32_core.HANDLE

    # Verify self process integrity is queried ONCE and cached across multiple calls
    monkeypatch.setattr(win32_core, "_SELF_INTEGRITY_CACHE", None)
    with patch(
        "scripts.win32_core._query_process_integrity_level",
        return_value=(win32_core.SECURITY_MANDATORY_MEDIUM_RID, "medium"),
    ) as mock_query:
        for _ in range(5):
            rid, label = win32_core.get_current_integrity_level()
            assert rid == win32_core.SECURITY_MANDATORY_MEDIUM_RID
            assert label == "medium"
            uipi = win32_core.check_uipi_access(0)
            assert uipi["allowed"] is True
        assert mock_query.call_count == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Win32 user32 ctypes")
def test_win32_core_find_windows_filters_before_open_process() -> None:
    fake_windows = [
        (101, False, "Hidden Target", "Notepad", 1111),
        (102, True, "Other App", "Chrome_WidgetWin_1", 2222),
        (103, True, "My Target Window", "Notepad", 3333),
    ]
    opened_pids: list[int] = []

    def _fake_enum(cb: Any, _lp: int) -> bool:
        for hwnd, _vis, _title, _cls, _pid in fake_windows:
            cb(hwnd, 0)
        return True

    def _fake_vis(hwnd: int) -> int:
        return int(next(v for h, v, *_ in fake_windows if h == hwnd))

    def _fake_title(hwnd: int) -> str:
        return next(t for h, _, t, *_ in fake_windows if h == hwnd)

    def _fake_cls(hwnd: int) -> str:
        return next(c for h, _, _, c, _ in fake_windows if h == hwnd)

    def _fake_tid_pid(hwnd: int, pid_ptr: Any) -> int:
        pid_val = next(p for h, _, _, _, p in fake_windows if h == hwnd)
        pid_ptr._obj.value = pid_val
        return 1

    def _fake_proc_name(pid: int) -> str:
        opened_pids.append(pid)
        return "notepad.exe"

    with (
        patch.object(win32_core.user32, "EnumWindows", side_effect=_fake_enum),
        patch.object(win32_core.user32, "IsWindowVisible", side_effect=_fake_vis),
        patch("scripts.win32_core._get_window_title", side_effect=_fake_title),
        patch("scripts.win32_core._get_window_class", side_effect=_fake_cls),
        patch.object(win32_core.user32, "GetWindowThreadProcessId", side_effect=_fake_tid_pid),
        patch("scripts.win32_core.get_process_name", side_effect=_fake_proc_name),
        patch.object(win32_core.user32, "GetWindowRect", return_value=1),
        patch.object(win32_core.user32, "IsIconic", return_value=0),
    ):
        found = win32_core.find_windows(title_query="Target", visible_only=True)

    assert len(found) == 1
    assert found[0]["hwnd"] == 103
    # Only the matching visible window (pid 3333) triggered get_process_name/OpenProcess!
    assert opened_pids == [3333]


# ---------------------------------------------------------------------------
# 7. tier25_ocr Generic.List PS Script, Thread-Safe Temp BMP & Warmup
# ---------------------------------------------------------------------------

def test_tier25_ocr_ps_script_uses_generic_list_and_temp_bmp_cleanup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    assert "[System.Collections.Generic.List[object]]::new()" in tier25_ocr._PS_OCR_SCRIPT
    assert "$wordsOut +=" not in tier25_ocr._PS_OCR_SCRIPT
    assert "$linesOut +=" not in tier25_ocr._PS_OCR_SCRIPT

    seen_paths: list[Path] = []
    fake_img = Image.new("RGB", (200, 80), (255, 255, 255))
    fake_mons = [
        {"index": 0, "left": 0, "top": 0, "right": 200, "bottom": 80, "width": 200, "height": 80, "is_primary": True}
    ]

    def _fake_recognize(path: Path) -> dict[str, Any]:
        p = Path(path)
        seen_paths.append(p)
        assert p.exists()
        return {"ok": True, "lang": "en-US", "lines": ["Hello"], "words": [{"text": "Hello", "x": 10, "y": 10, "w": 40, "h": 20}]}

    with (
        patch("scripts.display_mapper.list_monitors", return_value=fake_mons),
        patch("scripts.engines.tier25_ocr.capture_region_pil", return_value=fake_img),
        patch.object(tier25_ocr._WORKER, "recognize_file", side_effect=_fake_recognize),
    ):
        r1 = tier25_ocr.find_text_on_screen("Hello")
        r2 = tier25_ocr.find_text_on_screen("Hello")

    assert r1["ok"] is True and r2["ok"] is True
    assert len(seen_paths) == 2
    assert seen_paths[0] != seen_paths[1]  # Unique per-call temp path
    assert not seen_paths[0].exists()  # Cleaned up in finally
    assert not seen_paths[1].exists()  # Cleaned up in finally


def test_warm_ocr_worker_returns_bool() -> None:
    with patch.object(tier25_ocr._WORKER, "get_info", return_value={"ok": True, "lang": "en-US"}):
        assert tier25_ocr.warm_ocr_worker() is True
    with patch.object(tier25_ocr._WORKER, "get_info", side_effect=RuntimeError("boom")):
        assert tier25_ocr.warm_ocr_worker() is False


# ---------------------------------------------------------------------------
# 8. Pre-Release Polish Regressions (UIA_TIMEOUT Double-Click Guard,
#    Hoisted display_mapper & 1200ms Snapshot Default, Stale Daemon Recovery)
# ---------------------------------------------------------------------------

def test_click_uia_ref_timeout_does_not_double_click_via_vision() -> None:
    from scripts.fallback_router import FallbackRouter

    invoked_started = threading.Event()
    release_invoke = threading.Event()
    invoke_count = 0

    def _slow_invoke() -> None:
        nonlocal invoke_count
        invoke_count += 1
        invoked_started.set()
        release_invoke.wait(timeout=0.5)

    slow_btn = _FakeUiaElement(
        name="ModalAction",
        control_type=50000,
        rect=(100, 100, 220, 140),
        invoke_cb=_slow_invoke,
    )
    tier2_uia.UIA_REF_CACHE.clear()
    tier2_uia.UIA_REF_CACHE.set(
        "e1",
        {
            "ref": "e1",
            "hwnd": 777,
            "name": "ModalAction",
            "role": "Button",
            "rect": [100, 100, 220, 140],
            "center_phys": [160, 120],
            "norm_xy": [83.3, 111.1],
            "monitor": 0,
        },
        element=slow_btn,
        ttl_s=60.0,
    )

    fake_uia = _FakeUiaClient(slow_btn)
    router = FallbackRouter()
    try:
        with (
            patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(fake_uia, _FAKE_MOD)),
            patch("scripts.engines.tier2_uia.check_uipi_access", return_value={"allowed": True}),
            patch("scripts.engines.tier3_vision.click_vision_physical") as mock_phys,
        ):
            # Direct click_uia_ref returns UIA_TIMEOUT with invoke_in_flight=True
            res_direct = tier2_uia.click_uia_ref("e1", timeout_ms=40)
            assert res_direct["ok"] is False
            assert res_direct["code"] == "UIA_TIMEOUT"
            assert res_direct["invoke_in_flight"] is True
            assert res_direct["ref"] == "e1"
            assert invoked_started.is_set()
            assert invoke_count == 1
            release_invoke.set()

            # Through FallbackRouter.click(ref="e1"): MUST NOT fall through to physical Vision click
            with patch("scripts.engines.tier2_uia.click_uia_ref", return_value=res_direct):
                res_router = router.click({"ref": "e1"})
                assert res_router["ok"] is False
                assert res_router["code"] == "UIA_TIMEOUT"
                mock_phys.assert_not_called()

            # Even a bare UIA_TIMEOUT (without invoke_in_flight key) must NOT double-click
            with patch(
                "scripts.engines.tier2_uia.click_uia_ref",
                return_value={"ok": False, "code": "UIA_TIMEOUT", "error": "timed out"},
            ):
                res_bare = router.click({"ref": "e1"})
                assert res_bare["ok"] is False
                assert res_bare["code"] == "UIA_TIMEOUT"
                mock_phys.assert_not_called()
    finally:
        release_invoke.set()


def test_click_uia_text_timeout_guards_in_flight_invoke_and_allows_pre_invoke_ocr_fallback() -> None:
    from scripts.fallback_router import FallbackRouter

    fake_win = {"hwnd": 888, "title": "WinForms Demo", "process_name": "demo.exe", "class_name": "WindowsForms10"}
    router = FallbackRouter()

    # Case A: Invoke() is already in flight when UIA_TIMEOUT trips -> NO OCR/Vision fallback, NO false UIA miss
    release_invoke = threading.Event()
    invoke_hits = 0

    def _blocking_invoke() -> None:
        nonlocal invoke_hits
        invoke_hits += 1
        release_invoke.wait(timeout=0.5)

    btn = _FakeUiaElement(name="Submit", control_type=50000, rect=(50, 50, 150, 90), invoke_cb=_blocking_invoke)
    root = _FakeUiaElement(name="Form", control_type=50032, rect=(0, 0, 600, 400), children=[btn])
    fake_uia = _FakeUiaClient(root)

    try:
        with (
            patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(fake_uia, _FAKE_MOD)),
            patch("scripts.engines.tier2_uia.check_uipi_access", return_value={"allowed": True}),
        ):
            r_in_flight = tier2_uia.click_uia("Submit", hwnd=888, timeout_ms=40)
            assert r_in_flight["ok"] is False
            assert r_in_flight["code"] == "UIA_TIMEOUT"
            assert r_in_flight["invoke_in_flight"] is True
            assert invoke_hits == 1
    finally:
        release_invoke.set()

    with (
        patch.object(router, "_resolve_target", return_value=fake_win),
        patch("scripts.fallback_router.check_uipi_access", return_value={"allowed": True}),
        patch("scripts.engines.tier2_uia.click_uia", return_value=r_in_flight),
        patch("scripts.engines.tier25_ocr.find_text_on_screen") as mock_ocr,
        patch("scripts.engines.tier3_vision.click_vision_physical") as mock_phys,
    ):
        res_guard = router.click({"text": "Submit"})
        assert res_guard["ok"] is False
        assert res_guard["code"] == "UIA_TIMEOUT"
        assert res_guard["invoke_in_flight"] is True
        mock_ocr.assert_not_called()
        mock_phys.assert_not_called()
        assert router.cache.get(fake_win).uia_failures == 0

    # Case B: UIA_TIMEOUT happens BEFORE invoke (hung search) -> guard cancels late invoke, OCR fallback runs safely
    late_invokes = 0
    slow_btn = _FakeUiaElement(
        name="DelayedTarget",
        control_type=50000,
        rect=(50, 50, 150, 90),
        invoke_cb=lambda: None,
    )

    def _should_never_invoke() -> None:
        nonlocal late_invokes
        late_invokes += 1

    slow_btn._invoke_cb = _should_never_invoke
    slow_root = _FakeUiaElement(
        name="HungForm",
        control_type=50032,
        rect=(0, 0, 600, 400),
        delay_s=0.12,
        children=[slow_btn],
    )
    slow_uia = _FakeUiaClient(slow_root)
    with (
        patch("scripts.engines.tier2_uia._ensure_uia_client", return_value=(slow_uia, _FAKE_MOD)),
        patch("scripts.engines.tier2_uia.check_uipi_access", return_value={"allowed": True}),
    ):
        r_pre_invoke = tier2_uia.click_uia("DelayedTarget", hwnd=888, timeout_ms=30)
        assert r_pre_invoke["ok"] is False
        assert r_pre_invoke["code"] == "UIA_TIMEOUT"
        assert r_pre_invoke["invoke_in_flight"] is False
    # Wait for background search thread to finish and confirm _InvokeGuard blocked late Invoke()
    time.sleep(0.15)
    assert late_invokes == 0

    with (
        patch.object(router, "_resolve_target", return_value=fake_win),
        patch("scripts.fallback_router.check_uipi_access", return_value={"allowed": True}),
        patch("scripts.engines.tier2_uia.click_uia", return_value=r_pre_invoke),
        patch(
            "scripts.engines.tier25_ocr.find_text_on_screen",
            return_value={"ok": True, "center_phys": [100, 70], "matched_text": "DelayedTarget", "elapsed_ms": 12.0, "lines": ["DelayedTarget"]},
        ) as mock_ocr,
        patch(
            "scripts.engines.tier3_vision.click_vision_physical",
            return_value={"ok": True, "tier": "tier3_vision", "phys_xy": [100, 70]},
        ) as mock_phys,
    ):
        res_fb = router.click({"text": "DelayedTarget"})
        assert res_fb["ok"] is True
        assert res_fb["located_by"] == "tier25_ocr"
        mock_ocr.assert_called_once()
        mock_phys.assert_called_once()


def test_snapshot_uia_tree_hoists_display_mapper_and_defaults_to_1200ms() -> None:
    import inspect

    sig = inspect.signature(tier2_uia.snapshot_uia_tree)
    assert sig.parameters["timeout_ms"].default == 1200
    assert sig.parameters["timeout_ms"].default == tier2_uia.DEFAULT_UIA_TRANSACTION_TIMEOUT_MS
    assert tier2_uia.display_mapper is display_mapper
    src = inspect.getsource(tier2_uia._snapshot_uia_tree_sync)
    assert "from scripts.display_mapper import" not in src


def test_cli_stale_daemon_dead_pid_cleans_up_immediately_without_tcp_wait(tmp_path: Path, monkeypatch) -> None:
    import json
    from scripts import cli

    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_CACHED_INTEGRITY_TAG", "medium")
    (tmp_path / "session_medium.key").write_text("k" * 64, encoding="utf-8")
    daemon_file = tmp_path / "daemon_medium.json"
    daemon_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": 59991, "pid": 999999}),
        encoding="utf-8",
    )

    with (
        patch("scripts.cli._is_pid_alive", return_value=False) as mock_alive,
        patch("socket.create_connection", side_effect=AssertionError("Must not attempt TCP connect to dead PID")),
    ):
        t0 = time.perf_counter()
        st = cli._handle_daemon_cmd("status")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert st["ok"] is True
        assert isinstance(st.get("request_id"), str) and st["request_id"]
        assert st["data"] == {"running": False}
        assert st["warnings"] == []
        assert elapsed_ms < 100.0
        mock_alive.assert_called_once_with(999999)
        assert not daemon_file.exists()

    # Recreate stale file and verify `daemon stop` also cleans up cleanly without TCP connect
    daemon_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": 59991, "pid": 999998}),
        encoding="utf-8",
    )
    with (
        patch("scripts.cli._is_pid_alive", return_value=False),
        patch("socket.create_connection", side_effect=AssertionError("Must not attempt TCP connect to dead PID")),
    ):
        stop_res = cli._handle_daemon_cmd("stop")
        assert stop_res["ok"] is True
        assert not daemon_file.exists()


def test_cli_send_rpc_uses_short_connect_timeout_and_restores_read_timeout(tmp_path: Path, monkeypatch) -> None:
    import json
    import os
    import socket
    from scripts import cli

    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_CACHED_INTEGRITY_TAG", "medium")
    (tmp_path / "session_medium.key").write_text("s" * 64, encoding="utf-8")

    # 1. Verify connect uses short timeout (0.35s) and immediately restores full RPC read timeout (30.0s)
    recorded_connect_timeouts: list[float] = []
    recorded_sock_timeouts: list[float] = []

    class _FakeSock:
        def __enter__(self) -> "_FakeSock":
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

        def settimeout(self, val: float) -> None:
            recorded_sock_timeouts.append(val)

        def setsockopt(self, *_args: Any) -> None:
            return None

        def sendall(self, _data: bytes) -> None:
            return None

        def recv(self, _n: int) -> bytes:
            return b'{"ok":true,"pong":1}\n'

    daemon_file = tmp_path / "daemon_medium.json"
    daemon_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": 55123, "pid": os.getpid()}),
        encoding="utf-8",
    )

    def _fake_create_conn(_addr: tuple[str, int], timeout: float = 0.0) -> _FakeSock:
        recorded_connect_timeouts.append(timeout)
        return _FakeSock()

    with patch("socket.create_connection", side_effect=_fake_create_conn):
        resp = cli._send_rpc("ping", {}, timeout=30.0)
        assert resp == {"ok": True, "pong": 1}
        assert recorded_connect_timeouts == [cli._RPC_CONNECT_TIMEOUT_S]
        assert recorded_sock_timeouts == [30.0]

    # 2. Live PID + genuinely closed loopback port aborts in <=0.75s instead of ~2s Windows TCP refusal wait
    tmp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp_sock.bind(("127.0.0.1", 0))
    closed_port = tmp_sock.getsockname()[1]
    tmp_sock.close()

    daemon_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": closed_port, "pid": os.getpid()}),
        encoding="utf-8",
    )
    t0 = time.perf_counter()
    try:
        cli._send_rpc("ping", {}, timeout=5.0)
        raise AssertionError("Expected OSError/TimeoutError on closed port")
    except OSError:
        elapsed_s = time.perf_counter() - t0
        assert elapsed_s < 0.85, f"Expected fast connect abort (<0.85s), took {elapsed_s:.2f}s"
