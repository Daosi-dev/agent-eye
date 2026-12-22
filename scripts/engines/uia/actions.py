"""UIA actions: #32770 file dialog fast-path, search, click/type/extract/pattern ops, and cached BFS snapshot."""

from __future__ import annotations

from collections import deque
import ctypes
import threading
import time
from typing import Any, Callable

try:
    from scripts import display_mapper
except ImportError:
    display_mapper = None  # type: ignore[assignment]

from scripts import win32_core
from scripts.win32_core import (
    BM_CLICK, POINT, WNDENUMPROC, WM_SETTEXT, _hash_process_generation,
    check_uipi_access, find_windows, get_foreground_window, get_process_creation_time, get_window_info,
)
from scripts.engines.uia.cache import (
    UIA_REF_CACHE, _InvokeGuard, _ensure_uia_client, _facade, _run_with_deadline,
)
from scripts.engines.uia.constants import (
    CONTROL_TYPE_NAMES, DEFAULT_UIA_TRANSACTION_TIMEOUT_MS, INTERACTIVE_CONTROL_TYPES,
    PROPERTY_CONDITION_FLAGS_IGNORE_CASE, PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING,
    UIA_AUTOMATION_ID_PROPERTY_ID, UIA_NAME_PROPERTY_ID, UIA_VALUE_PATTERN_ID,
    _CACHE_PROPERTY_IDS, _LEAF_NON_CONTAINER_TYPES, _REF_TOKEN_RE, _SUPPORTED_PATTERN_OPS,
    _TRANSPARENT_CONTAINER_TYPES, _runtime_id_digest,
)
from scripts.engines.uia.patterns import (
    _execute_pattern_on_element, _get_element_bounds, _read_cached_bool_prop,
    _read_cached_bounds, _read_cached_patterns, _read_cached_runtime_id,
    _read_cached_str_prop, _read_cached_value, _try_invoke_semantic_patterns,
    _verify_ref_identity,
)


def _hook(name: str, default: Any) -> Any:
    f = _facade()
    return getattr(f, name, default) if f is not None else default


