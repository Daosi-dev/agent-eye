"""Tests for Agent-Eye visual brand assets and lightweight native Win32 System Tray companion."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

from PIL import Image
import pytest

try:
    from scripts import tray_icon
except (AttributeError, ImportError):
    tray_icon = None  # type: ignore[assignment]

_needs_tray_win32 = pytest.mark.skipif(
    tray_icon is None,
    reason="tray_icon requires Windows ctypes.WINFUNCTYPE",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = REPO_ROOT / "media"


# ---------------------------------------------------------------------------
# 1. Brand Visual Assets Validation
# ---------------------------------------------------------------------------
def test_svg_assets_exist_and_valid_xml() -> None:
    expected = {
        "agent-eye-icon.svg": ("512", "512", ["Agent-Eye"]),
        "agent-eye-banner.svg": (
            "1200",
            "260",
            ["Agent-Eye", "antigravity-human-control", "5-Tier Hybrid Windows"],
        ),
        "architecture.svg": (
            "1120",
            "440",
            [
                "CLI / AI Agent",
                "Warm Daemon",
                "Smart Capability Router",
                "Raw CDP",
                "Fast UIA",
                "WinRT OCR",
                "Outer-Ruler Vision",
                "Low-Level ScanCode",
            ],
        ),
    }

    for filename, (exp_w, exp_h, needles) in expected.items():
        path = MEDIA_DIR / filename
        assert path.exists(), f"Missing SVG asset: {path}"
        raw = path.read_text(encoding="utf-8")
        assert len(raw) > 200
        root = ET.fromstring(raw)
        assert root.tag.endswith("svg")
        assert root.attrib.get("width") == exp_w
        assert root.attrib.get("height") == exp_h
        for needle in needles:
            assert needle in raw, f"Expected '{needle}' in {filename}"


def test_multi_resolution_ico_valid_and_loadable() -> None:
    ico_path = MEDIA_DIR / "agent-eye-icon.ico"
    assert ico_path.exists()
    with Image.open(ico_path) as im:
        sizes = set(im.info.get("sizes", []))
        required = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}
        assert required.issubset(sizes), f"Missing ICO sizes: {required - sizes}"

    if sys.platform == "win32":
        user32, _, _ = tray_icon._bind_win32()
        handle = user32.LoadImageW(None, str(ico_path), tray_icon.IMAGE_ICON, 16, 16, tray_icon.LR_LOADFROMFILE)
        assert handle, "Win32 LoadImageW failed to load agent-eye-icon.ico"
        user32.DestroyIcon(handle)


def test_social_preview_png_dimensions() -> None:
    png_path = MEDIA_DIR / "agent-eye-social.png"
    assert png_path.exists()
    with Image.open(png_path) as im:
        assert im.size == (1280, 640)
        assert im.mode in ("RGB", "RGBA")


# ---------------------------------------------------------------------------
# 2. Win32 Struct Layout, State Persistence & Formatters
# ---------------------------------------------------------------------------
@_needs_tray_win32
def test_notifyicondataw_x64_size() -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(tray_icon.NOTIFYICONDATAW) == 976


@_needs_tray_win32
def test_tray_state_file_read_write_and_integrity_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))

    p_med = tray_icon.write_tray_state(1111, hwnd=2222, integrity="medium", started_at=1700000000.0)
    p_high = tray_icon.write_tray_state(3333, hwnd=4444, integrity="high", started_at=1700000005.0)
    assert p_med.name == "tray_medium.json"
    assert p_high.name == "tray_high.json"

    st_med = tray_icon.read_tray_state("medium")
    st_high = tray_icon.read_tray_state("high")
    assert st_med == {"pid": 1111, "hwnd": 2222, "started_at": 1700000000.0, "integrity": "medium"}
    assert st_high == {"pid": 3333, "hwnd": 4444, "started_at": 1700000005.0, "integrity": "high"}

    # Mismatched expected_pid refuses to clear another instance's state file
    assert tray_icon.clear_tray_state("medium", expected_pid=9999) is False
    assert p_med.exists()
    assert tray_icon.clear_tray_state("medium", expected_pid=1111) is True
    assert not p_med.exists()
    assert p_high.exists()


@_needs_tray_win32
def test_tooltip_and_status_header_formatting() -> None:
    online = {"online": True, "integrity": "medium", "port": 54321}
    assert tray_icon.format_tooltip(online) == "Agent-Eye (Warm Daemon: Online · Medium · Port 54321)"
    assert tray_icon.format_status_header(online) == "Agent-Eye v2.2 · Daemon: Online (Medium)"

    high_online = {"online": True, "integrity": "high", "port": 60000}
    assert tray_icon.format_tooltip(high_online) == "Agent-Eye (Warm Daemon: Online · High · Port 60000)"
    assert tray_icon.format_status_header(high_online) == "Agent-Eye v2.2 · Daemon: Online (High)"

    offline = {"online": False, "integrity": "medium", "port": None}
    assert tray_icon.format_tooltip(offline) == "Agent-Eye (Warm Daemon: Offline · Medium)"
    assert tray_icon.format_status_header(offline) == "Agent-Eye v2.2 · Daemon: Offline (Medium)"

    # Verify Win32 szTip length guard (<= 127 chars)
    long_status = {"online": True, "integrity": "x" * 200, "port": 12345}
    assert len(tray_icon.format_tooltip(long_status)) <= 127


@_needs_tray_win32
def test_doctor_notification_formatting() -> None:
    healthy = {
        "ok": True,
        "dpi_awareness": "per_monitor_v2",
        "monitors": [{"index": 0}],
        "browsers_installed": {"chrome": "C:/chrome.exe"},
        "cdp_active": True,
        "cdp_port": 9222,
        "uia_available": True,
        "winrt_ocr": {"ok": True, "language": "en-US"},
        "elapsed_ms": 18.4,
    }
    title, body, flags = tray_icon.format_doctor_notification(healthy)
    assert title == "Agent-Eye Health Check"
    assert flags == tray_icon.NIIF_INFO
    assert "CDP :9222" in body
    assert "UIA OK" in body
    assert "OCR OK (en-US)" in body
    assert len(title) <= 63 and len(body) <= 255

    degraded = {
        "ok": True,
        "dpi_awareness": "system_dpi_aware",
        "monitors": [{"index": 0}],
        "browsers_installed": {},
        "cdp_active": False,
        "uia_available": False,
        "winrt_ocr": {"ok": False},
        "elapsed_ms": 42.0,
    }
    _, warn_body, warn_flags = tray_icon.format_doctor_notification(degraded)
    assert warn_flags == tray_icon.NIIF_WARNING
    assert "UIA unavailable" in warn_body
    assert "WinRT OCR warn" in warn_body

    failed = {"ok": False, "code": "DAEMON_UNAVAILABLE", "error": "Socket refused"}
    _, err_body, err_flags = tray_icon.format_doctor_notification(failed)
    assert err_flags == tray_icon.NIIF_WARNING
    assert "Socket refused" in err_body


@_needs_tray_win32
def test_build_menu_spec_structure() -> None:
    status = {"online": True, "integrity": "medium", "port": 51234}
    spec = tray_icon.build_menu_spec(status, hud_running=True)
    items = [entry for entry in spec if not entry["separator"]]

    assert items[0]["id"] == tray_icon.ID_STATUS_HEADER
    assert items[0]["enabled"] is False
    assert items[0]["label"] == "Agent-Eye v2.2 · Daemon: Online (Medium)"

    labels = [entry["label"] for entry in items[1:]]
    assert labels == [
        "Toggle Debug HUD (Ctrl+Alt+H)",
        "Run Health Check (Doctor)",
        "Restart Warm Daemon",
        "Stop Warm Daemon",
        "Open GitHub Repository",
        "Exit Tray",
    ]
    assert all(entry["enabled"] is True for entry in items[1:])

    hud_item = next(e for e in items if e["id"] == tray_icon.ID_TOGGLE_HUD)
    assert hud_item["checked"] is True


# ---------------------------------------------------------------------------
# 3. Lifecycle API (tray_status, tray_start, tray_stop, CLI main)
# ---------------------------------------------------------------------------
@_needs_tray_win32
def test_tray_status_stale_and_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))

    # Stale PID gets pruned automatically
    tray_icon.write_tray_state(44444, hwnd=55555, integrity="medium")
    with (
        patch.object(tray_icon, "is_process_alive", return_value=False),
        patch.object(tray_icon, "query_daemon_status", return_value={"online": False, "integrity": "medium", "port": None}),
    ):
        st = tray_icon.tray_status("medium")
        assert st["ok"] is True
        assert st["running"] is False
        assert st["pid"] is None
        assert st["integrity"] == "medium"
        assert st["daemon_online"] is False
        assert not tray_icon.get_tray_state_path("medium").exists()

    # Live tray + online daemon
    tray_icon.write_tray_state(7777, hwnd=8888, integrity="medium", started_at=1700000123.0)
    with (
        patch.object(tray_icon, "is_process_alive", return_value=True),
        patch.object(tray_icon, "query_daemon_status", return_value={"online": True, "integrity": "medium", "port": 55123}),
    ):
        st2 = tray_icon.tray_status("medium")
        assert st2["ok"] is True
        assert st2["running"] is True
        assert st2["pid"] == 7777
        assert st2["daemon_online"] is True
        assert st2["daemon_port"] == 55123


@_needs_tray_win32
def test_tray_start_already_running_and_fresh_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))

    # Already running -> no subprocess spawned
    tray_icon.write_tray_state(8123, hwnd=9123, integrity="medium")
    with (
        patch.object(tray_icon, "is_process_alive", return_value=True),
        patch("scripts.tray_icon.subprocess.Popen") as mock_popen,
    ):
        res = tray_icon.tray_start("medium")
        assert res["ok"] is True
        assert res["action"] == "start"
        assert res["pid"] == 8123
        assert res["running"] is True
        assert res["already_running"] is True
        mock_popen.assert_not_called()

    # Fresh start -> spawns detached pythonw/python process and waits for state file
    tray_icon.clear_tray_state("medium")
    fake_proc = MagicMock()
    fake_proc.pid = 9001
    fake_proc.poll.return_value = None

    def _fake_popen(*_args, **_kwargs):
        tray_icon.write_tray_state(9001, hwnd=9999, integrity="medium")
        return fake_proc

    with (
        patch("scripts.tray_icon.subprocess.Popen", side_effect=_fake_popen) as mock_popen,
        patch.object(tray_icon, "is_process_alive", side_effect=lambda p: p == 9001),
    ):
        res2 = tray_icon.tray_start("medium", wait_timeout=0.5)
        assert res2["ok"] is True
        assert res2["action"] == "start"
        assert res2["pid"] == 9001
        assert res2["running"] is True
        assert res2["already_running"] is False
        mock_popen.assert_called_once()
        cmd = mock_popen.call_args.args[0]
        assert cmd[-3:] == ["-m", "scripts.tray_icon", "run"]


@_needs_tray_win32
def test_tray_stop_wm_close_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_CONTROL_HOME", str(tmp_path))

    # Nothing running
    res_idle = tray_icon.tray_stop("medium")
    assert res_idle["ok"] is True
    assert res_idle["action"] == "stop"
    assert res_idle["stopped"] is False

    # Running -> exits cleanly after WM_CLOSE
    tray_icon.write_tray_state(6100, hwnd=7100, integrity="medium")
    alive_states = iter([True, False])
    with (
        patch.object(tray_icon, "is_process_alive", side_effect=lambda _p: next(alive_states, False)),
        patch.object(tray_icon, "_send_wm_close_to_tray", return_value=True) as mock_close,
        patch.object(tray_icon, "_terminate_pid") as mock_term,
    ):
        res_clean = tray_icon.tray_stop("medium", timeout=0.5)
        assert res_clean["ok"] is True
        assert res_clean["action"] == "stop"
        assert res_clean["stopped"] is True
        assert res_clean["pid"] == 6100
        mock_close.assert_called_once_with(7100, 6100)
        mock_term.assert_not_called()
        assert not tray_icon.get_tray_state_path("medium").exists()

    # Running -> ignores WM_CLOSE, falls back to _terminate_pid
    tray_icon.write_tray_state(6200, hwnd=7200, integrity="medium")
    terminated = {"done": False}

    def _alive(_p: int) -> bool:
        return not terminated["done"]

    def _term(_p: int) -> bool:
        terminated["done"] = True
        return True

    with (
        patch.object(tray_icon, "is_process_alive", side_effect=_alive),
        patch.object(tray_icon, "_send_wm_close_to_tray", return_value=True),
        patch.object(tray_icon, "_terminate_pid", side_effect=_term) as mock_term,
    ):
        res_fb = tray_icon.tray_stop("medium", timeout=0.12)
        assert res_fb["ok"] is True
        assert res_fb["stopped"] is True
        mock_term.assert_called_once_with(6200)


@_needs_tray_win32
def test_tray_worker_actions_enqueue_notifications() -> None:
    app = tray_icon.AgentEyeTrayApp()
    enqueued: list[tuple[str, object]] = []
    app._enqueue_ui = lambda kind, payload=None: enqueued.append((kind, payload))  # type: ignore[method-assign]

    with (
        patch.object(tray_icon, "query_hud_running", return_value=False),
        patch.object(tray_icon, "send_daemon_rpc", return_value={"ok": True, "running": True}) as mock_rpc,
        patch.object(app, "_refresh_status"),
    ):
        app._worker_toggle_hud()
        mock_rpc.assert_called_once_with("hud", {"action": "on"}, timeout=5.0)
        assert enqueued[-1][0] == "balloon"
        assert "ON" in enqueued[-1][1][1]  # type: ignore[index]

    with (
        patch.object(
            tray_icon,
            "send_daemon_rpc",
            return_value={
                "ok": True,
                "uia_available": True,
                "winrt_ocr": {"ok": True, "language": "en-US"},
                "monitors": [{"index": 0}],
                "cdp_active": False,
                "dpi_awareness": "per_monitor_v2",
                "elapsed_ms": 12.0,
            },
        ),
        patch.object(app, "_refresh_status"),
    ):
        app._worker_run_doctor()
        assert enqueued[-1][0] == "balloon"
        assert "All tiers ready" in enqueued[-1][1][1]  # type: ignore[index]

    with (
        patch.object(tray_icon, "manage_daemon", return_value={"ok": True}),
        patch.object(app, "_refresh_status"),
    ):
        app._status = {"online": True, "integrity": "medium", "port": 55555}
        app._worker_restart_daemon()
        assert "restarted" in enqueued[-1][1][1].lower()  # type: ignore[index]
        app._worker_stop_daemon()
        assert "stopped" in enqueued[-1][1][1].lower()  # type: ignore[index]


@_needs_tray_win32
def test_cli_main_json_outputs(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(
        tray_icon,
        "tray_status",
        return_value={"ok": True, "running": False, "pid": None, "integrity": "medium", "daemon_online": False},
    ):
        rc = tray_icon.main(["status"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["running"] is False
        assert out["daemon_online"] is False

    with patch.object(
        tray_icon,
        "tray_stop",
        return_value={"ok": True, "action": "stop", "stopped": False, "running": False, "pid": None},
    ):
        rc2 = tray_icon.main(["stop"])
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["action"] == "stop"
        assert out2["stopped"] is False

    # Bare invocation (`pythonw -m scripts.tray_icon`) defaults to `run`
    with patch.object(tray_icon, "tray_run", return_value=0) as mock_run:
        assert tray_icon.main([]) == 0
        mock_run.assert_called_once()
