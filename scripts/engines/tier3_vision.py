"""Tier 3: Thread-safe MSS Snapshot, Outer-Ruler Grid, Adaptive Click, and Drag-Verify."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import threading
import time
from typing import Any, Callable

try:
    import mss
    from mss.exception import ScreenShotError
except ImportError:
    mss = None  # type: ignore[assignment]
    ScreenShotError = RuntimeError  # type: ignore[misc,assignment]

try:
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
except ImportError:
    np = None  # type: ignore[assignment]
    sliding_window_view = None  # type: ignore[assignment]

from PIL import Image

try:
    from scripts.display_mapper import (
        get_monitor,
        list_monitors,
        norm_to_physical,
        physical_to_norm,
        render_outer_ruler_grid,
        render_zoom_crop,
    )
except ImportError:
    get_monitor = None  # type: ignore[assignment]
    list_monitors = None  # type: ignore[assignment]
    norm_to_physical = None  # type: ignore[assignment]
    physical_to_norm = None  # type: ignore[assignment]
    render_outer_ruler_grid = None  # type: ignore[assignment]
    render_zoom_crop = None  # type: ignore[assignment]

try:
    from scripts.engines.tier4_lowlevel import (
        ensure_window_focus,
        mouse_button_event,
        move_mouse_abs,
        send_mouse_click,
    )
except ImportError:
    ensure_window_focus = None  # type: ignore[assignment]
    mouse_button_event = None  # type: ignore[assignment]
    move_mouse_abs = None  # type: ignore[assignment]
    send_mouse_click = None  # type: ignore[assignment]

from scripts.human_kinematics import (
    HumanYieldInterrupt,
    check_user_interrupt,
    execute_path,
    generate_drag_path,
    generate_move_path,
)
from scripts import win32_core
from scripts.win32_core import (
    check_uipi_access,
    find_windows,
    get_cursor_pos,
    get_desktop_environment,
    get_foreground_window,
    get_gui_thread_info,
    get_state_dir,
    set_cursor_pos,
    window_from_point,
)

_THREAD_LOCAL = threading.local()
_SNAP_SEQ_LOCK = threading.Lock()
_SNAP_SEQ = 0
MAX_SAVED_SNAPSHOTS = 30
PNG_FAST_COMPRESS_LEVEL = 1


def _next_snap_id() -> str:
    global _SNAP_SEQ
    ts = int(time.time() * 1000)
    with _SNAP_SEQ_LOCK:
        _SNAP_SEQ = (_SNAP_SEQ + 1) % 100000
        seq = _SNAP_SEQ
    return f"{ts}_{seq:05d}"


def _prune_snapshots(snap_dir: Path, keep: int = MAX_SAVED_SNAPSHOTS) -> int:
    """Keep only the newest `keep` snapshot PNG files in snap_dir to prevent unbounded disk growth."""
    if keep <= 0:
        return 0
    try:
        entries: list[tuple[int, str, Path]] = []
        for p in snap_dir.iterdir():
            if not p.is_file() or p.suffix.lower() != ".png":
                continue
            try:
                st = p.stat()
                entries.append((st.st_mtime_ns, p.name, p))
            except OSError:
                continue
        if len(entries) <= keep:
            return 0
        entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        removed = 0
        for _, _, old_path in entries[keep:]:
            try:
                old_path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed
    except OSError:
        return 0


class DesktopCaptureUnavailableError(RuntimeError):
    """Raised when screen capture is blocked in a locked, headless, or isolated desktop."""

    def __init__(self, message: str, desktop_env: dict[str, Any] | None = None):
        super().__init__(message)
        self.desktop_env = desktop_env or get_desktop_environment()


def _desktop_capture_error_payload(exc: DesktopCaptureUnavailableError) -> dict[str, Any]:
    return {
        "ok": False,
        "code": "DESKTOP_CAPTURE_UNAVAILABLE",
        "tier": "tier3_vision",
        "desktop": exc.desktop_env,
        "error": (
            "Screen capture unavailable in non-interactive, locked, or sandboxed desktop session "
            f"({exc.desktop_env.get('thread_desktop') or 'unknown'}): {exc}"
        ),
    }


def _get_mss() -> Any:
    """Each thread owns its own MSS instance because Windows GDI DCs are thread-bound."""
    if mss is None:
        raise DesktopCaptureUnavailableError("mss package is unavailable.", get_desktop_environment())
    sct = getattr(_THREAD_LOCAL, "sct", None)
    if sct is None:
        mss_cls = getattr(mss, "MSS", mss.mss)
        sct = mss_cls()
        _THREAD_LOCAL.sct = sct
    return sct


def compute_screen_hash(pil_img: Image.Image) -> str:
    """Fast (<1ms) downsampled SHA-256 fingerprint of captured image for StateGuard staleness checks."""
    w, h = pil_img.size
    resample = getattr(getattr(Image, "Resampling", Image), "NEAREST", 0)
    thumb = pil_img.resize((32, 18), resample)
    if thumb.mode != "RGB":
        thumb = thumb.convert("RGB")
    hasher = hashlib.sha256()
    hasher.update(f"{w}x{h}|".encode("ascii"))
    hasher.update(thumb.tobytes())
    return hasher.hexdigest()[:24]


def capture_region_pil(left: int, top: int, width: int, height: int) -> Image.Image:
    sct = _get_mss()
    try:
        raw = sct.grab({"left": int(left), "top": int(top), "width": max(1, int(width)), "height": max(1, int(height))})
    except (ScreenShotError, OSError) as exc:
        raise DesktopCaptureUnavailableError(str(exc), get_desktop_environment()) from exc
    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def capture_monitor_pil(monitor_index: int = 0) -> tuple[Image.Image, dict[str, Any], list[dict[str, Any]]]:
    mons = list_monitors()
    mon = get_monitor(monitor_index, mons)
    img = capture_region_pil(mon["left"], mon["top"], mon["width"], mon["height"])
    return img, mon, mons


def snapshot(
    monitor_index: int = 0,
    window_title: str | None = None,
    grid: bool = True,
    out_path: str | None = None,
    save_raw: bool = False,
    include_cursor: bool = False,
) -> dict[str, Any]:
    """Capture screen (or matched window) and optionally render Outer-Ruler 1000x1000 frame."""
    t0 = time.perf_counter()
    mons = list_monitors()
    mon = get_monitor(monitor_index, mons)

    target_win: dict[str, Any] | None = None
    try:
        if window_title:
            matches = find_windows(title_query=window_title, visible_only=True)
            if matches:
                target_win = matches[0]
                l, t, r, b = target_win["rect"]
                w = max(1, r - l)
                h = max(1, b - t)
                pil_img = capture_region_pil(l, t, w, h)
                capture_bounds = {"left": l, "top": t, "width": w, "height": h, "scope": "window"}
            else:
                pil_img = capture_region_pil(mon["left"], mon["top"], mon["width"], mon["height"])
                capture_bounds = {
                    "left": mon["left"],
                    "top": mon["top"],
                    "width": mon["width"],
                    "height": mon["height"],
                    "scope": "monitor_fallback",
                }
        else:
            pil_img = capture_region_pil(mon["left"], mon["top"], mon["width"], mon["height"])
            capture_bounds = {
                "left": mon["left"],
                "top": mon["top"],
                "width": mon["width"],
                "height": mon["height"],
                "scope": "monitor",
            }
    except DesktopCaptureUnavailableError as exc:
        return _desktop_capture_error_payload(exc)

    # Hash raw pixels BEFORE cursor overlay so cursor movement alone doesn't trigger stale warnings.
    screen_hash = compute_screen_hash(pil_img)

    cursor_meta: dict[str, Any] | None = None
    render_img = pil_img
    if include_cursor:
        render_img, cursor_meta = win32_core.compose_cursor_on_image(
            pil_img,
            origin_x=capture_bounds["left"],
            origin_y=capture_bounds["top"],
        )

    snap_dir = get_state_dir() / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_id = _next_snap_id()

    raw_path: Path | None = None
    if save_raw:
        raw_path = snap_dir / f"snap_{snap_id}_raw.png"
        render_img.save(raw_path, format="PNG", compress_level=PNG_FAST_COMPRESS_LEVEL)

    final_img = render_outer_ruler_grid(render_img) if grid else render_img
    grid_path = Path(out_path) if out_path else (snap_dir / f"snap_{snap_id}_grid.png")
    grid_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(grid_path, format="PNG", compress_level=PNG_FAST_COMPRESS_LEVEL)

    _prune_snapshots(snap_dir, keep=MAX_SAVED_SNAPSHOTS)

    payload: dict[str, Any] = {
        "ok": True,
        "tier": "tier3_vision",
        "image_path": str(grid_path),
        "raw_image_path": str(raw_path) if raw_path is not None else None,
        "raw_size": [render_img.width, render_img.height],
        "output_size": [final_img.width, final_img.height],
        "grid_enabled": grid,
        "ruler_margin_px": 28 if grid else 0,
        "screen_hash": screen_hash,
        "capture_bounds": capture_bounds,
        "monitor": mon,
        "monitors": mons,
        "window": target_win,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
    if include_cursor and cursor_meta is not None:
        payload["cursor"] = cursor_meta
    return payload


def _grab_gray_patch(cx: int, cy: int, size: int) -> np.ndarray:
    half = size // 2
    img = capture_region_pil(cx - half, cy - half, size, size).convert("L")
    return np.asarray(img, dtype=np.float32)


def find_template_ncc(template: np.ndarray, search_img: np.ndarray) -> tuple[int, int, float]:
    """
    Fast vectorized Normalized Cross-Correlation template search.
    Returns (best_center_x, best_center_y, ncc_score) relative to search_img top-left.
    """
    th, tw = template.shape
    sh, sw = search_img.shape
    if sh < th or sw < tw:
        return sw // 2, sh // 2, 0.0

    t_mean = float(template.mean())
    t_zero = template - t_mean
    t_norm = float(np.sqrt(np.sum(t_zero * t_zero)))
    if t_norm < 1e-5:
        return sw // 2, sh // 2, 0.0

    windows = sliding_window_view(search_img, (th, tw))  # shape: (sh - th + 1, sw - tw + 1, th, tw)
    w_mean = windows.mean(axis=(2, 3), keepdims=True)
    w_zero = windows - w_mean
    numerator = np.sum(w_zero * t_zero, axis=(2, 3))
    w_norm = np.sqrt(np.sum(w_zero * w_zero, axis=(2, 3)))
    denom = w_norm * t_norm

    scores = np.where(denom > 1e-5, numerator / denom, 0.0)
    best_idx = int(np.argmax(scores))
    iy, ix = divmod(best_idx, scores.shape[1])
    best_score = float(scores[iy, ix])
    return ix + tw // 2, iy + th // 2, best_score


def compute_micro_drag_compensation(
    matched_x: int,
    matched_y: int,
    target_x: int,
    target_y: int,
    ncc_score: float,
    min_confidence: float = 0.82,
    threshold_px: float = 4.0,
    max_shift_px: float = 65.0,
) -> dict[str, Any]:
    """Determine if a drag endpoint needs micro-correction without risking wild jumps."""
    dx = int(target_x - matched_x)
    dy = int(target_y - matched_y)
    dist = math.hypot(dx, dy)
    should_correct = (ncc_score >= min_confidence) and (threshold_px < dist <= max_shift_px)
    return {
        "should_correct": should_correct,
        "delta_x": dx,
        "delta_y": dy,
        "distance_px": round(dist, 2),
        "ncc_score": round(ncc_score, 4),
    }


def click_vision_physical(
    phys_x: int,
    phys_y: int,
    button: str = "left",
    clicks: int = 1,
    mode: str = "turbo",
    restore_cursor: bool = True,
    target_hwnd: int | None = None,
    hud_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """
    Click physical pixel with:
    1) <1ms UIPI check
    2) Pre-Focus guard (avoids swallowed first click on inactive windows)
    3) Adaptive Turbo / Humanized trajectory + user-takeover yield
    4) 80x80 micro-patch & Caret verification (prevents accidental double-toggles)
    """
    t0 = time.perf_counter()
    orig_x, orig_y = get_cursor_pos()

    hwnd = target_hwnd or window_from_point(phys_x, phys_y)
    uipi = check_uipi_access(hwnd)
    if not uipi["allowed"]:
        return {
            "ok": False,
            "code": "ELEVATION_REQUIRED",
            "error": (
                f"Target window at ({phys_x},{phys_y}) requires '{uipi['target_label']}' integrity, "
                f"while daemon runs at '{uipi['current_label']}'."
            ),
            "uipi": uipi,
        }

    if hwnd and get_foreground_window() != hwnd:
        ensure_window_focus(hwnd)

    try:
        pre_patch = _grab_gray_patch(phys_x, phys_y, 80)
    except DesktopCaptureUnavailableError as exc:
        return _desktop_capture_error_payload(exc)
    pre_gui = get_gui_thread_info(hwnd)

    pts = generate_move_path(orig_x, orig_y, phys_x, phys_y, mode=mode)
    if hud_cb:
        hud_cb(
            {
                "type": "trail",
                "tier": f"TIER 3: VISION ({mode.upper()})",
                "points": [[p.x, p.y] for p in pts],
                "click": [phys_x, phys_y],
            }
        )

    try:
        execute_path(pts, move_mouse_abs, yield_guard=True)
        check_user_interrupt(phys_x, phys_y)
        send_mouse_click(phys_x, phys_y, button=button, clicks=clicks)
    except HumanYieldInterrupt as exc:
        return {
            "ok": False,
            "code": "USER_INTERRUPT",
            "error": str(exc),
            "phys_xy": [phys_x, phys_y],
        }

    time.sleep(0.025)
    post_patch = _grab_gray_patch(phys_x, phys_y, 80)
    post_gui = get_gui_thread_info(hwnd)

    diff = np.abs(post_patch - pre_patch)
    max_diff = float(diff.max())
    mean_diff = float(diff.mean())
    focus_changed = pre_gui.get("hwnd_focus") != post_gui.get("hwnd_focus")
    caret_changed = pre_gui.get("caret_rect") != post_gui.get("caret_rect")
    fg_ok = (not hwnd) or (get_foreground_window() == hwnd)

    escalated_t4 = False
    # Only retry via Tier 4 if window STILL isn't active AND zero micro-visual/caret reaction occurred
    if not fg_ok and max_diff < 2.0 and not focus_changed and not caret_changed:
        foc = ensure_window_focus(hwnd)
        if foc.get("ok"):
            send_mouse_click(phys_x, phys_y, button=button, clicks=clicks)
            escalated_t4 = True

    if restore_cursor and mode == "turbo":
        set_cursor_pos(orig_x, orig_y)

    nx, ny, mon_idx = physical_to_norm(phys_x, phys_y)
    return {
        "ok": True,
        "tier": "tier4_lowlevel" if escalated_t4 else "tier3_vision",
        "mode": mode,
        "phys_xy": [phys_x, phys_y],
        "norm_xy": [nx, ny],
        "monitor": mon_idx,
        "button": button,
        "clicks": clicks,
        "cursor_restored": bool(restore_cursor and mode == "turbo"),
        "verify": {
            "patch_max_diff": round(max_diff, 2),
            "patch_mean_diff": round(mean_diff, 2),
            "focus_changed": focus_changed,
            "caret_changed": caret_changed,
            "foreground_confirmed": (not hwnd) or (get_foreground_window() == hwnd),
        },
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def click_vision(
    norm_x: float,
    norm_y: float,
    monitor_index: int = 0,
    button: str = "left",
    clicks: int = 1,
    mode: str = "turbo",
    restore_cursor: bool = True,
    target_hwnd: int | None = None,
    hud_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    phys_x, phys_y = norm_to_physical(norm_x, norm_y, monitor_index)
    return click_vision_physical(
        phys_x,
        phys_y,
        button=button,
        clicks=clicks,
        mode=mode,
        restore_cursor=restore_cursor,
        target_hwnd=target_hwnd,
        hud_cb=hud_cb,
    )


def drag_vision(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    monitor_index: int = 0,
    mode: str = "human",
    verify: bool = True,
    hud_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """3-Phase Single-Stroke Drag: Estimate -> Bezier/Fitts Drag -> Verify & Micro-Correct."""
    t0 = time.perf_counter()
    mons = list_monitors()
    px1, py1 = norm_to_physical(x1, y1, monitor_index, mons)
    px2, py2 = norm_to_physical(x2, y2, monitor_index, mons)

    hwnd = window_from_point(px1, py1)
    uipi = check_uipi_access(hwnd)
    if not uipi["allowed"]:
        return {
            "ok": False,
            "code": "ELEVATION_REQUIRED",
            "error": (
                f"Drag target requires '{uipi['target_label']}' integrity, "
                f"while daemon runs at '{uipi['current_label']}'."
            ),
            "uipi": uipi,
        }
    if hwnd and get_foreground_window() != hwnd:
        ensure_window_focus(hwnd)

    # Capture 28x28 handle template before grabbing
    try:
        anchor_tpl = _grab_gray_patch(px1, py1, 28) if verify else None
    except DesktopCaptureUnavailableError as exc:
        return _desktop_capture_error_payload(exc)

    cur_x, cur_y = get_cursor_pos()
    approach_pts = generate_move_path(cur_x, cur_y, px1, py1, mode=mode)
    drag_pts, press_hold_ms, release_hold_ms = generate_drag_path(px1, py1, px2, py2, mode=mode)

    if hud_cb:
        hud_cb(
            {
                "type": "drag",
                "tier": f"TIER 3: DRAG ({mode.upper()})",
                "points": [[px1, py1]] + [[p.x, p.y] for p in drag_pts],
                "start": [px1, py1],
                "end": [px2, py2],
            }
        )

    try:
        execute_path(approach_pts, move_mouse_abs, yield_guard=True)
        mouse_button_event(px1, py1, "left", True)
        time.sleep(press_hold_ms / 1000.0)
        execute_path(drag_pts, move_mouse_abs, yield_guard=True)
        time.sleep(release_hold_ms / 1000.0)
        mouse_button_event(px2, py2, "left", False)
    except HumanYieldInterrupt as exc:
        mouse_button_event(px2, py2, "left", False)
        return {"ok": False, "code": "USER_INTERRUPT", "error": str(exc)}

    result: dict[str, Any] = {
        "ok": True,
        "tier": "tier3_vision",
        "mode": mode,
        "start_phys": [px1, py1],
        "target_phys": [px2, py2],
        "micro_corrected": False,
        "delta_px": [0, 0],
    }

    if verify and anchor_tpl is not None:
        time.sleep(0.14)
        search_size = 180
        half = search_size // 2
        post_rgb = capture_region_pil(px2 - half, py2 - half, search_size, search_size)
        post_gray = np.asarray(post_rgb.convert("L"), dtype=np.float32)

        match_rx, match_ry, score = find_template_ncc(anchor_tpl, post_gray)
        matched_px = (px2 - half) + match_rx
        matched_py = (py2 - half) + match_ry
        comp = compute_micro_drag_compensation(matched_px, matched_py, px2, py2, score)
        result["ncc_score"] = comp["ncc_score"]
        result["detected_delta_px"] = [comp["delta_x"], comp["delta_y"]]

        if comp["should_correct"]:
            corr_pts, p_hold, r_hold = generate_drag_path(matched_px, matched_py, px2, py2, mode="turbo")
            try:
                move_mouse_abs(matched_px, matched_py)
                time.sleep(0.02)
                mouse_button_event(matched_px, matched_py, "left", True)
                time.sleep(p_hold / 1000.0)
                execute_path(corr_pts, move_mouse_abs, yield_guard=True)
                time.sleep(r_hold / 1000.0)
                mouse_button_event(px2, py2, "left", False)
                result["micro_corrected"] = True
                result["delta_px"] = [comp["delta_x"], comp["delta_y"]]
                if hud_cb:
                    hud_cb(
                        {
                            "type": "micro_correct",
                            "tier": "TIER 3: MICRO-DRAG",
                            "start": [matched_px, matched_py],
                            "end": [px2, py2],
                        }
                    )
                time.sleep(0.08)
                post_rgb = capture_region_pil(px2 - half, py2 - half, search_size, search_size)
            except HumanYieldInterrupt:
                mouse_button_event(px2, py2, "left", False)

        crop = render_zoom_crop(post_rgb, half, half, radius=85, scale=2)
        snap_dir = get_state_dir() / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        crop_path = snap_dir / f"drag_verify_{_next_snap_id()}.png"
        crop.save(crop_path, format="PNG", compress_level=PNG_FAST_COMPRESS_LEVEL)
        _prune_snapshots(snap_dir, keep=MAX_SAVED_SNAPSHOTS)
        result["verify_crop_path"] = str(crop_path)

    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return result
