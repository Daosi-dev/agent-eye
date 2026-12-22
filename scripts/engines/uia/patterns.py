"""UIA cached/live property readers, ref identity verification, and pattern execution."""

from __future__ import annotations

import math
from typing import Any

from scripts.win32_core import _format_runtime_id, get_process_generation, user32
from scripts.engines.uia.cache import _InvokeGuard
from scripts.engines.uia.constants import (
    SCROLL_AMOUNT_LARGE_DECREMENT, SCROLL_AMOUNT_LARGE_INCREMENT, SCROLL_AMOUNT_NO_AMOUNT,
    SCROLL_AMOUNT_SMALL_DECREMENT, SCROLL_AMOUNT_SMALL_INCREMENT,
    UIA_EXPAND_COLLAPSE_PATTERN_ID, UIA_INVOKE_PATTERN_ID,
    UIA_IS_ENABLED_PROPERTY_ID, UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID,
    UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID,
    UIA_RANGE_VALUE_PATTERN_ID, UIA_RUNTIME_ID_PROPERTY_ID, UIA_SCROLL_PATTERN_ID,
    UIA_SELECTION_ITEM_PATTERN_ID, UIA_TOGGLE_PATTERN_ID, UIA_VALUE_IS_READONLY_PROPERTY_ID,
    UIA_VALUE_PATTERN_ID, UIA_VALUE_VALUE_PROPERTY_ID, _SUPPORTED_PATTERN_OPS,
    _runtime_id_digest, serialize_expand_collapse_state, serialize_toggle_state,
)


def _read_rect_tuple(rc: Any) -> tuple[int, int, int, int] | None:
    if rc is None:
        return None
    try:
        left, top, right, bottom = int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
    except AttributeError:
        try:
            left, top, right, bottom = int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3])
        except Exception:
            return None
    except Exception:
        return None
    return (left, top, right, bottom) if right > left and bottom > top else None


def _read_cached_bounds(el: Any, is_offscreen: bool = False) -> tuple[int, int, int, int] | None:
    if is_offscreen:
        return None
    for attr in ("CachedBoundingRectangle", "CurrentBoundingRectangle"):
        try:
            return _read_rect_tuple(getattr(el, attr))
        except Exception:
            continue
    return None


def _read_cached_str_prop(el: Any, attr: str, fallback_attr: str | None = None) -> str:
    for name in (attr, fallback_attr):
        if not name:
            continue
        try:
            val = getattr(el, name)
            if isinstance(val, str):
                return val.strip()
        except Exception:
            continue
    return ""


def _read_cached_bool_prop(el: Any, attr: str, default: bool = False) -> bool:
    try:
        return bool(getattr(el, attr))
    except Exception:
        return default


def _get_prop_value(el: Any, prop_id: int, cached: bool = True) -> Any:
    ex_fn = "GetCachedPropertyValueEx" if cached else "GetCurrentPropertyValueEx"
    fn = "GetCachedPropertyValue" if cached else "GetCurrentPropertyValue"
    if hasattr(el, ex_fn):
        return getattr(el, ex_fn)(prop_id, True)
    if hasattr(el, fn):
        return getattr(el, fn)(prop_id)
    return None


def _read_cached_value(el: Any) -> str:
    try:
        val = _get_prop_value(el, UIA_VALUE_VALUE_PROPERTY_ID, cached=True)
        return val.strip() if isinstance(val, str) else ""
    except Exception:
        return ""


def _read_cached_runtime_id(el: Any) -> tuple[int, ...] | None:
    try:
        rid = _get_prop_value(el, UIA_RUNTIME_ID_PROPERTY_ID, cached=True)
        return tuple(int(x) for x in rid) if isinstance(rid, (tuple, list)) and rid else None
    except Exception:
        return None


