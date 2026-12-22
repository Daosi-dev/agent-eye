"""Tier 2 UIAutomation subpackage (constants, cache/COM pool, patterns, actions)."""

from scripts.engines.uia.actions import (
    _build_cache_request, _click_uia_ref_sync, _click_uia_sync, _create_prop_cond_ignore_case,
    _element_from_handle_cached, _execute_uia_pattern_sync, _extract_uia_sync,
    _find_descendant_hwnd_by_class, _find_file_dialog_edit_hwnd, _get_hwnd_class,
    _resolve_target_hwnd, _snapshot_uia_tree_sync, _type_uia_sync, _uia_find_by_text,
    click_uia, click_uia_ref, execute_uia_pattern, extract_uia, handle_file_dialog_fastpath,
    snapshot_uia_tree, type_uia,
)
from scripts.engines.uia.cache import (
    UIA_REF_CACHE, UiaRefCache, _InvokeGuard, _THREAD_LOCAL, _UIA_EXECUTOR, _UIA_GEN_LOCK,
    _UIA_MAX_WORKERS, _UIA_MOD_CACHE, _ensure_uia_client, _get_uia_module,
    _mark_stuck_finished, _rotate_pool_if_saturated, _run_with_deadline,
    check_uia_available, resolve_uia_ref, warm_uia_client,
)
from scripts.engines.uia.constants import (
    CLSID_CUIAutomation, CLSID_CUIAutomation8, CONTROL_TYPE_NAMES,
    DEFAULT_UIA_CONNECTION_TIMEOUT_MS, DEFAULT_UIA_TRANSACTION_TIMEOUT_MS,
    EXPAND_COLLAPSE_STATE_NAMES, INTERACTIVE_CONTROL_TYPES,
    PROPERTY_CONDITION_FLAGS_IGNORE_CASE, PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING,
    PROPERTY_CONDITION_FLAGS_NONE, SCROLL_AMOUNT_LARGE_DECREMENT, SCROLL_AMOUNT_LARGE_INCREMENT,
    SCROLL_AMOUNT_NO_AMOUNT, SCROLL_AMOUNT_SMALL_DECREMENT, SCROLL_AMOUNT_SMALL_INCREMENT,
    TOGGLE_STATE_NAMES, UIA_AUTOMATION_ID_PROPERTY_ID, UIA_BOUNDING_RECTANGLE_PROPERTY_ID,
    UIA_CONTROL_TYPE_PROPERTY_ID, UIA_EXPAND_COLLAPSE_PATTERN_ID, UIA_INVOKE_PATTERN_ID,
    UIA_IS_ENABLED_PROPERTY_ID, UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_INVOKE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_KEYBOARD_FOCUSABLE_PROPERTY_ID,
    UIA_IS_OFFSCREEN_PROPERTY_ID, UIA_IS_RANGE_VALUE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_SCROLL_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY_ID, UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY_ID,
    UIA_NAME_PROPERTY_ID, UIA_RANGE_VALUE_IS_READONLY_PROPERTY_ID, UIA_RANGE_VALUE_PATTERN_ID,
    UIA_RUNTIME_ID_PROPERTY_ID, UIA_SCROLL_PATTERN_ID, UIA_SELECTION_ITEM_PATTERN_ID,
    UIA_TOGGLE_PATTERN_ID, UIA_VALUE_IS_READONLY_PROPERTY_ID, UIA_VALUE_PATTERN_ID,
    UIA_VALUE_VALUE_PROPERTY_ID, _CACHE_PROPERTY_IDS, _LEAF_NON_CONTAINER_TYPES,
    _REF_TOKEN_RE, _SUPPORTED_PATTERN_OPS, _TRANSPARENT_CONTAINER_TYPES, _runtime_id_digest,
    serialize_expand_collapse_state, serialize_toggle_state,
)
from scripts.engines.uia.patterns import (
    _execute_pattern_on_element, _get_element_bounds, _parse_finite_float, _query_pattern,
    _read_cached_bool_prop, _read_cached_bool_prop_id, _read_cached_bounds,
    _read_cached_patterns, _read_cached_runtime_id, _read_cached_str_prop, _read_cached_value,
    _read_live_bool_prop, _read_live_runtime_id, _read_rect_tuple,
    _try_invoke_semantic_patterns, _verify_ref_identity,
)

__all__ = [
    "CLSID_CUIAutomation", "CLSID_CUIAutomation8", "CONTROL_TYPE_NAMES",
    "DEFAULT_UIA_CONNECTION_TIMEOUT_MS", "DEFAULT_UIA_TRANSACTION_TIMEOUT_MS",
    "EXPAND_COLLAPSE_STATE_NAMES", "INTERACTIVE_CONTROL_TYPES",
    "PROPERTY_CONDITION_FLAGS_IGNORE_CASE", "PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING",
    "PROPERTY_CONDITION_FLAGS_NONE", "SCROLL_AMOUNT_LARGE_DECREMENT", "SCROLL_AMOUNT_LARGE_INCREMENT",
    "SCROLL_AMOUNT_NO_AMOUNT", "SCROLL_AMOUNT_SMALL_DECREMENT", "SCROLL_AMOUNT_SMALL_INCREMENT",
    "TOGGLE_STATE_NAMES", "UIA_REF_CACHE", "UiaRefCache",
    "check_uia_available", "click_uia", "click_uia_ref", "execute_uia_pattern", "extract_uia",
    "handle_file_dialog_fastpath", "resolve_uia_ref", "serialize_expand_collapse_state",
    "serialize_toggle_state", "snapshot_uia_tree", "type_uia", "warm_uia_client",
]
