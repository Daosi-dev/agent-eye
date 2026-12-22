"""Shared pytest configuration for Agent-Eye tests."""

from __future__ import annotations

from pathlib import Path
import sys
import types

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _install_non_windows_import_stubs() -> None:
    """Allow importing tier1_browser on POSIX hosts lacking winreg/websockets."""
    if sys.platform == "win32":
        return

    if "winreg" not in sys.modules:
        try:
            import winreg  # noqa: F401
        except ImportError:
            winreg_stub = types.ModuleType("winreg")
            winreg_stub.HKEY_LOCAL_MACHINE = 0x80000002  # type: ignore[attr-defined]
            winreg_stub.HKEY_CURRENT_USER = 0x80000001  # type: ignore[attr-defined]
            winreg_stub.OpenKey = lambda *_a, **_kw: (_ for _ in ()).throw(OSError("winreg unavailable"))  # type: ignore[attr-defined]
            winreg_stub.QueryValueEx = lambda *_a, **_kw: (_ for _ in ()).throw(OSError("winreg unavailable"))  # type: ignore[attr-defined]
            sys.modules["winreg"] = winreg_stub

    if "websockets" not in sys.modules:
        try:
            import websockets.sync.client  # noqa: F401
        except ImportError:
            ws_mod = types.ModuleType("websockets")
            ws_sync = types.ModuleType("websockets.sync")
            ws_client = types.ModuleType("websockets.sync.client")

            def _missing_connect(*_args, **_kwargs):
                raise RuntimeError("websockets is not installed in this test environment")

            ws_client.connect = _missing_connect  # type: ignore[attr-defined]
            ws_sync.client = ws_client  # type: ignore[attr-defined]
            ws_mod.sync = ws_sync  # type: ignore[attr-defined]
            sys.modules["websockets"] = ws_mod
            sys.modules["websockets.sync"] = ws_sync
            sys.modules["websockets.sync.client"] = ws_client


_install_non_windows_import_stubs()