def _read_cached_bool_prop_id(el: Any, prop_id: int) -> bool | None:
    """Read a cached UIA BOOL property without extra COM RPCs; ignores COM NotSupportedValue objects."""
    try:
        val = _get_prop_value(el, prop_id, cached=True)
        return bool(val) if isinstance(val, (bool, int)) else None
    except Exception:
        return None


def _read_cached_patterns(el: Any, is_enabled: bool) -> list[str]:
    """Derive mutation-authorized operation labels purely from cached UIA pattern availability."""
    patterns: list[str] = []
    for prop_id, ops, ro_prop in (
        (UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID, ("invoke",), None),
        (UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID, ("toggle",), None),
        (UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID, ("select",), None),
        (UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID, ("expand", "collapse"), None),
        (UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, ("set_text",), UIA_VALUE_IS_READONLY_PROPERTY_ID),
        (UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID, ("set_value", "increment", "decrement"), UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID),
        (UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID, ("scroll_up", "scroll_down", "scroll_left", "scroll_right"), None),
    ):
        if _read_cached_bool_prop_id(el, prop_id):
            if ro_prop is None or _read_cached_bool_prop_id(el, ro_prop) is not True:
                patterns.extend(ops)
    if is_enabled and _read_cached_bool_prop(el, "CachedIsKeyboardFocusable", False):
        patterns.append("focus")
    return patterns


def _read_live_runtime_id(el: Any) -> tuple[int, ...] | None:
    if el is None:
        return None
    try:
        rid = el.GetRuntimeId() if hasattr(el, "GetRuntimeId") else el.GetCurrentPropertyValue(UIA_RUNTIME_ID_PROPERTY_ID)
        return tuple(int(x) for x in rid) if isinstance(rid, (tuple, list)) and rid else None
    except Exception:
        return None


def _read_live_bool_prop(el: Any, prop_id: int, attr_name: str) -> bool | None:
    if el is None:
        return None
    try:
        if hasattr(el, attr_name):
            val = getattr(el, attr_name)
            if isinstance(val, (bool, int)):
                return bool(val)
    except Exception:
        pass
    try:
        val = _get_prop_value(el, prop_id, cached=False)
        return bool(val) if isinstance(val, (bool, int)) else None
    except Exception:
        return None


def _get_element_bounds(el: Any) -> tuple[int, int, int, int] | None:
    try:
        return None if getattr(el, "CurrentIsOffscreen", 0) else _read_rect_tuple(el.CurrentBoundingRectangle)
    except Exception:
        return None


def _query_pattern(el: Any, pat_id: int, mod: Any, iface_name: str) -> Any | None:
    unk = el.GetCurrentPattern(pat_id)
    if not unk:
        return None
    iface = getattr(mod, iface_name, None) if mod is not None else None
    return unk.QueryInterface(iface) if iface is not None and hasattr(unk, "QueryInterface") else unk


