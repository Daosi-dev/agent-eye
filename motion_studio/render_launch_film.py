"""Zero-Neon Swiss Editorial + Nano Banana 2.5D Parallax Launch Film (1920x1080 @ 60fps, 24.0s)."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image
import skia

from motion_studio.audio_dsp import (
    BEAT,
    DURATION_SEC,
    T_ACT2_EXPLODE,
    T_ACT3_BROWSER,
    T_ACT4_FADER,
    T_ACT5_SAFETY,
    T_ACT6_SPEED,
    T_ACT7_OUTRO,
    T_FADER_DRAG_END,
    T_FADER_DRAG_START,
    T_FADER_LOCK,
    T_TITLE_HIT,
    build_audio_track,
)
from motion_studio.skia_primitives import (
    DARK_EDGE,
    GRAPHITE,
    HEIGHT,
    INK,
    MATTE_DARK,
    PAPER,
    RULE,
    SAGE,
    SLATE_BAR,
    STONE,
    VERMILION,
    WHITE,
    WIDTH,
    clamp01,
    draw_aperture_logo,
    draw_bezier_arc,
    draw_cursor,
    draw_masked_tracked_text,
    draw_paper_backdrop,
    draw_paper_card,
    draw_tag,
    draw_tracked_text,
    draw_vector_check,
    ease_in_out_cubic,
    ease_in_out_quart,
    ease_out_expo,
    ease_out_quint,
    get_font,
    lerp,
    measure_tracked_text,
    rgba,
    spring_snappy,
)

FPS = 60
TOTAL_FRAMES = int(round(DURATION_SEC * FPS))  # 1,440 frames
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

_ASSETS: dict[str, skia.Image] | None = None
_META: dict | None = None
_OUT_SURF: skia.Surface | None = None
_IN_SURF: skia.Surface | None = None
_LOUPE_SURF: skia.Surface | None = None


def _load_skia_img(path: Path) -> skia.Image:
    pil = Image.open(path).convert("RGBA")
    arr = np.array(pil, dtype=np.uint8)
    # Premultiply RGB by alpha for Skia kPremul_AlphaType so transparent cutouts never add bright halos!
    alpha_f = arr[:, :, 3:4].astype(np.float32) / 255.0
    arr[:, :, :3] = np.clip(arr[:, :, :3].astype(np.float32) * alpha_f, 0, 255).astype(np.uint8)
    return skia.Image.fromarray(arr, colorType=skia.kRGBA_8888_ColorType)


def _get_assets() -> tuple[dict[str, skia.Image], dict]:
    global _ASSETS, _META
    if _ASSETS is None or _META is None:
        _META = json.loads((ASSETS_DIR / "layers_meta.json").read_text(encoding="utf-8"))
        _ASSETS = {
            "lens_full": _load_skia_img(ASSETS_DIR / "lens_full.png"),
            "lens_top": _load_skia_img(ASSETS_DIR / "lens_ring_top.png"),
            "lens_mid": _load_skia_img(ASSETS_DIR / "lens_ring_mid.png"),
            "lens_bot": _load_skia_img(ASSETS_DIR / "lens_ring_bot.png"),
            "desk_bg": _load_skia_img(ASSETS_DIR / "desk_bg_clean.jpg"),
            "desk_laptop": _load_skia_img(ASSETS_DIR / "desk_laptop.png"),
            "desk_kb": _load_skia_img(ASSETS_DIR / "desk_keyboard.png"),
            "desk_dial": _load_skia_img(ASSETS_DIR / "desk_dial.png"),
            "fader_plate": _load_skia_img(ASSETS_DIR / "fader_plate_clean.jpg"),
            "fader_cap": _load_skia_img(ASSETS_DIR / "fader_cap.png"),
        }
    return _ASSETS, _META


def _sampling() -> skia.SamplingOptions:
    return skia.SamplingOptions(skia.CubicResampler.Mitchell())


def _get_trans_surfs() -> tuple[skia.Surface, skia.Surface]:
    global _OUT_SURF, _IN_SURF
    if _OUT_SURF is None:
        _OUT_SURF = skia.Surface(WIDTH, HEIGHT)
        _IN_SURF = skia.Surface(WIDTH, HEIGHT)
    return _OUT_SURF, _IN_SURF


def _get_loupe_surf() -> skia.Surface:
    global _LOUPE_SURF
    if _LOUPE_SURF is None:
        _LOUPE_SURF = skia.Surface(WIDTH, HEIGHT)
    return _LOUPE_SURF


def _draw_soft_shadow_ellipse(
    canvas: skia.Canvas, cx: float, cy: float, rx: float, ry: float, alpha: int = 44, blur: float = 28.0
) -> None:
    p = skia.Paint(AntiAlias=True, Color=rgba(20, 18, 16, alpha))
    p.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur))
    canvas.drawOval(skia.Rect.MakeLTRB(cx - rx, cy - ry, cx + rx, cy + ry), p)


def _draw_soft_shadow_rect(
    canvas: skia.Canvas, rect: skia.Rect, radius: float, alpha: int = 40, blur: float = 24.0
) -> None:
    p = skia.Paint(AntiAlias=True, Color=rgba(18, 16, 14, alpha))
    p.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur))
    canvas.drawRRect(skia.RRect.MakeRectXY(rect, radius, radius), p)


def _tag(canvas: skia.Canvas, x: float, y: float, text: str, bg: tuple[int, int, int], fg: tuple[int, int, int], size: float = 12.0) -> float:
    bdr = bg if bg in (MATTE_DARK, INK, VERMILION, SAGE) else RULE
    return draw_tag(canvas, x, y, text, font_size=size, bg_rgb=bg, border_rgb=bdr, text_rgb=fg, tracking_em=0.06)


def _card(canvas: skia.Canvas, rect: skia.Rect, *, radius: float = 12.0, fill=WHITE, border=RULE, elev: int = 16) -> None:
    draw_paper_card(canvas, rect.left(), rect.top(), rect.width(), rect.height(), radius=radius, fill_rgb=fill, border_rgb=border, shadow_elev=elev)


def _draw_chrome(canvas: skia.Canvas, t: float, index_label: str, dark: bool = False) -> None:
    rule_c = rgba(244, 242, 236, 36) if dark else rgba(*RULE, 220)
    txt_c = (205, 200, 192, 210) if dark else (*GRAPHITE, 220)
    acc_c = VERMILION

    # Subtle outer frame crosshairs
    lp = skia.Paint(AntiAlias=True, Color=rule_c, StrokeWidth=1.0)
    for px, py in ((44, 44), (WIDTH - 44, 44), (44, HEIGHT - 44), (WIDTH - 44, HEIGHT - 44)):
        canvas.drawLine(px - 8, py, px + 8, py, lp)
        canvas.drawLine(px, py - 8, px, py + 8, lp)

    draw_tracked_text(canvas, "mono", 13, "AGENT-EYE // V3.0", 72, 50, txt_c, tracking_em=0.14)
    w_idx = measure_tracked_text("mono", 13, index_label, 0.14)
    draw_tracked_text(canvas, "mono", 13, index_label, WIDTH - 72 - w_idx, 50, txt_c, tracking_em=0.14)

    # Bottom hairline timeline scrub progress
    prog = clamp01(t / DURATION_SEC)
    bar_x0, bar_x1, bar_y = 72, WIDTH - 72, HEIGHT - 42
    canvas.drawLine(bar_x0, bar_y, bar_x1, bar_y, skia.Paint(Color=rule_c, StrokeWidth=1.5))
    canvas.drawLine(
        bar_x0,
        bar_y,
        bar_x0 + (bar_x1 - bar_x0) * prog,
        bar_y,
        skia.Paint(Color=rgba(*acc_c, 240), StrokeWidth=2.5),
    )


def _draw_img_fit(
    canvas: skia.Canvas, img: skia.Image, dst: skia.Rect, alpha: float = 1.0
) -> None:
    p = skia.Paint(AntiAlias=True)
    if alpha < 0.999:
        p.setAlphaf(clamp01(alpha))
    canvas.drawImageRect(img, dst, _sampling(), p)


def _draw_exploded_lens(
    canvas: skia.Canvas,
    assets: dict[str, skia.Image],
    cx: float,
    cy: float,
    scale: float,
    explode: float,
    parallax_x: float = 0.0,
    parallax_y: float = 0.0,
    show_labels: bool = False,
    label_alpha: float = 0.0,
) -> None:
    """Draw the 3 Nano Banana separated machined lens rings with 2.5D parallax & contact shadow."""
    img_t, img_m, img_b = assets["lens_top"], assets["lens_mid"], assets["lens_bot"]
    w = img_t.width() * scale
    h = img_t.height() * scale

    # Contact shadow slides opposite to parallax camera shift!
    _draw_soft_shadow_ellipse(
        canvas,
        cx - parallax_x * 0.25,
        cy + h * 0.44 + explode * 18,
        w * 0.42,
        24 * scale,
        alpha=int(lerp(56, 34, explode)),
        blur=26.0,
    )

    # Layer offsets: bottom anchors, mid floats slightly, top lifts cleanly!
    layers = [
        (img_b, 1.0 * (explode * 26.0), parallax_x * 0.45, parallax_y * 0.35, "03 · APERTURE INDEX"),
        (img_m, 0.0, parallax_x * 0.80, parallax_y * 0.65, "02 · FOCUS KNURL"),
        (img_t, -1.0 * (explode * 36.0), parallax_x * 1.15, parallax_y * 1.00, "01 · OPTICAL GLASS"),
    ]
    for img, dy_exp, px, py, lbl in layers:
        x0 = cx - w * 0.5 + px
        y0 = cy - h * 0.5 + dy_exp + py
        if explode > 0.15 and img is not img_b:
            _draw_soft_shadow_ellipse(
                canvas,
                x0 + w * 0.5,
                y0 + h * 0.54,
                w * 0.32,
                10 * scale,
                alpha=int(20 * explode),
                blur=12.0,
            )
        _draw_img_fit(canvas, img, skia.Rect.MakeXYWH(x0, y0, w, h))

        if show_labels and label_alpha > 0.01:
            ly = y0 + (h * 0.22 if img is img_t else h * 0.55 if img is img_m else h * 0.82)
            lx_edge = x0 + w * 0.90
            lx_txt = cx + w * 0.62 + 28
            line_p = skia.Paint(AntiAlias=True, Color=rgba(*INK, int(175 * label_alpha)), StrokeWidth=1.3)
            canvas.drawLine(lx_edge, ly, lx_txt - 10, ly, line_p)
            canvas.drawCircle(lx_edge, ly, 3.6, skia.Paint(AntiAlias=True, Color=rgba(*VERMILION, int(255 * label_alpha))))
            draw_tracked_text(
                canvas, "mono", 13, lbl, lx_txt, ly + 5, (*INK, int(230 * label_alpha)), tracking_em=0.10
            )


# ---------------------------------------------------------------------------
# Act I (0.00s – 2.81s): Aperture Wake & Exploded Lens Parallax
# ---------------------------------------------------------------------------
def _draw_act1(canvas: skia.Canvas, t: float) -> None:
    assets, _ = _get_assets()
    draw_paper_backdrop(canvas)

    # Architectural subtle grid lines drifting with camera parallax
    cam_x = math.sin(t * 0.95) * 18.0
    cam_y = math.cos(t * 0.72) * 10.0
    gp = skia.Paint(AntiAlias=True, Color=rgba(*RULE, 115), StrokeWidth=1.0)
    for gx in range(0, WIDTH + 240, 240):
        canvas.drawLine(gx + cam_x * 0.22, 0, gx + cam_x * 0.22, HEIGHT, gp)

    # Thin vertical Swiss rule dividing type column & lens column
    canvas.drawLine(1010 + cam_x * 0.15, 160, 1010 + cam_x * 0.15, HEIGHT - 160, skia.Paint(Color=rgba(*RULE, 180), StrokeWidth=1.0))

    # Hero lens enters with shutter scale-settle, then explodes cleanly into 3 layers at 1.05s!
    p_enter = ease_out_expo(clamp01(t / 0.72))
    p_explode = ease_in_out_quart(clamp01((t - 1.05) / 0.75))
    lens_scale = lerp(1.18, 1.02, p_enter)
    _draw_exploded_lens(
        canvas,
        assets,
        cx=1340,
        cy=545 + lerp(28, 0, p_enter),
        scale=lens_scale,
        explode=p_explode,
        parallax_x=cam_x,
        parallax_y=cam_y,
        show_labels=True,
        label_alpha=ease_out_expo(clamp01((t - 1.32) / 0.42)),
    )

    # Left Editorial Wordmark
    tx = 136 - cam_x * 0.12
    draw_aperture_logo(canvas, tx + 32, 330, 28, t, alpha=ease_out_expo(clamp01(t / 0.35)))
    draw_tracked_text(
        canvas,
        "mono",
        14,
        "ZERO-NEON  ·  60FPS  ·  WINDOWS + BROWSER",
        tx + 82,
        335,
        (*GRAPHITE, int(235 * ease_out_expo(clamp01((t - 0.10) / 0.35)))),
        tracking_em=0.14,
    )

    draw_masked_tracked_text(
        canvas, "sans_bold", 118, "Agent-Eye", tx, 495, (*INK, 255), (t - 0.14) / 0.46, tracking_em=-0.042
    )
    draw_masked_tracked_text(
        canvas,
        "serif_italic",
        132,
        "v3.0  Precision",
        tx,
        626,
        (*VERMILION, 255),
        (t - T_TITLE_HIT + 0.10) / 0.46,
        tracking_em=-0.022,
    )

    # Bottom hairline specs strip
    p_meta = ease_out_expo(clamp01((t - 1.45) / 0.45))
    if p_meta > 0.01:
        y_m = 720 + (1.0 - p_meta) * 14
        canvas.drawLine(tx, y_m - 26, tx + 740, y_m - 26, skia.Paint(Color=rgba(*RULE, int(220 * p_meta)), StrokeWidth=1.0))
        specs = [("CDP", "10–38 ms"), ("UIA", "507 ms"), ("OCR", "~50 ms"), ("IPC", "<7 ms")]
        for i, (k, v) in enumerate(specs):
            sx = tx + i * 190
            draw_tracked_text(canvas, "mono", 12, k, sx, y_m, (*GRAPHITE, int(210 * p_meta)), tracking_em=0.14)
            draw_tracked_text(canvas, "sans_semi", 24, v, sx, y_m + 30, (*INK, int(255 * p_meta)), tracking_em=-0.02)

    # Shutter blade flash settle on frame 0..0.18s
    if t < 0.22:
        sh = 1.0 - ease_out_expo(t / 0.22)
        canvas.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), skia.Paint(Color=rgba(*INK, int(210 * sh))))

    _draw_chrome(canvas, t, "01 / APERTURE WAKE", dark=False)


# ---------------------------------------------------------------------------
# Act II (2.81s – 6.56s): Exploded 2.5D Workstation Layer Separation
# ---------------------------------------------------------------------------
def _draw_act2(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT2_EXPLODE
    assets, meta = _get_assets()

    # Dynamic parallax camera pan (smooth figure-8 drift!)
    pan_x = math.sin(lt * 0.95) * 42.0
    pan_y = math.cos(lt * 0.65) * 18.0
    zoom = 1.0 + 0.045 * ease_in_out_cubic(clamp01(lt / 3.75))

    # Layer 0: Clean warm bone linen desk backplate (slowest parallax!)
    bg = assets["desk_bg"]
    pad_w, pad_h = WIDTH * 1.12 * zoom, HEIGHT * 1.12 * zoom
    _draw_img_fit(
        canvas,
        bg,
        skia.Rect.MakeXYWH((WIDTH - pad_w) * 0.5 - pan_x * 0.22, (HEIGHT - pad_h) * 0.5 - pan_y * 0.22, pad_w, pad_h),
    )

    # Subtle matte cream vignette for editorial readability
    vig = skia.Paint()
    vig.setShader(
        skia.GradientShader.MakeRadial(
            (WIDTH * 0.5, HEIGHT * 0.48),
            WIDTH * 0.68,
            [rgba(242, 239, 233, 25), rgba(226, 221, 210, 110)],
        )
    )
    canvas.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), vig)

    # Map original desk photo coords (1344x756) to 1920x1080 studio stage
    dw, dh = meta["desk"]["desk_size"]
    sx, sy = (WIDTH * 1.04) / dw, (HEIGHT * 1.04) / dh
    ox, oy = -WIDTH * 0.02, -HEIGHT * 0.02

    p_exp = ease_out_expo(clamp01(lt / 0.80))

    # Layer 1A: Matte Aluminum Laptop Corner (0.55x parallax)
    lx0, ly0, lx1, ly1 = meta["desk"]["laptop_bbox"]
    ldx = ox + lx0 * sx - lerp(90, 26, p_exp) - pan_x * 0.55
    ldy = oy + ly0 * sy - pan_y * 0.42
    lw, lh = (lx1 - lx0) * sx, (ly1 - ly0) * sy
    lap_rect = skia.Rect.MakeXYWH(ldx, ldy, lw, lh)
    _draw_soft_shadow_rect(canvas, lap_rect.makeOffset(18, 22), 18, alpha=42, blur=24)
    _draw_img_fit(canvas, assets["desk_laptop"], lap_rect)

    # Layer 1B: Brushed Aluminum Rotary Dial (1.20x parallax + live rotation!)
    rx0, ry0, rx1, ry1 = meta["desk"]["dial_bbox"]
    rcx = ox + (rx0 + rx1) * 0.5 * sx + lerp(80, 18, p_exp) - pan_x * 1.10
    rcy = oy + (ry0 + ry1) * 0.5 * sy - pan_y * 0.85
    rw, rh = (rx1 - rx0) * sx * 1.06, (ry1 - ry0) * sy * 1.06
    _draw_soft_shadow_ellipse(canvas, rcx + 12, rcy + 16, rw * 0.48, rh * 0.48, alpha=48, blur=20)
    canvas.save()
    canvas.translate(rcx, rcy)
    canvas.rotate(lt * 22.0)  # Tactile smooth rotary spin!
    _draw_img_fit(canvas, assets["desk_dial"], skia.Rect.MakeXYWH(-rw * 0.5, -rh * 0.5, rw, rh))
    # Subtle vermilion index tick etched on the rotating dial
    canvas.drawLine(0, -rh * 0.42, 0, -rh * 0.25, skia.Paint(AntiAlias=True, Color=rgba(*VERMILION, 235), StrokeWidth=3.0))
    canvas.restore()

    # Layer 1C: Mechanical Keyboard Cutout (0.95x parallax, sinks slightly to make room for floating UI stack!)
    kx0, ky0, kx1, ky1 = meta["desk"]["kb_bbox"]
    kw, kh = (kx1 - kx0) * sx * 0.90, (ky1 - ky0) * sy * 0.90
    kcx = WIDTH * 0.50 - pan_x * 0.82
    kcy = 768 - pan_y * 0.65 + p_exp * 16
    kb_rect = skia.Rect.MakeXYWH(kcx - kw * 0.5, kcy - kh * 0.5, kw, kh)
    _draw_soft_shadow_rect(canvas, kb_rect.makeOffset(0, 26), 24, alpha=68, blur=30)
    _draw_img_fit(canvas, assets["desk_kb"], kb_rect)

    # Top title stamp
    draw_masked_tracked_text(
        canvas, "sans_bold", 48, "5-Layer Parallax Control Stack", 96, 128, (*INK, 255), lt / 0.42, tracking_em=-0.03
    )
    draw_tracked_text(
        canvas,
        "mono",
        13,
        "PIXEL  →  RULER  →  OCR  →  UIA  →  RAW CDP",
        98,
        160,
        (*GRAPHITE, int(230 * ease_out_expo(clamp01(lt / 0.5)))),
        tracking_em=0.14,
    )

    # 5 Floating Translucent Architectural Parallax Planes fanning upward in Z-depth!
    tiers = [
        ("T3", "Vision Outer-Ruler", "68 ms", PAPER, INK),
        ("T2.5", "WinRT OCR Text", "~50 ms", (249, 247, 242), INK),
        ("T2", "CUIAutomation8 Refs", "<0.03 ms", WHITE, INK),
        ("T1", "Raw CDP DOM Pool", "10–38 ms", MATTE_DARK, WHITE),
        ("T5", "Terminal & Safe Files", "Tree-Kill", (226, 222, 214), INK),
    ]
    for i, (code, name, stat, bg_c, fg_c) in enumerate(tiers):
        t_in = 0.36 + i * (BEAT * 0.72)
        p = spring_snappy(lt - t_in, 0.46)
        if p <= 0.01:
            continue
        depth = 1.0 + i * 0.22
        pw, ph = 900, 74
        px = WIDTH * 0.5 - pw * 0.5 + (i - 2) * 32 * p - pan_x * (0.65 + i * 0.16)
        base_y = 515 - i * 68
        py = base_y + (1.0 - p) * 140 - pan_y * (0.55 + i * 0.18)
        rect = skia.Rect.MakeXYWH(px, py, pw, ph)
        _draw_soft_shadow_rect(canvas, rect.makeOffset(0, 14), 12, alpha=int(36 * clamp01(p)), blur=18)

        card_p = skia.Paint(AntiAlias=True, Color=rgba(*bg_c, int(242 * clamp01(p))))
        canvas.drawRRect(skia.RRect.MakeRectXY(rect, 12, 12), card_p)
        b_col = rgba(*DARK_EDGE, 220) if bg_c == MATTE_DARK else rgba(*RULE, 235)
        if code == "T1":
            b_col = rgba(*VERMILION, 230)
        canvas.drawRRect(
            skia.RRect.MakeRectXY(rect, 12, 12),
            skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.5 if code == "T1" else 1.0, Color=b_col),
        )
        # Left tier stamp
        badge_bg = VERMILION if code == "T1" else (SAGE if code == "T2" else INK)
        _tag(canvas, px + 22, py + 21, code, badge_bg, WHITE, size=13)
        draw_tracked_text(canvas, "sans_semi", 26, name, px + 114, py + 46, (*fg_c, 255), tracking_em=-0.02)
        ws = measure_tracked_text("mono_semi", 18, stat, 0.04)
        st_col = (242, 165, 138, 255) if code == "T1" else (*VERMILION, 255) if i in (0, 2) else (*GRAPHITE, 235)
        draw_tracked_text(canvas, "mono_semi", 18, stat, px + pw - 28 - ws, py + 44, st_col, tracking_em=0.04)

    _draw_chrome(canvas, t, "02 / PARALLAX LAYER STACK", dark=False)


# ---------------------------------------------------------------------------
# Act III (6.56s – 10.31s): Background Tier 1 CDP Browser + Rapid Clicks
# ---------------------------------------------------------------------------
def _draw_act3(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT3_BROWSER
    draw_paper_backdrop(canvas)

    # Subtle parallax architectural dots background
    px_bg = math.sin(lt * 0.8) * 16.0
    dp = skia.Paint(AntiAlias=True, Color=rgba(*STONE, 165))
    for gy in range(100, HEIGHT - 80, 72):
        for gx in range(100, WIDTH - 80, 72):
            canvas.drawCircle(gx + px_bg * 0.35, gy, 1.5, dp)

    # Left minimal editorial label
    draw_masked_tracked_text(canvas, "sans_bold", 54, "Background", 96, 132, (*INK, 255), lt / 0.35, tracking_em=-0.03)
    draw_masked_tracked_text(
        canvas, "serif_italic", 62, "Zero cursor hijack.", 96, 198, (*VERMILION, 255), (lt - 0.14) / 0.38, tracking_em=-0.02
    )

    # Main porcelain browser window (parallax float!)
    p_win = spring_snappy(lt, 0.44)
    bw, bh = 1360, 690
    bx = (WIDTH - bw) * 0.5 + 10 - px_bg * 0.55
    by = 258 + (1.0 - p_win) * 70
    win_r = skia.Rect.MakeXYWH(bx, by, bw, bh)
    _card(canvas, win_r, radius=16, fill=WHITE, border=RULE, elev=26)

    # Chrome header bar
    canvas.drawLine(bx, by + 58, bx + bw, by + 58, skia.Paint(Color=rgba(*RULE, 220), StrokeWidth=1.0))
    for i, c in enumerate((VERMILION, STONE, STONE)):
        canvas.drawCircle(bx + 28 + i * 20, by + 29, 5.5, skia.Paint(AntiAlias=True, Color=rgba(*c, 220)))

    # Address pill
    addr_r = skia.Rect.MakeXYWH(bx + 120, by + 13, 760, 32)
    canvas.drawRRect(skia.RRect.MakeRectXY(addr_r, 8, 8), skia.Paint(AntiAlias=True, Color=rgba(*PAPER, 255)))
    draw_tracked_text(canvas, "mono", 13, "https://app.local/workspace/exports", bx + 138, by + 34, (*GRAPHITE, 240), tracking_em=0.02)

    # state_id verified pill (locks sage at 0.25s!)
    _tag(canvas, bx + bw - 236, by + 15, "STATE_ID LOCKED", SAGE, WHITE, size=11)

    # Tabs (b1 clicked at 0.55s!)
    tab_active = 1 if lt >= 0.55 else 0
    for i, lbl in enumerate(("Overview [b1]", "Automation [b2]", "Downloads [b7]")):
        tx = bx + 54 + i * 220
        is_act = (i == 1 and lt >= 0.55 and lt < 2.35) or (i == 2 and lt >= 2.35) or (i == 0 and lt < 0.55)
        draw_tracked_text(
            canvas,
            "sans_semi" if is_act else "sans_med",
            17,
            lbl,
            tx,
            by + 114,
            (*INK, 255) if is_act else (*GRAPHITE, 195),
            tracking_em=-0.01,
        )
        if is_act:
            canvas.drawRect(skia.Rect.MakeXYWH(tx, by + 126, 148, 3), skia.Paint(Color=rgba(*VERMILION, 255)))
    canvas.drawLine(bx + 54, by + 129, bx + bw - 54, by + 129, skia.Paint(Color=rgba(*RULE, 200), StrokeWidth=1.0))

    # Form Input [b3] — Atomic Vietnamese UTF-16LE fill at 1.05s!
    draw_tracked_text(canvas, "mono", 12, "INPUT [b3] · REACT-SAFE FILL", bx + 54, by + 190, (*GRAPHITE, 210), tracking_em=0.10)
    inp_r = skia.Rect.MakeXYWH(bx + 54, by + 206, 760, 64)
    inp_focus = 1.05 <= lt < 2.35
    canvas.drawRRect(skia.RRect.MakeRectXY(inp_r, 10, 10), skia.Paint(AntiAlias=True, Color=rgba(*PAPER, 180)))
    canvas.drawRRect(
        skia.RRect.MakeRectXY(inp_r, 10, 10),
        skia.Paint(
            AntiAlias=True,
            Style=skia.Paint.kStroke_Style,
            StrokeWidth=2.2 if inp_focus else 1.0,
            Color=rgba(*VERMILION, 240) if inp_focus else rgba(*RULE, 230),
        ),
    )
    if lt >= 1.08:
        draw_tracked_text(canvas, "sans_semi", 25, "Xin chào Việt Nam — Đắk Lắk!", bx + 78, by + 247, (*INK, 255), tracking_em=-0.01)
    else:
        draw_tracked_text(canvas, "sans_med", 22, "Search document...", bx + 78, by + 246, (*SLATE_BAR, 200), tracking_em=-0.01)

    # 3 Rapid Toggle Pills [b4, b5, b6] snapping at 1.55s, 1.75s, 1.95s!
    toggles = [("DOM Shadow", 1.55), ("PDF Track", 1.75), ("Zero IME Bug", 1.95)]
    for i, (lbl, t_on) in enumerate(toggles):
        tx = bx + 54 + i * 260
        ty = by + 318
        on = lt >= t_on
        tr = skia.Rect.MakeXYWH(tx, ty, 240, 68)
        canvas.drawRRect(skia.RRect.MakeRectXY(tr, 10, 10), skia.Paint(AntiAlias=True, Color=rgba(*(SAGE if on else PAPER), 240 if on else 255)))
        draw_tracked_text(canvas, "sans_semi", 18, lbl, tx + 22, ty + 41, (*(WHITE if on else INK), 255), tracking_em=-0.01)
        if on:
            draw_vector_check(canvas, tx + 196, ty + 34, 18, (lt - t_on) / 0.22, rgb=WHITE, stroke_w=2.8)
        else:
            canvas.drawCircle(tx + 196, ty + 34, 9, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.8, Color=rgba(*SLATE_BAR, 220)))

    # Right panel: Download progress card [b7]
    dl_r = skia.Rect.MakeXYWH(bx + 872, by + 190, 434, 240)
    canvas.drawRRect(skia.RRect.MakeRectXY(dl_r, 12, 12), skia.Paint(AntiAlias=True, Color=rgba(*MATTE_DARK, 255)))
    draw_tracked_text(canvas, "mono", 12, "CDP DOWNLOAD TRACKER", bx + 902, by + 228, (180, 175, 166, 220), tracking_em=0.12)
    draw_tracked_text(canvas, "sans_semi", 24, "launch-report.pdf", bx + 902, by + 276, (*WHITE, 255), tracking_em=-0.02)
    dl_p = ease_out_expo(clamp01((lt - 2.35) / 0.72)) if lt >= 2.35 else 0.0
    pb_x, pb_y, pb_w = bx + 902, by + 322, 374
    canvas.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(pb_x, pb_y, pb_w, 12), 6, 6), skia.Paint(AntiAlias=True, Color=rgba(*DARK_EDGE, 255)))
    if dl_p > 0:
        canvas.drawRRect(
            skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(pb_x, pb_y, pb_w * dl_p, 12), 6, 6),
            skia.Paint(AntiAlias=True, Color=rgba(*(SAGE if dl_p >= 0.99 else VERMILION), 255)),
        )
    pct_txt = f"{int(round(dl_p * 100))}%  {'COMPLETED' if dl_p >= 0.99 else 'READY [b7]' if dl_p == 0 else 'STREAMING'}"
    draw_tracked_text(
        canvas,
        "mono_semi",
        14,
        pct_txt,
        pb_x,
        pb_y + 48,
        (*(SAGE if dl_p >= 0.99 else (238, 168, 138)), 255),
        tracking_em=0.06,
    )

    # Bottom status line inside browser card
    canvas.drawLine(bx + 54, by + 560, bx + bw - 54, by + 560, skia.Paint(Color=rgba(*RULE, 200), StrokeWidth=1.0))
    draw_tracked_text(
        canvas,
        "mono",
        14,
        "POOLED WEBSOCKET: 16.9ms CLICK  ·  SHADOW DOM + IFRAME  ·  ZERO FOCUS STEAL",
        bx + 54,
        by + 610,
        (*GRAPHITE, 225),
        tracking_em=0.06,
    )

    # Concentric Vermilion CDP click ripples synced to exact audio click_seq!
    ripples = [
        (0.55, bx + 340, by + 108),
        (1.05, bx + 420, by + 238),
        (1.55, bx + 174, by + 352),
        (1.75, bx + 434, by + 352),
        (1.95, bx + 694, by + 352),
        (2.35, bx + 1088, by + 310),
    ]
    for rt, rx, ry in ripples:
        dt = lt - rt
        if 0.0 <= dt <= 0.48:
            u = ease_out_expo(dt / 0.48)
            rad = 10 + u * 54
            a = int((1.0 - u) * 240)
            canvas.drawCircle(
                rx,
                ry,
                rad,
                skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0 * (1.0 - u) + 1.0, Color=rgba(*VERMILION, a)),
            )
            canvas.drawCircle(rx, ry, 7, skia.Paint(AntiAlias=True, Color=rgba(*VERMILION, a)))

    # Parked physical cursor proof!
    pcx, pcy = WIDTH - 148, 170
    draw_cursor(canvas, pcx, pcy, scale=1.05, light_ring=False)
    _tag(canvas, WIDTH - 378, 108, "PHYSICAL CURSOR IDLE", MATTE_DARK, WHITE, size=11)

    _draw_chrome(canvas, t, "03 / TIER 1 RAW CDP", dark=False)


# ---------------------------------------------------------------------------
# Act IV (10.31s – 14.06s): Matte Graphite Fader Drag + 2.5x Optical Loupe
# ---------------------------------------------------------------------------
def _draw_fader_scene(canvas: skia.Canvas, lt: float, draw_hud_overlay: bool = True) -> tuple[float, float, float, bool]:
    assets, meta = _get_assets()
    canvas.clear(rgba(*MATTE_DARK, 255))

    fw, fh = meta["fader"]["fader_size"]
    tx0, tx1 = meta["fader"]["track_x0"], meta["fader"]["track_x1"]
    mid_y = meta["fader"]["mid_y"]

    # Subtle push-in zoom across the macro dark anodized aluminum deck
    zoom = 1.02 + 0.04 * ease_in_out_cubic(clamp01(lt / 3.75))
    dst_w, dst_h = WIDTH * zoom, HEIGHT * zoom
    dst_x, dst_y = (WIDTH - dst_w) * 0.5, (HEIGHT - dst_h) * 0.5
    plate_dst = skia.Rect.MakeXYWH(dst_x, dst_y, dst_w, dst_h)
    _draw_img_fit(canvas, assets["fader_plate"], plate_dst)

    # Coordinate mapping photo -> screen
    def p2s(px: float, py: float) -> tuple[float, float]:
        return dst_x + (px / fw) * dst_w, dst_y + (py / fh) * dst_h

    # Real photographic vermilion fader cap motion:
    # Starts at x=0.22 -> drags via smooth Bezier to overshoot 0.728 -> NCC micro-corrects to exact 0.714!
    t_abs = T_ACT4_FADER + lt
    start_frac = 0.22
    over_frac = 0.736
    exact_frac = 0.712
    if t_abs < T_FADER_DRAG_START:
        frac = start_frac
        locked = False
    elif t_abs < T_FADER_DRAG_END:
        u = ease_in_out_cubic((t_abs - T_FADER_DRAG_START) / (T_FADER_DRAG_END - T_FADER_DRAG_START))
        frac = lerp(start_frac, over_frac, u)
        locked = False
    elif t_abs < T_FADER_LOCK:
        u = ease_out_expo((t_abs - T_FADER_DRAG_END) / (T_FADER_LOCK - T_FADER_DRAG_END))
        frac = lerp(over_frac, exact_frac, u)
        locked = False
    else:
        frac = exact_frac
        locked = True

    cap_px_x = lerp(tx0, tx1, frac)
    cap_sx, cap_sy = p2s(cap_px_x, mid_y)
    # Draw target exact tick marker on machined deck!
    tgt_sx, tgt_sy = p2s(lerp(tx0, tx1, exact_frac), mid_y)
    tgt_col = rgba(*SAGE, 245) if locked else rgba(*VERMILION, 185)
    canvas.drawLine(tgt_sx, tgt_sy - 148, tgt_sx, tgt_sy + 148, skia.Paint(AntiAlias=True, Color=tgt_col, StrokeWidth=2.2))

    # Dynamic cast shadow beneath real photographic vermilion cap!
    cap = assets["fader_cap"]
    cw_s = (cap.width() / fw) * dst_w
    ch_s = (cap.height() / fh) * dst_h
    _draw_soft_shadow_rect(
        canvas,
        skia.Rect.MakeXYWH(cap_sx - cw_s * 0.5 + 16, cap_sy - ch_s * 0.5 + 12, cw_s, ch_s),
        10,
        alpha=135,
        blur=18,
    )
    _draw_img_fit(canvas, cap, skia.Rect.MakeXYWH(cap_sx - cw_s * 0.5, cap_sy - ch_s * 0.5, cw_s, ch_s))

    if draw_hud_overlay:
        # Outer-Ruler 1000x1000 normalized hairline coordinate ticks around dark studio frame!
        tick_p = skia.Paint(AntiAlias=True, Color=rgba(244, 242, 236, 75), StrokeWidth=1.0)
        for v in range(0, 1001, 50):
            gx = 72 + (WIDTH - 144) * (v / 1000.0)
            maj = v % 100 == 0
            canvas.drawLine(gx, 72, gx, 72 + (14 if maj else 7), tick_p)
            if maj and v in (0, 200, 400, 600, 800, 1000):
                draw_tracked_text(canvas, "mono", 10, str(v), gx - 10, 100, (220, 215, 206, 130), tracking_em=0.05)

        # Dotted cubic Bezier motion path arc!
        sx0, sy0 = p2s(lerp(tx0, tx1, start_frac), mid_y)
        p_drag_vis = clamp01((t_abs - T_FADER_DRAG_START) / (T_FADER_DRAG_END - T_FADER_DRAG_START))
        if p_drag_vis > 0.01:
            draw_bezier_arc(
                canvas,
                (sx0, sy0 - 20),
                (lerp(sx0, tgt_sx, 0.32), sy0 - 155),
                (lerp(sx0, tgt_sx, 0.68), sy0 + 48),
                (cap_sx, cap_sy - 20),
                (244, 242, 236, 95),
                progress=p_drag_vis,
                active_rgb=SAGE if locked else VERMILION,
                width=2.6,
            )

        # Vector cursor following the fader cap with gentle human arc
        cur_y = cap_sy - 18 if t_abs >= T_FADER_DRAG_START else lerp(cap_sy + 95, cap_sy - 18, ease_out_expo(clamp01(lt / 0.85)))
        draw_cursor(canvas, cap_sx + 6, cur_y + 12, scale=1.22, light_ring=True)

        # Clean editorial headline + NCC error telemetry
        draw_masked_tracked_text(canvas, "sans_bold", 48, "3-Phase Drag", 96, 152, (*WHITE, 255), lt / 0.38, tracking_em=-0.03)
        draw_masked_tracked_text(
            canvas, "serif_italic", 56, "NCC micro-correct.", 96, 214, (244, 114, 68, 255), (lt - 0.14) / 0.40, tracking_em=-0.02
        )
        err_px = (frac - exact_frac) * (tx1 - tx0)
        status_txt = "Δ 0.0 px  ·  LOCKED" if locked else f"Δ {err_px:+.1f} px  ·  TRACKING"
        _tag(canvas, WIDTH - 328, 128, status_txt, SAGE if locked else VERMILION, WHITE, size=13)

    return cap_sx, cap_sy, tgt_sx, locked


def _draw_act4(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT4_FADER
    t_abs = t
    # Render base scene to offscreen surface so the circular 2.4x Optical Loupe samples LIVE real pixels!
    lsurf = _get_loupe_surf()
    lc = lsurf.getCanvas()
    cap_sx, cap_sy, tgt_sx, locked = _draw_fader_scene(lc, lt, draw_hud_overlay=False)
    snap_img = lsurf.makeImageSnapshot()

    _draw_fader_scene(canvas, lt, draw_hud_overlay=True)

    # Live 2.4x Optical Loupe positioned cleanly clear above the vermilion fader cap!
    p_loupe = ease_out_expo(clamp01((t_abs - (T_FADER_DRAG_END - 0.55)) / 0.35))
    if p_loupe > 0.02:
        l_cx = cap_sx + 10
        l_cy = cap_sy - 270
        l_rad = 112 * p_loupe
        mag = 2.4
        src_half = (l_rad / mag)
        src_r = skia.Rect.MakeXYWH(tgt_sx - src_half, cap_sy - src_half, src_half * 2, src_half * 2)
        dst_r = skia.Rect.MakeXYWH(l_cx - l_rad, l_cy - l_rad, l_rad * 2, l_rad * 2)

        _draw_soft_shadow_ellipse(canvas, l_cx, l_cy + 14, l_rad, l_rad, alpha=145, blur=24)
        canvas.save()
        clip_p = skia.Path()
        clip_p.addCircle(l_cx, l_cy, l_rad)
        canvas.clipPath(clip_p, doAntiAlias=True)
        canvas.drawImageRect(snap_img, src_r, dst_r, _sampling())
        cr_c = rgba(*(SAGE if locked else WHITE), 205)
        canvas.drawLine(l_cx - l_rad, l_cy, l_cx + l_rad, l_cy, skia.Paint(Color=cr_c, StrokeWidth=1.0))
        canvas.drawLine(l_cx, l_cy - l_rad, l_cx, l_cy + l_rad, skia.Paint(Color=cr_c, StrokeWidth=1.0))
        canvas.restore()

        ring_c = rgba(*(SAGE if locked else WHITE), 238)
        canvas.drawCircle(l_cx, l_cy, l_rad, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0, Color=ring_c))
        _tag(canvas, l_cx + l_rad + 18, l_cy - 16, "2.4× LOUPE", SAGE if locked else MATTE_DARK, WHITE, size=12)
        if locked:
            draw_vector_check(canvas, l_cx + l_rad - 24, l_cy - l_rad + 24, 24, (t_abs - T_FADER_LOCK) / 0.25, rgb=SAGE, stroke_w=3.6)

    _draw_chrome(canvas, t, "04 / BEZIER + OPTICAL LOUPE", dark=True)


# ---------------------------------------------------------------------------
# Act V (14.06s – 17.81s): 4-Quadrant NOCA Safety Stack Montage
# ---------------------------------------------------------------------------
def _draw_act5(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT5_SAFETY
    draw_paper_backdrop(canvas)

    draw_masked_tracked_text(canvas, "sans_bold", 54, "Hardened", 96, 132, (*INK, 255), lt / 0.32, tracking_em=-0.03)
    draw_masked_tracked_text(
        canvas, "serif_italic", 62, "by design.", 355, 132, (*VERMILION, 255), (lt - 0.12) / 0.36, tracking_em=-0.02
    )

    cards = [
        ("01", "state_id", "PROCESS_GENERATION", "STALE_STATE -> exit 3", VERMILION, "Blocked stale click"),
        ("02", "--policy strict", "EXPLICIT APPROVAL", "POLICY_DENIED -> exit 2", MATTE_DARK, "Zero silent mutations"),
        ("03", "HeldInputLedger", "LIFO AUTO-RELEASE", "0 keys/buttons stuck", SAGE, "Crash & cancel safe"),
        ("04", "MCP stdio", "BM25 SEARCH_TOOLS", "24 full  /  5 lazy", INK, "Zero external SDK"),
    ]
    cw, ch, gap = 824, 305, 44
    ox = (WIDTH - (cw * 2 + gap)) * 0.5
    oy = 210
    for i, (num, title, sub, badge, badge_bg, note) in enumerate(cards):
        t_in = 0.18 + i * (BEAT * 1.45)
        p = spring_snappy(lt - t_in, 0.38)
        if p <= 0.01:
            continue
        col, row = i % 2, i // 2
        x = ox + col * (cw + gap)
        y = oy + row * (ch + gap) + (1.0 - p) * 48
        rect = skia.Rect.MakeXYWH(x, y, cw, ch)
        _card(canvas, rect, radius=14, fill=WHITE, border=RULE, elev=16)

        draw_tracked_text(canvas, "mono", 14, f"{num} // {sub}", x + 36, y + 54, (*GRAPHITE, 220), tracking_em=0.12)
        draw_tracked_text(canvas, "sans_bold", 48, title, x + 36, y + 132, (*INK, 255), tracking_em=-0.03)
        _tag(canvas, x + 36, y + 178, badge, badge_bg, WHITE, size=14)
        draw_tracked_text(canvas, "sans_med", 20, note, x + 36, y + 258, (*GRAPHITE, 235), tracking_em=-0.01)

        # Animated right-side micro geometric icon
        icx, icy = x + cw - 110, y + ch * 0.5
        canvas.drawCircle(icx, icy, 56, skia.Paint(AntiAlias=True, Color=rgba(*PAPER, 255)))
        canvas.drawCircle(icx, icy, 56, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.5, Color=rgba(*RULE, 240)))
        if i == 0:
            canvas.drawCircle(icx, icy, 24, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0, Color=rgba(*VERMILION, 240)))
            canvas.drawLine(icx - 16, icy + 16, icx + 16, icy - 16, skia.Paint(AntiAlias=True, Color=rgba(*VERMILION, 240), StrokeWidth=3.0))
        elif i == 1:
            sr = skia.Rect.MakeXYWH(icx - 18, icy - 4, 36, 26)
            canvas.drawRRect(skia.RRect.MakeRectXY(sr, 5, 5), skia.Paint(AntiAlias=True, Color=rgba(*MATTE_DARK, 255)))
            arc = skia.Path()
            arc.addArc(skia.Rect.MakeXYWH(icx - 11, icy - 20, 22, 26), 180, 180)
            canvas.drawPath(arc, skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=4.0, Color=rgba(*MATTE_DARK, 255)))
        elif i == 2:
            draw_vector_check(canvas, icx, icy, 34, (lt - t_in - 0.12) / 0.25, rgb=SAGE, stroke_w=4.2)
        else:
            for k in range(3):
                by = icy - 18 + k * 18
                bw_bar = 44 if k == 0 else (30 if k == 1 else 36)
                canvas.drawRRect(
                    skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(icx - 22, by - 4, bw_bar, 8), 4, 4),
                    skia.Paint(AntiAlias=True, Color=rgba(*(VERMILION if k == 0 else INK), 240)),
                )

    _draw_chrome(canvas, t, "05 / NOCA SAFETY STACK", dark=False)


# ---------------------------------------------------------------------------
# Act VI (17.81s – 21.09s): Swiss Speed Rhythm Proof (Honest v2.1 -> v2.2 Baseline)
# ---------------------------------------------------------------------------
def _draw_act6(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT6_SPEED
    draw_paper_backdrop(canvas)

    draw_masked_tracked_text(canvas, "sans_bold", 54, "Measured Speed.", 96, 134, (*INK, 255), lt / 0.34, tracking_em=-0.03)
    draw_tracked_text(
        canvas,
        "mono",
        13,
        "REAL WINDOWS v2.1 → v2.2 BASELINE (PYTHON 3.12 MEDIAN)",
        98,
        168,
        (*GRAPHITE, 225),
        tracking_em=0.12,
    )

    rows = [
        ("Dense UIA Tree", "15,621 ms", "507 ms", "30×", 0.96, 0.055, INK),
        ("Chrome DOM Snapshot", "529 ms", "10.5 ms", "50×", 0.84, 0.032, VERMILION),
        ("CDP Background Click", "152 ms", "16.9 ms", "9×", 0.68, 0.088, INK),
        ("Warm Daemon IPC", "<10 ms", "6.4 ms", "<7 ms", 0.36, 0.23, SAGE),
    ]
    start_y, row_h = 264, 152
    bar_x, bar_max = 510, 960
    for i, (label, old_s, new_s, mult, f_old, f_new, c_new) in enumerate(rows):
        ti = 0.24 + i * (BEAT * 1.05)
        p = ease_out_expo(clamp01((lt - ti) / 0.55))
        if p <= 0.01:
            continue
        ry = start_y + i * row_h
        canvas.drawLine(96, ry - 26, WIDTH - 96, ry - 26, skia.Paint(Color=rgba(*RULE, 200), StrokeWidth=1.0))
        draw_tracked_text(canvas, "sans_semi", 30, label, 96, ry + 34, (*INK, int(255 * p)), tracking_em=-0.02)
        draw_tracked_text(canvas, "mono", 17, f"{old_s}  →  {new_s}", 96, ry + 68, (*INK, int(215 * p)), tracking_em=0.04)

        # Baseline bar (warm stone)
        canvas.drawRRect(
            skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bar_x, ry + 8, bar_max * f_old * p, 24), 4, 4),
            skia.Paint(AntiAlias=True, Color=rgba(*STONE, 235)),
        )
        # Optimized bar (sharp charcoal / vermilion / sage)
        canvas.drawRRect(
            skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(bar_x, ry + 42, max(16.0, bar_max * f_new * p), 24), 4, 4),
            skia.Paint(AntiAlias=True, Color=rgba(*c_new, 255)),
        )

        # Big Swiss multiplier stamp right-aligned
        wm = measure_tracked_text("sans_bold", 64, mult, -0.04)
        draw_tracked_text(canvas, "sans_bold", 64, mult, WIDTH - 96 - wm, ry + 56, (*c_new, int(255 * p)), tracking_em=-0.04)

    _draw_chrome(canvas, t, "06 / SPEED BASELINE", dark=False)


# ---------------------------------------------------------------------------
# Act VII (21.09s – 24.00s): Reverse Parallax Lockup & Clean Outro
# ---------------------------------------------------------------------------
def _draw_act7(canvas: skia.Canvas, t: float) -> None:
    lt = t - T_ACT7_OUTRO
    assets, _ = _get_assets()
    draw_paper_backdrop(canvas)

    p = ease_out_expo(clamp01(lt / 0.85))
    # Lens smoothly RE-ASSEMBLES from exploded to tight precision lock!
    explode = 1.0 - ease_in_out_quart(clamp01(lt / 0.90))
    _draw_exploded_lens(
        canvas,
        assets,
        cx=1355,
        cy=540,
        scale=lerp(0.92, 0.98, p),
        explode=explode * 0.85,
        parallax_x=math.sin(lt * 1.1) * 10.0,
        parallax_y=math.cos(lt * 0.8) * 6.0,
        show_labels=False,
    )

    tx = 148
    draw_aperture_logo(canvas, tx + 36, 360, 32, t, alpha=p)
    draw_masked_tracked_text(canvas, "sans_bold", 118, "Agent-Eye", tx, 515, (*INK, 255), lt / 0.45, tracking_em=-0.042)
    draw_masked_tracked_text(
        canvas, "serif_italic", 112, "v3.0  Ready.", tx, 622, (*VERMILION, 255), (lt - 0.14) / 0.48, tracking_em=-0.025
    )

    p_cta = ease_out_expo(clamp01((lt - 0.35) / 0.45))
    pill_r = skia.Rect.MakeXYWH(tx, 682, 488, 62)
    canvas.drawRRect(skia.RRect.MakeRectXY(pill_r, 10, 10), skia.Paint(AntiAlias=True, Color=rgba(*MATTE_DARK, int(255 * p_cta))))
    draw_tracked_text(
        canvas, "mono_semi", 18, "github.com/Daosi-dev/agent-eye", tx + 32, 720, (*WHITE, int(255 * p_cta)), tracking_em=0.04
    )
    draw_tracked_text(
        canvas,
        "mono",
        12,
        "ZERO-NEON  ·  1080P  ·  60FPS  ·  48KHZ STEREO",
        tx + 4,
        782,
        (*GRAPHITE, int(225 * p_cta)),
        tracking_em=0.14,
    )

    _draw_chrome(canvas, t, "07 / OUTRO", dark=False)


# ---------------------------------------------------------------------------
# Continuous-Camera Compositor + Crisp Curtain Wipes
# ---------------------------------------------------------------------------
_SCENES = [
    (0.0, T_ACT2_EXPLODE, _draw_act1),
    (T_ACT2_EXPLODE, T_ACT3_BROWSER, _draw_act2),
    (T_ACT3_BROWSER, T_ACT4_FADER, _draw_act3),
    (T_ACT4_FADER, T_ACT5_SAFETY, _draw_act4),
    (T_ACT5_SAFETY, T_ACT6_SPEED, _draw_act5),
    (T_ACT6_SPEED, T_ACT7_OUTRO, _draw_act6),
    (T_ACT7_OUTRO, DURATION_SEC + 1.0, _draw_act7),
]
WIPE_DUR = 0.28


def render_frame(canvas: skia.Canvas, t: float) -> None:
    for idx, (s0, s1, fn) in enumerate(_SCENES):
        if s0 <= t < s1:
            if idx > 0 and (t - s0) < WIPE_DUR:
                u = ease_in_out_quart((t - s0) / WIPE_DUR)
                s_out, s_in = _get_trans_surfs()
                prev_fn = _SCENES[idx - 1][2]
                prev_fn(s_out.getCanvas(), t)
                fn(s_in.getCanvas(), t)
                out_img = s_out.makeImageSnapshot()
                in_img = s_in.makeImageSnapshot()
                split_x = WIDTH * (1.0 - u)
                # Outgoing shifts slightly left, incoming pushes crisp from right!
                canvas.save()
                canvas.clipRect(skia.Rect.MakeLTRB(0, 0, split_x, HEIGHT))
                canvas.drawImage(out_img, -WIDTH * 0.08 * u, 0)
                canvas.restore()
                canvas.save()
                canvas.clipRect(skia.Rect.MakeLTRB(split_x, 0, WIDTH, HEIGHT))
                canvas.drawImage(in_img, WIDTH * 0.08 * (1.0 - u), 0)
                canvas.restore()
                # Clean architectural vermilion/charcoal wipe hairline edge
                canvas.drawLine(split_x, 0, split_x, HEIGHT, skia.Paint(Color=rgba(*VERMILION, 235), StrokeWidth=3.0))
                return
            fn(canvas, t)
            return
    _draw_act7(canvas, DURATION_SEC)


def render_styleframes(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    times = [0.45, 1.85, 3.60, 5.40, 7.65, 9.20, 11.40, 13.55, 15.60, 17.10, 19.60, 22.80]
    surf = skia.Surface(WIDTH, HEIGHT)
    thumbs: list[Image.Image] = []
    for i, ts in enumerate(times, 1):
        render_frame(surf.getCanvas(), ts)
        img = surf.makeImageSnapshot()
        p = out_dir / f"frame_{i:02d}_{ts:.2f}s.png"
        img.save(str(p), skia.kPNG)
        pil = Image.open(p).convert("RGB").resize((640, 360), Image.Resampling.LANCZOS)
        thumbs.append(pil)

    sheet = Image.new("RGB", (640 * 3, 360 * 4), (220, 216, 208))
    for i, im in enumerate(thumbs):
        sheet.paste(im, ((i % 3) * 640, (i // 3) * 360))
    cs = out_dir / "contact_sheet.png"
    sheet.save(cs)
    print(f"Styleframes saved to {out_dir} ({cs})")
    return cs


def _render_chunk(args: tuple[int, int, str]) -> str:
    start_f, end_f, out_path = args
    surf = skia.Surface(WIDTH, HEIGHT)
    canvas = surf.getCanvas()
    pix_fmt = "bgra" if surf.makeImageSnapshot().colorType() == skia.kBGRA_8888_ColorType else "rgba"
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        pix_fmt,
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        out_path,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for f_idx in range(start_f, end_f):
            render_frame(canvas, f_idx / float(FPS))
            snap = surf.makeImageSnapshot()
            proc.stdin.write(snap.tobytes())
    finally:
        proc.stdin.close()
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg chunk failed ({rc}): {out_path}")
    return out_path


def render_film(out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="agent_eye_v4_"))
    try:
        wav_path = tmp_dir / "soundtrack.wav"
        build_audio_track(wav_path, DURATION_SEC)

        workers = max(1, min(4, os.cpu_count() or 2))
        chunk_sz = math.ceil(TOTAL_FRAMES / workers)
        tasks = [
            (i * chunk_sz, min(TOTAL_FRAMES, (i + 1) * chunk_sz), str(tmp_dir / f"chunk_{i:02d}.mp4"))
            for i in range(workers)
            if i * chunk_sz < TOTAL_FRAMES
        ]
        print(f"Rendering {TOTAL_FRAMES} frames ({DURATION_SEC}s @ {FPS}fps) across {len(tasks)} workers...")
        with ProcessPoolExecutor(max_workers=len(tasks)) as pool:
            chunk_paths = list(pool.map(_render_chunk, tasks))

        concat_txt = tmp_dir / "concat.txt"
        concat_txt.write_text("\n".join(f"file '{Path(p).as_posix()}'" for p in chunk_paths), encoding="utf-8")
        video_only = tmp_dir / "video_only.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(video_only)],
            check=True,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(video_only),
                "-i",
                str(wav_path),
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "256k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-t",
                f"{DURATION_SEC:.3f}",
                "-movflags",
                "+faststart",
                str(out_path),
            ],
            check=True,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Zero-Neon Nano Banana Parallax Launch Film (60fps)")
    parser.add_argument("--out", default="media/agent-eye-launch-v4-60fps.mp4")
    parser.add_argument("--styleframes", default="")
    args = parser.parse_args()
    if args.styleframes:
        render_styleframes(Path(args.styleframes))
    else:
        res = render_film(Path(args.out))
        print(f"Rendered: {res} ({res.stat().st_size / (1024 * 1024):.2f} MB)")


if __name__ == "__main__":
    main()
