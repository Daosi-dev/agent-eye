"""Modular Smart Capability Router package for agent-eye."""

from scripts.router.core import FallbackRouter
from scripts.router.helpers import (
    BROWSER_PROCESSES,
    CANVAS_APP_PREFIXES,
    GATE_TEXT_MARKERS,
    RouteCache,
    RouteStats,
    _call_with_supported_kwargs,
    classify_window,
    detect_human_gate,
)

__all__ = [
    "BROWSER_PROCESSES",
    "CANVAS_APP_PREFIXES",
    "GATE_TEXT_MARKERS",
    "FallbackRouter",
    "RouteCache",
    "RouteStats",
    "_call_with_supported_kwargs",
    "classify_window",
    "detect_human_gate",
]
