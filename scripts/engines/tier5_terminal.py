"""Tier 5 facade re-exporting managed terminal and safe file APIs.

Implementation lives in ``scripts.engines.terminal`` (``proc.py`` and ``files.py``).
"""

from __future__ import annotations

import scripts.engines.terminal as _terminal
from scripts.engines.terminal import (  # noqa: F401
    DEFAULT_LIST_LIMIT, DEFAULT_MAX_OPERATIONS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_READ_LIMIT,
    DEFAULT_STATUS_LIMIT, DEFAULT_TIMEOUT_S, TIER_NAME, TerminalManager, _validate_safe_path,
    file_copy, file_list, file_move, file_read, file_write,
)

__all__ = list(_terminal.__all__)
