"""Tier 5: Managed Terminal Execution & Safe File Operations."""

from __future__ import annotations

from typing import Any

TIER_NAME = "tier5_terminal"

DEFAULT_TIMEOUT_S = 60.0
DEFAULT_MAX_OUTPUT_BYTES = 2_000_000
DEFAULT_MAX_OPERATIONS = 200
DEFAULT_STATUS_LIMIT = 6_000
DEFAULT_READ_LIMIT = 65_536
DEFAULT_LIST_LIMIT = 200


def _err(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "tier": TIER_NAME, "code": code, "error": message, **extra}


from .files import _validate_safe_path, file_copy, file_list, file_move, file_read, file_write
from .proc import TerminalManager

__all__ = [
    "TIER_NAME",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_OPERATIONS",
    "DEFAULT_STATUS_LIMIT",
    "DEFAULT_READ_LIMIT",
    "DEFAULT_LIST_LIMIT",
    "TerminalManager",
    "_validate_safe_path",
    "file_read",
    "file_write",
    "file_copy",
    "file_move",
    "file_list",
]