def _timeout_err(msg: str, ref: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia", "invoke_in_flight": False, "error": msg}
    if ref is not None:
        out["ref"] = ref
    return out


def _uipi_err(hwnd: int) -> dict[str, Any] | None:
    if not hwnd:
        return None
    uipi = _hook("check_uipi_access", check_uipi_access)(hwnd)
    return None if uipi["allowed"] else {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Target window is elevated.", "uipi": uipi}


def _get_hwnd_class(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    win32_core.user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _find_descendant_hwnd_by_class(parent_hwnd: int, class_name: str) -> int:
    """Recursively locate first child window matching class_name (thread-safe WNDENUMPROC)."""
    target_l, found = class_name.lower(), 0
    get_cls = _hook("_get_hwnd_class", _get_hwnd_class)

    def _cb(child_hwnd: int, _lp: int) -> bool:
        nonlocal found
        if get_cls(int(child_hwnd)).lower() == target_l:
            found = int(child_hwnd)
            return False
        return True

    win32_core.user32.EnumChildWindows(parent_hwnd, WNDENUMPROC(_cb), 0)
    return found


def _edit_from_combo(container_hwnd: int, is_ex: bool) -> int:
    u = win32_core.user32
    if is_ex and (cb := int(u.FindWindowExW(container_hwnd, None, "ComboBox", None) or 0)):
        if (ed := int(u.FindWindowExW(cb, None, "Edit", None) or 0)):
            return ed
    return int(u.FindWindowExW(container_hwnd, None, "Edit", None) or 0)


def _find_file_dialog_edit_hwnd(dialog_hwnd: int) -> int:
    """Locate the File Name Edit HWND in a #32770 dialog via ComboBoxEx32 -> ComboBox -> Edit chain."""
    get_cls = _hook("_get_hwnd_class", _get_hwnd_class)
    for ctrl_id in (1148, 1152):  # cmb13 / ComboBoxEx32 and edt1 / Edit
        item = int(win32_core.user32.GetDlgItem(dialog_hwnd, ctrl_id) or 0)
        if not item:
            continue
        cls = get_cls(item).lower()
        if cls == "edit":
            return item
        if cls in ("comboboxex32", "combobox") and (ed := _edit_from_combo(item, cls == "comboboxex32")):
            return ed
    if (cbex := _find_descendant_hwnd_by_class(dialog_hwnd, "ComboBoxEx32")) and (ed := _edit_from_combo(cbex, True)):
        return ed
    return _find_descendant_hwnd_by_class(dialog_hwnd, "Edit")


def handle_file_dialog_fastpath(hwnd: int, text: str | None = None, submit: bool = True) -> dict[str, Any]:
    """Fill and submit Windows #32770 Open/Save As dialog silently via Win32 messages."""
    t0 = time.perf_counter()
    uipi = _hook("check_uipi_access", check_uipi_access)(hwnd)
    if not uipi["allowed"]:
        return {"ok": False, "code": "ELEVATION_REQUIRED", "error": "Elevated file dialog.", "uipi": uipi}
    edit_hwnd = 0
    if text is not None:
        if not (edit_hwnd := _find_file_dialog_edit_hwnd(hwnd)):
            return {"ok": False, "code": "DIALOG_EDIT_NOT_FOUND", "error": "Could not locate Edit field in #32770 dialog."}
        buf = ctypes.create_unicode_buffer(text)
        win32_core.user32.SendMessageW(edit_hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))
    if submit:
        btn = int(win32_core.user32.GetDlgItem(hwnd, 1) or 0) or int(win32_core.user32.FindWindowExW(hwnd, None, "Button", None) or 0)
        if btn:
            win32_core.user32.PostMessageW(btn, BM_CLICK, 0, 0)
    return {
        "ok": True, "tier": "tier2_uia", "method": "win32_file_dialog_fastpath",
        "background": True, "edit_hwnd": edit_hwnd or None, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _resolve_target_hwnd(title: str | None, hwnd: int | None = None) -> int:
    if hwnd:
        return int(hwnd)
    if title and (wins := find_windows(title_query=title, visible_only=True)):
        return int(wins[0]["hwnd"])
    return get_foreground_window()


def _build_cache_request(uia: Any, mod: Any) -> Any:
    """Create an IUIAutomationCacheRequest pre-fetching all properties needed in 1 COM RPC."""
    cr = uia.CreateCacheRequest()
    for prop_id in _CACHE_PROPERTY_IDS:
        try:
            cr.AddProperty(prop_id)
        except Exception:
            pass
    try:
        cr.TreeScope = getattr(mod, "TreeScope_Element", 1)
    except Exception:
        pass
    return cr


def _element_from_handle_cached(uia: Any, hwnd: int, cache_req: Any) -> Any:
    cached_fn, plain_fn = ("ElementFromHandleBuildCache", "ElementFromHandle") if hwnd else ("GetRootElementBuildCache", "GetRootElement")
    args = (hwnd,) if hwnd else ()
    if hasattr(uia, cached_fn):
        try:
            return getattr(uia, cached_fn)(*args, cache_req)
        except Exception:
            pass
    return getattr(uia, plain_fn)(*args)


def _create_prop_cond_ignore_case(uia: Any, mod: Any, prop_id: int, value: str, match_substring: bool = False) -> Any | None:
    flags = getattr(mod, "PropertyConditionFlags_IgnoreCase", PROPERTY_CONDITION_FLAGS_IGNORE_CASE)
    if match_substring:
        flags |= getattr(mod, "PropertyConditionFlags_MatchSubstring", PROPERTY_CONDITION_FLAGS_MATCH_SUBSTRING)
    if hasattr(uia, "CreatePropertyConditionEx"):
        try:
            return uia.CreatePropertyConditionEx(prop_id, value, flags)
        except Exception:
            pass
    if not match_substring:
        try:
            return uia.CreatePropertyCondition(prop_id, value)
        except Exception:
            pass
    return None


def _walk_uia_bfs(
    root: Any, uia: Any, mod: Any, cache_req: Any, *, max_depth: int, max_nodes: int,
    visitor: Callable[[Any, int], tuple[bool, bool]],
    is_expired: Callable[[], bool], stop_check: Callable[[], bool] | None = None,
) -> tuple[int, bool, bool]:
    """Shared bounded cached BFS loop. visitor(cand, depth) -> (descend, abort)."""
    true_cond, scope_children = uia.CreateTrueCondition(), getattr(mod, "TreeScope_Children", 2)
    queue: deque[tuple[Any, int]] = deque([(root, 0)])
    visited, partial, truncated = 0, False, False
    while queue:
        if is_expired():
            return visited, True, True
        if visited >= max_nodes or (stop_check is not None and stop_check()):
            return visited, partial, True
        node, depth = queue.popleft()
        if depth >= max_depth:
            truncated = True
            continue
        try:
            children = node.FindAllBuildCache(scope_children, true_cond, cache_req)
        except Exception:
            continue
        if not children:
            continue
        for i in range(int(getattr(children, "Length", 0) or 0)):
            if is_expired():
                return visited, True, True
            if visited >= max_nodes or (stop_check is not None and stop_check()):
                return visited, partial, True
            visited += 1
            try:
                cand = children.GetElement(i)
            except Exception:
                continue
            if _read_cached_bool_prop(cand, "CachedIsOffscreen", False):
                continue
            descend, abort = visitor(cand, depth)
            if abort:
                return visited, partial, truncated
            if depth + 1 >= max_depth:
                if descend:
                    truncated = True
                continue
            if descend:
                queue.append((cand, depth + 1))
    return visited, partial, truncated


def _uia_find_by_text(
    root_el: Any, uia: Any, mod: Any, query: str,
    deadline: float | None = None, max_depth: int = 8, max_nodes: int = 320,
) -> Any | None:
    """Fast case-insensitive C++ property search (Name/AutomationId), then bounded cached BFS fallback."""
    scope_desc = getattr(mod, "TreeScope_Descendants", 4)
    expired = lambda: deadline is not None and time.perf_counter() >= deadline  # noqa: E731
    for prop_id, sub in ((UIA_NAME_PROPERTY_ID, False), (UIA_AUTOMATION_ID_PROPERTY_ID, False), (UIA_NAME_PROPERTY_ID, True)):
        if expired():
            return None
        if (cond := _create_prop_cond_ignore_case(uia, mod, prop_id, query, match_substring=sub)) is not None:
            try:
                if (el := root_el.FindFirst(scope_desc, cond)):
                    return el
            except Exception:
                pass
    if expired():
        return None
    q_low, match = query.lower(), None

    def _visit(cand: Any, _depth: int) -> tuple[bool, bool]:
        nonlocal match
        name, aid = _read_cached_str_prop(cand, "CachedName"), _read_cached_str_prop(cand, "CachedAutomationId")
        if (name and q_low in name.lower()) or (aid and q_low in aid.lower()):
            match = cand
            return False, True
        try:
            ctype = int(cand.CachedControlType)
        except Exception:
            ctype = 0
        return ctype not in _LEAF_NON_CONTAINER_TYPES, False

    _walk_uia_bfs(root_el, uia, mod, _build_cache_request(uia, mod), max_depth=max_depth, max_nodes=max_nodes, visitor=_visit, is_expired=expired)
    return match


def _click_uia_sync(hwnd: int, text: str, deadline: float | None = None, invoke_guard: _InvokeGuard | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()
    root = uia.ElementFromHandle(hwnd) if hwnd else uia.GetRootElement()
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "Could not acquire UIA root element."}
    el = _uia_find_by_text(root, uia, mod, text, deadline=deadline)
    if not el:
        return {"ok": False, "code": "UIA_NOT_FOUND", "error": f"UIA element '{text}' not found."}
    bounds = _get_element_bounds(el)
    if invoke_guard is not None and invoke_guard.cancelled:
        return _timeout_err("UIA click cancelled after timeout before invoke.")
    if (method := _try_invoke_semantic_patterns(el, mod, invoke_guard=invoke_guard)):
        return {"ok": True, "tier": "tier2_uia", "background": True, "pattern": method, "bounds": list(bounds) if bounds else None, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
    if invoke_guard is not None and invoke_guard.cancelled:
        return _timeout_err("UIA click cancelled after timeout before invoke.")
    if bounds is None:
        return {"ok": False, "code": "UIA_NO_BOUNDS", "error": "UIA element has empty or offscreen BoundingRectangle."}
    return {
        "ok": False, "code": "UIA_NO_PATTERN_HAS_BOUNDS", "bounds": list(bounds),
        "center_phys": [(bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2],
        "error": "UIA element found with bounds but no semantic Invoke pattern.",
    }


def _click_uia_ref_sync(entry: dict[str, Any], live_el: Any | None, invoke_guard: _InvokeGuard | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    ref, hwnd = str(entry.get("ref", "")), int(entry.get("hwnd") or 0)
    rect, center_phys = list(entry.get("rect") or []), list(entry.get("center_phys") or [])
    norm_xy, monitor = list(entry.get("norm_xy") or []), int(entry.get("monitor", 0))
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()

    def _try_el(cand: Any) -> dict[str, Any] | None:
        if (method := _try_invoke_semantic_patterns(cand, mod, invoke_guard=invoke_guard)):
            fb = _get_element_bounds(cand) or (tuple(rect) if len(rect) == 4 else None)
            return {
                "ok": True, "tier": "tier2_uia", "background": True, "ref": ref, "hwnd": hwnd,
                "pattern": method, "bounds": list(fb) if fb else rect, "center_phys": center_phys,
                "norm_xy": norm_xy, "monitor": monitor, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        return _timeout_err("UIA ref click cancelled after timeout before invoke.", ref=ref) if (invoke_guard is not None and invoke_guard.cancelled) else None

    if live_el is not None and (res := _try_el(live_el)) is not None:
        return res
    if len(center_phys) == 2:
        try:
            cand = uia.ElementFromPoint(POINT(int(center_phys[0]), int(center_phys[1])))
            if cand is not None:
                expected_name = str(entry.get("name", "")).strip().lower()
                cand_name = ""
                try:
                    cand_name = (cand.CurrentName or "").strip().lower()
                except Exception:
                    pass
                if (not expected_name or not cand_name or expected_name == cand_name) and (res := _try_el(cand)) is not None:
                    return res
        except Exception:
            pass
    if len(rect) == 4 and len(center_phys) == 2:
        return {
            "ok": False, "code": "UIA_NO_PATTERN_HAS_BOUNDS", "ref": ref, "hwnd": hwnd,
            "bounds": rect, "center_phys": center_phys, "norm_xy": norm_xy, "monitor": monitor,
            "error": f"UIA ref '{ref}' has cached bounds but no semantic Invoke pattern.",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    return {"ok": False, "code": "UIA_NO_BOUNDS", "ref": ref, "error": f"UIA ref '{ref}' has no usable pattern or bounds."}


def _type_uia_sync(hwnd: int, text: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    if get_window_info(hwnd).get("class_name") == "#32770":
        return handle_file_dialog_fastpath(hwnd, text=text, submit=False)
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()
    if (focused := uia.GetFocusedElement()):
        try:
            if (unk := focused.GetCurrentPattern(UIA_VALUE_PATTERN_ID)):
                vp = unk.QueryInterface(mod.IUIAutomationValuePattern)
                if not vp.CurrentIsReadOnly:
                    vp.SetValue(text)
                    return {"ok": True, "tier": "tier2_uia", "background": True, "method": "ValuePattern", "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        except Exception:
            pass
    return {"ok": False, "code": "UIA_VALUE_UNSUPPORTED", "error": "Focused control has no writable ValuePattern."}


def _extract_uia_sync(
    hwnd: int, max_elements: int = 150, max_depth: int = 8,
    deadline: float | None = None, partial_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()
    cache_req = _build_cache_request(uia, mod)
    root = _element_from_handle_cached(uia, hwnd, cache_req)
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "No UIA root."}
    texts: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val and val not in seen and len(texts) < max_elements:
            seen.add(val)
            texts.append(val)
            if partial_state is not None:
                partial_state["texts"] = list(texts)

    def _visit(cand: Any, _depth: int) -> tuple[bool, bool]:
        name, value = _read_cached_str_prop(cand, "CachedName"), _read_cached_value(cand)
        if name:
            _add(name)
        if value and value != name:
            _add(value[:400])
        try:
            ctype = int(cand.CachedControlType)
        except Exception:
            ctype = 0
        return ctype not in _LEAF_NON_CONTAINER_TYPES, False

    visited, partial, truncated = _walk_uia_bfs(
        root, uia, mod, cache_req, max_depth=max_depth, max_nodes=max(max_elements * 5, 300),
        visitor=_visit, is_expired=lambda: deadline is not None and time.perf_counter() >= deadline,
        stop_check=lambda: len(texts) >= max_elements,
    )
    if not texts:
        return {"ok": False, "code": "UIA_EMPTY_TREE", "error": "UIA tree returned no readable names."}
    return {
        "ok": True, "tier": "tier2_uia", "text": "\n".join(texts)[:16000], "count": len(texts),
        "partial": partial, "truncated": truncated, "visited": visited, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _execute_uia_pattern_sync(
    entry: dict[str, Any] | None, live_el: Any | None, target_text: str | None, target_hwnd: int,
    operation: str, value: Any, deadline: float | None, invoke_guard: _InvokeGuard | None,
    expected_process_generation: str | None, expected_runtime_id: str | tuple[int, ...] | list[int] | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()
    el, ref_label = live_el, (str(entry.get("ref", "")) if entry is not None else "")
    if entry is not None:
        if (mismatch := _verify_ref_identity(entry, el, requested_hwnd=target_hwnd or None, expected_process_generation=expected_process_generation, expected_runtime_id=expected_runtime_id)) is not None:
            return mismatch
        if el is None:
            return {"ok": False, "code": "STALE_STATE", "ref": ref_label, "error": f"Cached live UIA element missing for ref '{ref_label}'. Re-run snapshot."}
    else:
        root = uia.ElementFromHandle(target_hwnd) if target_hwnd else uia.GetRootElement()
        if not root:
            return {"ok": False, "code": "UIA_NO_ROOT", "error": "Could not acquire UIA root element."}
        if (el := _uia_find_by_text(root, uia, mod, target_text or "", deadline=deadline)) is None:
            return {"ok": False, "code": "UIA_NOT_FOUND", "error": f"UIA element '{target_text}' not found."}
    res = _execute_pattern_on_element(el, mod, operation, value=value, invoke_guard=invoke_guard)
    if ref_label:
        res.setdefault("ref", ref_label)
    if target_hwnd:
        res.setdefault("hwnd", target_hwnd)
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return res


def _snapshot_uia_tree_sync(
    hwnd: int, max_elements: int = 80, max_depth: int = 8, interactive_only: bool = True,
    deadline: float | None = None, partial_state: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None, cache_generation: int | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    dm = _hook("display_mapper", display_mapper)
    if dm is None:
        return {"ok": False, "code": "UIA_ERROR", "error": "display_mapper unavailable (numpy missing)."}
    # Hoist monitor enumeration and process identity lookup ONCE outside the node traversal loop
    monitors = dm.list_monitors()
    win_pid = win32_core._get_window_pid(hwnd) if hwnd and win32_core.user32 is not None else 0
    win_ctime = get_process_creation_time(win_pid) if win_pid > 0 else 0
    win_gen = _hash_process_generation(hwnd, win_pid, win_ctime)
    uia, mod = _hook("_ensure_uia_client", _ensure_uia_client)()
    cache_req = _build_cache_request(uia, mod)
    root = _element_from_handle_cached(uia, hwnd, cache_req)
    if not root:
        return {"ok": False, "code": "UIA_NO_ROOT", "error": "No UIA root."}
    elements: list[dict[str, Any]] = []
    cache_records: list[tuple[dict[str, Any], Any]] = []
    visited_ref = [0]

    def _visit(cand: Any, depth: int) -> tuple[bool, bool]:
        visited_ref[0] += 1
        try:
            ctype = int(cand.CachedControlType)
        except Exception:
            return False, False
        bounds = _read_cached_bounds(cand, is_offscreen=False)
        name, automation_id = _read_cached_str_prop(cand, "CachedName"), _read_cached_str_prop(cand, "CachedAutomationId")
        is_enabled, value = _read_cached_bool_prop(cand, "CachedIsEnabled", True), _read_cached_value(cand)
        role = INTERACTIVE_CONTROL_TYPES.get(ctype) if interactive_only else CONTROL_TYPE_NAMES.get(ctype, f"Control_{ctype}")
        collect = bounds is not None and ((role is not None) if interactive_only else ((ctype in INTERACTIVE_CONTROL_TYPES) or bool(name or value or automation_id)))
        if collect and bounds is not None and len(elements) < max_elements:
            cx, cy = (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2
            nx, ny, mon_idx = dm.physical_to_norm(cx, cy, monitors=monitors)
            rid = _read_cached_runtime_id(cand)
            rid_digest = _runtime_id_digest(rid)
            item: dict[str, Any] = {
                "ref": f"e{len(elements) + 1}", "role": role or CONTROL_TYPE_NAMES.get(ctype, "Control"),
                "name": name, "norm_xy": [nx, ny], "monitor": mon_idx, "rect": list(bounds),
                "enabled": is_enabled, "patterns": _read_cached_patterns(cand, is_enabled),
            }
            if automation_id:
                item["automation_id"] = automation_id
            if value:
                item["value"] = value[:200]
            if rid_digest:
                item["runtime_id"] = rid_digest
            elements.append(item)
            cache_records.append(({
                **item, "hwnd": hwnd, "pid": win_pid, "control_type": ctype, "center_phys": [cx, cy],
                "runtime_id": rid, "runtime_id_digest": rid_digest,
                "process_generation": _hash_process_generation(hwnd, win_pid, win_ctime, rid),
            }, cand))
            if partial_state is not None:
                partial_state.update(elements=list(elements), cache_records=list(cache_records), visited=visited_ref[0], pid=win_pid, process_generation=win_gen)
        descend = ctype not in _LEAF_NON_CONTAINER_TYPES and not (bounds is None and (depth >= 1 or ctype not in _TRANSPARENT_CONTAINER_TYPES))
        return descend, False

    visited, partial, truncated = _walk_uia_bfs(
        root, uia, mod, cache_req, max_depth=max_depth, max_nodes=max(max_elements * 6, 320),
        visitor=_visit,
        is_expired=lambda: (cancel_event is not None and cancel_event.is_set()) or (deadline is not None and time.perf_counter() >= deadline),
        stop_check=lambda: len(elements) >= max_elements,
    )
    if cache_records and (cancel_event is None or not cancel_event.is_set()):
        UIA_REF_CACHE.replace_snapshot(cache_records, generation=cache_generation)
    return {
        "ok": True, "tier": "tier2_uia", "mode": "tree", "hwnd": hwnd, "pid": win_pid,
        "process_generation": win_gen, "count": len(elements), "elements": elements,
        "partial": partial, "truncated": truncated, "visited": visited,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def click_uia(text: str, title: str | None = None, timeout_ms: int = 250, hwnd: int | None = None) -> dict[str, Any]:
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if (err := _uipi_err(target_hwnd)) is not None:
        return err
    guard = _InvokeGuard()
    return _run_with_deadline(_click_uia_sync, target_hwnd, text, time.perf_counter() + max(0.02, (timeout_ms * 0.85) / 1000.0), guard, timeout_ms=timeout_ms, invoke_guard=guard)


def click_uia_ref(ref: str, timeout_ms: int = 250) -> dict[str, Any]:
    """Click a cached UIA snapshot ref (e.g. 'e1') via direct pattern or return cached bounds for Tier 3."""
    entry, live_el = UIA_REF_CACHE.get_with_element(ref)
    if entry is None:
        return {"ok": False, "code": "REF_NOT_FOUND", "ref": ref, "error": f"UIA ref '{ref}' not found or expired. Run snapshot --mode tree first."}
    if (err := _uipi_err(int(entry.get("hwnd") or 0))) is not None:
        return err
    guard = _InvokeGuard()
    res = _run_with_deadline(_click_uia_ref_sync, entry, live_el, guard, timeout_ms=timeout_ms, invoke_guard=guard)
    res.setdefault("ref", ref)
    return res


def type_uia(text: str, title: str | None = None, timeout_ms: int = 250, hwnd: int | None = None) -> dict[str, Any]:
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if (err := _uipi_err(target_hwnd)) is not None:
        return err
    return _run_with_deadline(_type_uia_sync, target_hwnd, text, timeout_ms=timeout_ms)


def execute_uia_pattern(
    ref_or_target: str, operation: str, *, value: Any = None, title: str | None = None,
    hwnd: int | None = None, timeout_ms: int = 250,
    expected_process_generation: str | None = None, expected_runtime_id: str | tuple[int, ...] | list[int] | None = None,
) -> dict[str, Any]:
    """Execute a pattern-authorized UIA mutation on a cached ref (e1, ...) or element query."""
    op = str(operation or "").strip().lower()
    if op not in _SUPPORTED_PATTERN_OPS:
        return {"ok": False, "code": "INVALID_ACTION", "operation": op, "error": f"Unsupported UIA pattern operation '{operation}'."}
    if not (target_str := str(ref_or_target or "").strip()):
        return {"ok": False, "code": "MISSING_TARGET", "error": "ref_or_target is required."}
    entry, live_el = UIA_REF_CACHE.get_with_element(target_str)
    if entry is None and _REF_TOKEN_RE.match(target_str):
        return {"ok": False, "code": "REF_NOT_FOUND", "ref": target_str, "error": f"UIA ref '{target_str}' not found or expired. Run snapshot --mode tree first."}
    if entry is not None:
        target_hwnd = int(entry.get("hwnd") or 0) or int(hwnd or 0)
        if (mismatch := _verify_ref_identity(entry, None, requested_hwnd=int(hwnd) if hwnd else None, expected_process_generation=expected_process_generation, expected_runtime_id=expected_runtime_id)) is not None:
            return mismatch
    else:
        target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if (err := _uipi_err(target_hwnd)) is not None:
        return err
    guard = _InvokeGuard()
    return _run_with_deadline(
        _execute_uia_pattern_sync, entry, live_el, None if entry is not None else target_str,
        target_hwnd, op, value, time.perf_counter() + max(0.02, (timeout_ms * 0.85) / 1000.0), guard,
        expected_process_generation, expected_runtime_id, timeout_ms=timeout_ms, invoke_guard=guard,
    )


def snapshot_uia_tree(
    title: str | None = None, max_elements: int = 80, timeout_ms: int = DEFAULT_UIA_TRANSACTION_TIMEOUT_MS,
    hwnd: int | None = None, max_depth: int = 8, interactive_only: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    if not target_hwnd:
        return {"ok": False, "code": "UIA_NO_WINDOW", "error": "No matching visible window for UIA tree snapshot."}
    partial_state: dict[str, Any] = {"elements": [], "cache_records": [], "visited": 0}
    cancel_event = threading.Event()
    cache_generation = UIA_REF_CACHE.next_generation()

    def _rescue() -> dict[str, Any] | None:
        cancel_event.set()
        if not (elems := partial_state.get("elements")):
            return None
        if (recs := partial_state.get("cache_records")):
            UIA_REF_CACHE.replace_snapshot(recs, generation=cache_generation)
        out: dict[str, Any] = {
            "ok": True, "tier": "tier2_uia", "mode": "tree", "hwnd": target_hwnd, "count": len(elems),
            "elements": list(elems), "partial": True, "truncated": True,
            "visited": int(partial_state.get("visited", len(elems))), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        out.update({k: partial_state[k] for k in ("pid", "process_generation") if k in partial_state})
        return out

    return _run_with_deadline(
        _snapshot_uia_tree_sync, target_hwnd, max_elements, max_depth, interactive_only,
        t0 + max(0.02, (timeout_ms * 0.85) / 1000.0), partial_state, cancel_event, cache_generation,
        timeout_ms=timeout_ms, partial_rescue=_rescue,
    )


def extract_uia(title: str | None = None, timeout_ms: int = 400, hwnd: int | None = None, max_elements: int = 150) -> dict[str, Any]:
    t0 = time.perf_counter()
    target_hwnd = _resolve_target_hwnd(title, hwnd=hwnd)
    partial_state: dict[str, Any] = {"texts": []}

    def _rescue() -> dict[str, Any] | None:
        if not (texts := partial_state.get("texts")):
            return None
        return {
            "ok": True, "tier": "tier2_uia", "text": "\n".join(texts)[:16000], "count": len(texts),
            "partial": True, "truncated": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return _run_with_deadline(
        _extract_uia_sync, target_hwnd, max_elements, 8,
        t0 + max(0.02, (timeout_ms * 0.85) / 1000.0), partial_state,
        timeout_ms=timeout_ms, partial_rescue=_rescue,
    )
