"""UIA CLSIDs, property/pattern IDs, control type tables, and state serializers."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from scripts.win32_core import _format_runtime_id

CLSID_CUIAutomation8 = "{e22ad333-b25f-460c-83d0-0581107395c9}"
CLSID_CUIAutomation = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
DEFAULT_UIA_TRANSACTION_TIMEOUT_MS = 1200
DEFAULT_UIA_CONNECTION_TIMEOUT_MS = 500

# Pattern IDs
UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_RANGE_VALUE_PATTERN_ID = 10003
UIA_SCROLL_PATTERN_ID = 10004
UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015

# Property IDs
UIA_RUNTIME_ID_PROPERTY_ID = 30000
UIA_BOUNDING_RECTANGLE_PROPERTY_ID = 30001
UIA_CONTROL_TYPE_PROPERTY_ID = 30003
UIA_NAME_PROPERTY_ID = 30005
UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID = 30009
UIA_IS_ENABLED_PROPERTY_ID = 30010
UIA_AUTOMATION_ID_PROPERTY_ID = 30011
UIA_IS_OFFSCREEN_PROPERTY_ID = 30022
UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID = 30028
UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID = 30031
UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID = 30033
UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID = 30034
UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID = 30036
UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID = 30041
UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID = 30043
UIA_VALUE_VALUE_PROPERTY_ID = 30045
UIA_VALUE_IS_READONLY_PROPERTY_ID = 30046
UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID = 30051

PROPERTY_CONDITION_FLAGS_NONE = 0
PROPERTY_CONDITION_FLAGS_IGNORE_CASE = 1
PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING = 2

SCROLL_AMOUNT_LARGE_DECREMENT = 0
SCROLL_AMOUNT_SMALL_DECREMENT = 1
SCROLL_AMOUNT_NO_AMOUNT = 2
SCROLL_AMOUNT_LARGE_INCREMENT = 3
SCROLL_AMOUNT_SMALL_INCREMENT = 4

TOGGLE_STATE_NAMES: dict[int, str] = {0: "off", 1: "on", 2: "indeterminate"}
EXPAND_COLLAPSE_STATE_NAMES: dict[int, str] = {
    0: "collapsed", 1: "expanded", 2: "partially_expanded", 3: "leaf",
}
_REF_TOKEN_RE = re.compile(r"^e\d+$", re.IGNORECASE)

_CACHE_PROPERTY_IDS: tuple[int, ...] = (
    UIA_RUNTIME_ID_PROPERTY_ID, UIA_BOUNDING_RECTANGLE_PROPERTY_ID, UIA_CONTROL_TYPE_PROPERTY_ID,
    UIA_NAME_PROPERTY_ID, UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID, UIA_IS_ENABLED_PROPERTY_ID,
    UIA_AUTOMATION_ID_PROPERTY_ID, UIA_IS_OFFSCREEN_PROPERTY_ID,
    UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_VALUE_VALUE_PROPERTY_ID,
    UIA_VALUE_IS_READONLY_PROPERTY_ID, UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID,
)

INTERACTIVE_CONTROL_TYPES: dict[int, str] = {
    50000: "Button", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
    50007: "ListItem", 50011: "MenuItem", 50013: "RadioButton", 50015: "Slider", 50016: "Spinner",
    50019: "TabItem", 50024: "TreeItem", 50031: "SplitButton",
}
CONTROL_TYPE_NAMES: dict[int, str] = {
    **INTERACTIVE_CONTROL_TYPES,
    50001: "Calendar", 50006: "Image", 50008: "List", 50009: "Menu", 50010: "MenuBar",
    50012: "ProgressBar", 50014: "ScrollBar", 50017: "StatusBar", 50018: "Tab", 50020: "Text",
    50021: "ToolBar", 50022: "ToolTip", 50023: "Tree", 50025: "Custom", 50026: "Group",
    50027: "Thumb", 50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50032: "Window",
    50033: "Pane", 50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar",
    50038: "Separator",
}

# Leaf UIA types with no distinct interactive descendants; transparent layout wrappers may lack rect at depth 0
_LEAF_NON_CONTAINER_TYPES: frozenset[int] = frozenset({
    50000, 50002, 50004, 50005, 50006, 50012, 50013, 50014, 50015, 50020, 50022, 50027, 50038,
})
_TRANSPARENT_CONTAINER_TYPES: frozenset[int] = frozenset({50025, 50026, 50030, 50032, 50033})

_SUPPORTED_PATTERN_OPS: frozenset[str] = frozenset({
    "invoke", "press", "toggle", "select", "expand", "collapse", "set_text", "set_value",
    "increment", "decrement", "scroll_up", "scroll_down", "scroll_left", "scroll_right", "focus",
})


def serialize_toggle_state(state: Any) -> str:
    """Serialize UIA ToggleState enum integer to canonical string label."""
    try:
        return TOGGLE_STATE_NAMES.get(int(state), "unknown")
    except Exception:
        return "unknown"


def serialize_expand_collapse_state(state: Any) -> str:
    """Serialize UIA ExpandCollapseState enum integer to canonical string label."""
    try:
        return EXPAND_COLLAPSE_STATE_NAMES.get(int(state), "unknown")
    except Exception:
        return "unknown"


def _runtime_id_digest(rid: tuple[int, ...] | list[int] | str | None) -> str:
    rid_str = _format_runtime_id(rid)
    return hashlib.sha256(rid_str.encode("utf-8")).hexdigest()[:16] if rid_str else ""