def _parse_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _verify_ref_identity(
    entry: dict[str, Any],
    live_el: Any | None,
    *,
    requested_hwnd: int | None = None,
    expected_process_generation: str | None = None,
    expected_runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> dict[str, Any] | None:
    ref = str(entry.get("ref", ""))
    entry_hwnd = int(entry.get("hwnd") or 0)
    if requested_hwnd and entry_hwnd and int(requested_hwnd) != entry_hwnd:
        return {
            "ok": False, "code": "STALE_STATE", "ref": ref,
            "error": f"Cached ref '{ref}' hwnd {entry_hwnd} does not match target hwnd {int(requested_hwnd)}.",
        }

    cached_rid = entry.get("runtime_id")
    cached_rid_digest = str(entry.get("runtime_id_digest") or _runtime_id_digest(cached_rid))
    if expected_runtime_id is not None:
        exp_str = _format_runtime_id(expected_runtime_id)
        if exp_str and cached_rid is not None and exp_str not in (_format_runtime_id(cached_rid), cached_rid_digest):
            return {"ok": False, "code": "STALE_STATE", "ref": ref, "error": f"Cached ref '{ref}' runtime_id does not match expected runtime_id."}

    cached_gen = str(entry.get("process_generation") or "")
    if expected_process_generation and cached_gen and str(expected_process_generation) != cached_gen:
        return {
            "ok": False, "code": "PROCESS_GENERATION_MISMATCH", "ref": ref,
            "expected_process_generation": str(expected_process_generation),
            "cached_process_generation": cached_gen,
            "error": f"Cached ref '{ref}' process generation mismatch.",
        }

    live_rid = _read_live_runtime_id(live_el) if (live_el is not None and cached_rid is not None) else None
    if live_rid is not None and cached_rid is not None and tuple(live_rid) != tuple(cached_rid):
        return {"ok": False, "code": "STALE_STATE", "ref": ref, "error": f"Cached ref '{ref}' runtime_id changed since snapshot."}

    target_gen = str(expected_process_generation or cached_gen)
    if target_gen and entry_hwnd:
        rid_for_hash = _format_runtime_id(live_rid if live_rid is not None else cached_rid)
        pid_hint = None if user32 is not None else entry.get("pid")
        live_gen = get_process_generation(entry_hwnd, pid=pid_hint, runtime_id=rid_for_hash)
        if live_gen and live_gen != target_gen:
            return {
                "ok": False, "code": "PROCESS_GENERATION_MISMATCH", "ref": ref,
                "expected_process_generation": target_gen, "live_process_generation": live_gen,
                "error": f"Window or process generation changed for ref '{ref}'.",
            }
    return None


def _try_invoke_semantic_patterns(el: Any, mod: Any, invoke_guard: _InvokeGuard | None = None) -> str | None:
    """Invoke UIA Invoke/Toggle/SelectionItem silently in background; returns pattern name or None."""
    for pat_id, iface_name, method_name in (
        (UIA_INVOKE_PATTERN_ID, "IUIAutomationInvokePattern", "Invoke"),
        (UIA_TOGGLE_PATTERN_ID, "IUIAutomationTogglePattern", "Toggle"),
        (UIA_SELECTION_ITEM_PATTERN_ID, "IUIAutomationSelectionItemPattern", "Select"),
    ):
        if invoke_guard is not None and invoke_guard.cancelled:
            return None
        try:
            pat = _query_pattern(el, pat_id, mod, iface_name)
            if pat is not None:
                if invoke_guard is not None and not invoke_guard.try_start_invoke():
                    return None
                getattr(pat, method_name)()
                return method_name
        except Exception:
            if invoke_guard is not None:
                invoke_guard.clear_invoke_on_error()
    return None


def _cancel_resp(op: str, msg: str) -> dict[str, Any]:
    return {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": msg}


def _ok_resp(pattern: str, op: str, **extra: Any) -> dict[str, Any]:
    return {"ok": True, "tier": "tier2_uia", "background": True, "pattern": pattern, "operation": op, **extra}


_SIMPLE_PATTERNS: dict[str, tuple[int, str, str, str]] = {
    "invoke": (UIA_INVOKE_PATTERN_ID, "IUIAutomationInvokePattern", "Invoke", "Invoke"),
    "press": (UIA_INVOKE_PATTERN_ID, "IUIAutomationInvokePattern", "Invoke", "Invoke"),
    "toggle": (UIA_TOGGLE_PATTERN_ID, "IUIAutomationTogglePattern", "Toggle", "Toggle"),
    "select": (UIA_SELECTION_ITEM_PATTERN_ID, "IUIAutomationSelectionItemPattern", "Select", "Select"),
}

_SCROLL_AXES: dict[str, tuple[bool, bool, str, int]] = {
    "scroll_up": (True, False, "Decrement", SCROLL_AMOUNT_LARGE_DECREMENT),
    "scroll_down": (True, False, "Increment", SCROLL_AMOUNT_LARGE_INCREMENT),
    "scroll_left": (False, True, "Decrement", SCROLL_AMOUNT_LARGE_DECREMENT),
    "scroll_right": (False, True, "Increment", SCROLL_AMOUNT_LARGE_INCREMENT),
}


def _execute_pattern_on_element(
    el: Any, mod: Any, operation: str, *, value: Any = None, invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    """Execute one pattern-authorized mutation directly on el (ControlType is never consulted)."""
    op = str(operation or "").strip().lower()
    if op not in _SUPPORTED_PATTERN_OPS:
        return {"ok": False, "code": "INVALID_ACTION", "operation": op, "error": f"Unsupported UIA pattern operation '{operation}'."}
    if invoke_guard is not None and invoke_guard.cancelled:
        return _cancel_resp(op, f"UIA '{op}' cancelled after timeout before execution.")

    def _begin() -> bool:
        return invoke_guard is None or invoke_guard.try_start_invoke()

    def _rollback() -> None:
        if invoke_guard is not None:
            invoke_guard.clear_invoke_on_error()

    try:
        if op in _SIMPLE_PATTERNS:
            pat_id, iface, method, label = _SIMPLE_PATTERNS[op]
            pat = _query_pattern(el, pat_id, mod, iface)
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": f"{label}Pattern unavailable."}
            if not _begin():
                return _cancel_resp(op, f"Cancelled before {method}.")
            getattr(pat, method)()
            extra = {"toggle_state": serialize_toggle_state(getattr(pat, "CurrentToggleState", None))} if op == "toggle" else {}
            return _ok_resp(label, op, **extra)

        if op in ("expand", "collapse"):
            pat = _query_pattern(el, UIA_EXPAND_COLLAPSE_PATTERN_ID, mod, "IUIAutomationExpandCollapsePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "ExpandCollapsePattern unavailable."}
            cur_state = serialize_expand_collapse_state(getattr(pat, "CurrentExpandCollapseState", None))
            if cur_state == "leaf":
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "expand_collapse_state": "leaf", "error": f"Cannot {op} a leaf element."}
            if not _begin():
                return _cancel_resp(op, f"Cancelled before {op}.")
            pat.Expand() if op == "expand" else pat.Collapse()
            return _ok_resp("ExpandCollapse", op, previous_state=cur_state, expand_collapse_state=serialize_expand_collapse_state(getattr(pat, "CurrentExpandCollapseState", None)))

        if op == "set_text":
            if value is None:
                return {"ok": False, "code": "INVALID_VALUE", "operation": op, "error": "set_text requires a non-null value."}
            pat = _query_pattern(el, UIA_VALUE_PATTERN_ID, mod, "IUIAutomationValuePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "error": "ValuePattern unavailable."}
            if bool(getattr(pat, "CurrentIsReadOnly", False)):
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "readonly": True, "error": "ValuePattern is read-only."}
            if not _begin():
                return _cancel_resp(op, "Cancelled before SetValue.")
            pat.SetValue(str(value))
            return _ok_resp("ValuePattern", op)

        if op in ("set_value", "increment", "decrement"):
            pat = _query_pattern(el, UIA_RANGE_VALUE_PATTERN_ID, mod, "IUIAutomationRangeValuePattern")
            if pat is None:
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "error": "RangeValuePattern unavailable."}
            if bool(getattr(pat, "CurrentIsReadOnly", False)):
                return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "operation": op, "readonly": True, "error": "RangeValuePattern is read-only."}
            cur_min = _parse_finite_float(getattr(pat, "CurrentMinimum", None))
            cur_max = _parse_finite_float(getattr(pat, "CurrentMaximum", None))
            has_bounds = cur_min is not None and cur_max is not None and cur_max >= cur_min
            if op == "set_value":
                target = _parse_finite_float(value)
                if target is None:
                    return {"ok": False, "code": "INVALID_VALUE", "operation": op, "error": "set_value requires a finite numeric value."}
                if has_bounds and (target < cur_min or target > cur_max):  # type: ignore[operator]
                    return {"ok": False, "code": "INVALID_VALUE", "operation": op, "min": cur_min, "max": cur_max, "error": f"Value {target} is outside [{cur_min}, {cur_max}]."}
                if not _begin():
                    return _cancel_resp(op, "Cancelled before RangeValue.SetValue.")
                pat.SetValue(target)
                return _ok_resp("RangeValuePattern", op, value=target, min=cur_min, max=cur_max)
            step = _parse_finite_float(getattr(pat, "CurrentSmallChange", None))
            if step is None or step <= 0.0:
                return {"ok": False, "code": "UIA_INVALID_STEP", "operation": op, "small_change": getattr(pat, "CurrentSmallChange", None), "error": "RangeValuePattern requires a positive finite SmallChange for increment/decrement."}
            cur_val = _parse_finite_float(getattr(pat, "CurrentValue", None))
            if cur_val is None:
                return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": "RangeValuePattern CurrentValue is not finite."}
            next_val = cur_val + step if op == "increment" else cur_val - step
            if has_bounds:
                next_val = max(cur_min, min(cur_max, next_val))  # type: ignore[type-var]
            if not _begin():
                return _cancel_resp(op, f"Cancelled before {op}.")
            pat.SetValue(next_val)
            return _ok_resp("RangeValuePattern", op, previous_value=cur_val, value=next_val, step=step)

        if op in _SCROLL_AXES:
            pat = _query_pattern(el, UIA_SCROLL_PATTERN_ID, mod, "IUIAutomationScrollPattern")
            if pat is None:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": "ScrollPattern unavailable."}
            vertical, horizontal, direction, _ = _SCROLL_AXES[op]
            cap_attr = "CurrentVerticallyScrollable" if vertical else "CurrentHorizontallyScrollable"
            if hasattr(pat, cap_attr) and getattr(pat, cap_attr) is False:
                return {"ok": False, "code": "UIA_PATTERN_UNSUPPORTED", "operation": op, "error": f"Element is not {'vertically' if vertical else 'horizontally'} scrollable."}
            use_small = str(value or "").strip().lower() == "small"
            scale = "Small" if use_small else "Large"
            fallback_map = {
                ("Small", "Decrement"): SCROLL_AMOUNT_SMALL_DECREMENT, ("Large", "Decrement"): SCROLL_AMOUNT_LARGE_DECREMENT,
                ("Small", "Increment"): SCROLL_AMOUNT_SMALL_INCREMENT, ("Large", "Increment"): SCROLL_AMOUNT_LARGE_INCREMENT,
            }
            amt = getattr(mod, f"ScrollAmount_{scale}{direction}", fallback_map[(scale, direction)])
            no_amt = getattr(mod, "ScrollAmount_NoAmount", SCROLL_AMOUNT_NO_AMOUNT)
            if not _begin():
                return _cancel_resp(op, f"Cancelled before {op}.")
            pat.Scroll(amt if horizontal else no_amt, amt if vertical else no_amt)
            return _ok_resp("ScrollPattern", op, amount="small" if use_small else "large")

        # op == "focus": re-read live IsEnabled AND IsKeyboardFocusable immediately before SetFocus
        enabled_now = _read_live_bool_prop(el, UIA_IS_ENABLED_PROPERTY_ID, "CurrentIsEnabled")
        focusable_now = _read_live_bool_prop(el, UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID, "CurrentIsKeyboardFocusable")
        if enabled_now is not True or focusable_now is not True:
            return {
                "ok": False, "code": "UIA_NOT_FOCUSABLE", "operation": op,
                "enabled": enabled_now, "keyboard_focusable": focusable_now,
                "error": "Element is not currently enabled and keyboard-focusable.",
            }
        if not _begin():
            return _cancel_resp(op, "Cancelled before SetFocus.")
        el.SetFocus()
        return _ok_resp("SetFocus", op, enabled=True, keyboard_focusable=True)
    except Exception as exc:
        _rollback()
        return {"ok": False, "code": "UIA_ERROR", "operation": op, "error": str(exc)}
