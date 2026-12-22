"""128 BPM Zero-Slop Studio Sound Design Engine (48kHz Stereo NumPy + SciPy DSP).

Combines a crisp, warm minimalist electronic groove (kick, rim, brushed 16th hats,
felt-mallet Rhodes arpeggio, rounded analog bass, gentle sidechain pump) with
frame-locked industrial foley (camera shutter snick, tactile UI clicks, parallax
layer peel whooshes, metallic fader slide, mechanical detents, harmonic lock chimes).
"""

from __future__ import annotations

import math
from pathlib import Path
import wave

import numpy as np
from scipy import signal

SAMPLE_RATE = 48000
BPM = 128.0
BEAT = 60.0 / BPM          # 0.46875 s
BAR = BEAT * 4.0           # 1.875 s
DURATION_SEC = 24.0        # 12.8 bars — punchy wordless launch reel

# Key shared timeline beats (imported directly by render_launch_film.py for 1-frame sync!)
T_WAKE = 0.00
T_TITLE_HIT = BEAT * 2           # 0.9375s
T_GROOVE_IN = BAR * 1            # 1.8750s
T_ACT2_EXPLODE = BEAT * 6        # 2.8125s
T_ACT3_BROWSER = BEAT * 14       # 6.5625s
T_ACT4_FADER = BEAT * 22         # 10.3125s
T_FADER_DRAG_START = BEAT * 24   # 11.2500s
T_FADER_DRAG_END = BEAT * 27.5   # 12.8906s
T_FADER_LOCK = BEAT * 28.5       # 13.3594s
T_ACT5_SAFETY = BEAT * 30        # 14.0625s
T_ACT6_SPEED = BEAT * 38         # 17.8125s
T_ACT7_OUTRO = BEAT * 45         # 21.0938s


def _pan_stereo(mono: np.ndarray, pan: float | np.ndarray) -> np.ndarray:
    p = np.clip(pan, -1.0, 1.0)
    theta = (p + 1.0) * (math.pi / 4.0)
    return np.column_stack([mono * np.cos(theta), mono * np.sin(theta)]).astype(np.float32)


def _place(mix: np.ndarray, stereo: np.ndarray, t_sec: float, gain: float = 1.0) -> None:
    if len(stereo) == 0 or t_sec < 0:
        return
    idx = int(round(t_sec * SAMPLE_RATE))
    if idx >= len(mix):
        return
    end = min(len(mix), idx + len(stereo))
    if end > idx:
        mix[idx:end] += stereo[: end - idx] * float(gain)


# ---------------------------------------------------------------------------
# Groove / Music Instruments
# ---------------------------------------------------------------------------
def synth_kick(dur: float = 0.24) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    freq = 44.0 + 76.0 * np.exp(-26.0 * t)
    phase = 2.0 * math.pi * np.cumsum(freq) / SAMPLE_RATE
    body = np.sin(phase) * np.exp(-13.5 * t)
    click = np.sin(2.0 * math.pi * 260.0 * t) * np.exp(-120.0 * t) * 0.28
    mono = np.tanh((body + click) * 1.45) * 0.58
    return np.column_stack([mono, mono]).astype(np.float32)


def synth_rimshot(dur: float = 0.08, pan: float = 0.08) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    rng = np.random.default_rng(7)
    wood = (
        np.sin(2.0 * math.pi * 410.0 * t) * np.exp(-85.0 * t) * 0.55
        + np.sin(2.0 * math.pi * 1680.0 * t) * np.exp(-115.0 * t) * 0.35
    )
    snap = signal.sosfilt(
        signal.butter(3, [1400.0, 5200.0], btype="band", fs=SAMPLE_RATE, output="sos"),
        rng.standard_normal(n),
    ) * np.exp(-110.0 * t) * 0.45
    return _pan_stereo((wood + snap) * 0.42, pan)


def synth_hat(dur: float = 0.055, open_amt: float = 0.0, pan: float = 0.22, seed: int = 19) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(n)
    sos = signal.butter(3, [6200.0, 14500.0], btype="band", fs=SAMPLE_RATE, output="sos")
    filt = signal.sosfilt(sos, noise)
    decay = 28.0 if open_amt > 0.5 else 72.0
    mono = filt * np.exp(-decay * t) * (0.20 + 0.08 * open_amt)
    return _pan_stereo(mono, pan)


def synth_mallet_note(freq: float, dur: float = 0.42, pan: float = 0.0, bright: float = 1.0) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    atk = np.clip(t / 0.005, 0.0, 1.0)
    f1 = np.sin(2.0 * math.pi * freq * t) * np.exp(-6.2 * t)
    f2 = (0.24 * bright) * np.sin(2.0 * math.pi * freq * 2.0 * t) * np.exp(-12.5 * t)
    f3 = (0.08 * bright) * np.sin(2.0 * math.pi * freq * 3.0 * t) * np.exp(-22.0 * t)
    mono = (f1 + f2 + f3) * atk * 0.26
    return _pan_stereo(mono, pan)


def synth_bass_note(freq: float, dur: float = 0.40) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    atk = np.clip(t / 0.008, 0.0, 1.0)
    rel = np.clip((dur - t) / 0.035, 0.0, 1.0)
    raw = 0.78 * np.sin(2.0 * math.pi * freq * t) + 0.26 * np.sin(2.0 * math.pi * freq * 2.0 * t)
    sos = signal.butter(3, 380.0, btype="low", fs=SAMPLE_RATE, output="sos")
    mono = np.tanh(signal.sosfilt(sos, raw) * 1.25) * atk * rel * np.exp(-2.8 * t) * 0.34
    return np.column_stack([mono, mono]).astype(np.float32)


def synth_warm_pad(duration_sec: float = DURATION_SEC) -> np.ndarray:
    """Warm editorial chords aligned to 2-bar musical segments (Fmaj9 -> Em7 -> Dm9 -> Cmaj9)."""
    n = int(round(duration_sec * SAMPLE_RATE))
    t = np.linspace(0.0, duration_sec, n, endpoint=False, dtype=np.float64)
    segments = [
        (0.0, 3.75, (174.61, 220.00, 261.63, 329.63, 392.00)),       # Fmaj9
        (3.75, 7.50, (164.81, 196.00, 246.94, 293.66, 392.00)),      # Em7(9)
        (7.50, 11.25, (146.83, 174.61, 220.00, 261.63, 329.63)),     # Dm9
        (11.25, 15.00, (130.81, 164.81, 196.00, 246.94, 293.66)),    # Cmaj9
        (15.00, 16.875, (174.61, 220.00, 261.63, 329.63, 392.00)),   # Fmaj9
        (16.875, 18.75, (196.00, 246.94, 261.63, 329.63, 392.00)),   # G6sus4
        (18.75, 24.00, (130.81, 164.81, 196.00, 246.94, 293.66)),    # Cmaj9 resolve
    ]
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    xfade = 0.28
    for s0, s1, freqs in segments:
        wi = np.clip((t - (s0 - xfade * 0.5)) / xfade, 0.0, 1.0) if s0 > 0 else np.ones_like(t)
        wo = np.clip(((s1 + xfade * 0.5) - t) / xfade, 0.0, 1.0) if s1 < duration_sec else np.ones_like(t)
        w = np.sin(np.minimum(wi, wo) * (math.pi * 0.5)) ** 2
        cl = np.zeros(n, dtype=np.float64)
        cr = np.zeros(n, dtype=np.float64)
        for i, f in enumerate(freqs):
            det = 1.0 + (0.0022 if i % 2 == 0 else -0.0020)
            cl += 0.18 * np.sin(2.0 * math.pi * f * t) + 0.03 * np.sin(4.0 * math.pi * f * t)
            cr += 0.18 * np.sin(2.0 * math.pi * f * det * t + 0.45) + 0.03 * np.sin(4.0 * math.pi * f * det * t)
        left += cl * w
        right += cr * w

    sos = signal.butter(4, 920.0, btype="low", fs=SAMPLE_RATE, output="sos")
    left = signal.sosfilt(sos, left)
    right = signal.sosfilt(sos, right)
    env = np.minimum(np.clip(t / 0.25, 0.0, 1.0), np.clip((duration_sec - t) / 1.45, 0.0, 1.0))
    return np.column_stack([left * env, right * env]).astype(np.float32) * 0.16


# ---------------------------------------------------------------------------
# Industrial Foley / SFX
# ---------------------------------------------------------------------------
def synth_shutter_snick(pan: float = 0.0) -> np.ndarray:
    """Two-stage mechanical Leica/iris shutter click (blade open + crisp metallic settle)."""
    dur = 0.095
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    rng = np.random.default_rng(42)
    blade1 = np.sin(2.0 * math.pi * 2400.0 * t) * np.exp(-320.0 * t) * 0.55
    blade1 += signal.sosfilt(signal.butter(3, [2200, 6800], btype="band", fs=SAMPLE_RATE, output="sos"), rng.standard_normal(n)) * np.exp(-260.0 * t) * 0.65
    delay = int(0.018 * SAMPLE_RATE)
    mono = blade1.copy()
    t2 = t[: n - delay]
    blade2 = (
        np.sin(2.0 * math.pi * 380.0 * t2) * np.exp(-190.0 * t2) * 0.62
        + np.sin(2.0 * math.pi * 3150.0 * t2) * np.exp(-280.0 * t2) * 0.42
    )
    mono[delay:] += blade2
    return _pan_stereo(mono * 0.62, pan)


def synth_tactile_click(pitch: float = 1280.0, pan: float = 0.0, weight: float = 1.0) -> np.ndarray:
    """Crisp damped mechanical key/mouse click."""
    dur = 0.026
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    body = np.sin(2.0 * math.pi * 225.0 * t) * np.exp(-210.0 * t) * 0.68
    snap = np.sin(2.0 * math.pi * pitch * t) * np.exp(-340.0 * t) * 0.48
    air = np.sin(2.0 * math.pi * (pitch * 2.15) * t) * np.exp(-520.0 * t) * 0.16
    return _pan_stereo((body + snap + air) * 0.62 * weight, pan)


def synth_detent_lock(pan: float = 0.0) -> np.ndarray:
    """Precision brass rotary/switch detent click for strict policy & state_id lock."""
    dur = 0.065
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    tick = np.sin(2.0 * math.pi * 1950.0 * t) * np.exp(-220.0 * t) * 0.55
    body = np.sin(2.0 * math.pi * 320.0 * t) * np.exp(-110.0 * t) * 0.65
    ping = np.sin(2.0 * math.pi * 1046.5 * t) * np.exp(-42.0 * t) * 0.25
    return _pan_stereo((tick + body + ping) * 0.68, pan)


def synth_whoosh(dur: float = 0.36, f_lo: float = 280.0, f_hi: float = 2400.0, p0: float = -0.7, p1: float = 0.7, seed: int = 101) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    rng = np.random.default_rng(seed)
    pink = signal.sosfilt(signal.butter(2, 3600.0, btype="low", fs=SAMPLE_RATE, output="sos"), rng.standard_normal(n))
    t = np.linspace(0.0, 1.0, n, endpoint=False)
    bell = np.sin(math.pi * t) ** 1.6
    b_lo = signal.sosfilt(signal.butter(3, [f_lo * 0.65, f_lo * 1.75], btype="band", fs=SAMPLE_RATE, output="sos"), pink) * (1.0 - t)
    b_md = signal.sosfilt(signal.butter(3, [(f_lo + f_hi) * 0.32, (f_lo + f_hi) * 0.72], btype="band", fs=SAMPLE_RATE, output="sos"), pink) * np.sin(math.pi * t)
    b_hi = signal.sosfilt(signal.butter(3, [f_hi * 0.72, f_hi * 1.35], btype="band", fs=SAMPLE_RATE, output="sos"), pink) * (np.sin(math.pi * t) ** 2)
    mono = (b_lo * 0.85 + b_md * 1.15 + b_hi * 0.90) * bell * 0.50
    return _pan_stereo(mono, np.linspace(p0, p1, n))


def synth_riser(dur: float = 0.85, seed: int = 77) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    rng = np.random.default_rng(seed)
    src = rng.standard_normal(n)
    t = np.linspace(0.0, 1.0, n, endpoint=False)
    env = (t ** 2.4) * np.clip((1.0 - t) / 0.025, 0.0, 1.0)
    b1 = signal.sosfilt(signal.butter(3, [500, 1600], btype="band", fs=SAMPLE_RATE, output="sos"), src) * (1.0 - t * 0.5)
    b2 = signal.sosfilt(signal.butter(3, [1800, 6200], btype="band", fs=SAMPLE_RATE, output="sos"), src) * (t ** 1.3)
    mono = (b1 * 0.45 + b2 * 0.85) * env * 0.38
    return _pan_stereo(mono, np.linspace(-0.25, 0.25, n))


def synth_sub_drop(dur: float = 0.48) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    freq = 38.0 + 62.0 * np.exp(-15.0 * t)
    phase = 2.0 * math.pi * np.cumsum(freq) / SAMPLE_RATE
    sub = np.sin(phase) * np.exp(-6.2 * t)
    punch = np.sin(2.0 * math.pi * 185.0 * t) * np.exp(-70.0 * t) * 0.35
    mono = np.tanh((sub + punch) * 1.45) * 0.68
    return np.column_stack([mono, mono]).astype(np.float32)


def synth_fader_glide(dur: float = 1.64) -> np.ndarray:
    """Brushed-aluminum slider friction + silky ascending harmonic sweep."""
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    norm = t / dur
    rng = np.random.default_rng(55)
    grain = signal.sosfilt(signal.butter(3, [1800, 5200], btype="band", fs=SAMPLE_RATE, output="sos"), rng.standard_normal(n))
    freq = 220.0 + 380.0 * (norm ** 1.3)
    phase = 2.0 * math.pi * np.cumsum(freq) / SAMPLE_RATE
    env = np.sin(math.pi * norm) ** 1.25
    tone = (np.sin(phase) + 0.22 * np.sin(phase * 2.0)) * env * 0.13
    brush = grain * env * 0.045
    return _pan_stereo(tone + brush, np.linspace(-0.52, 0.45, n))


def synth_glass_chime(freq: float, dur: float = 0.55, pan: float = 0.0) -> np.ndarray:
    n = int(round(dur * SAMPLE_RATE))
    t = np.linspace(0.0, dur, n, endpoint=False)
    atk = np.clip(t / 0.004, 0.0, 1.0)
    mono = (
        np.sin(2.0 * math.pi * freq * t) * np.exp(-6.8 * t)
        + 0.26 * np.sin(4.0 * math.pi * freq * t) * np.exp(-14.0 * t)
        + 0.08 * np.sin(6.0 * math.pi * freq * t) * np.exp(-24.0 * t)
    ) * atk * 0.28
    return _pan_stereo(mono, pan)


def _apply_stereo_shimmer(fx: np.ndarray) -> np.ndarray:
    out = fx.copy()
    d1 = int(0.062 * SAMPLE_RATE)
    d2 = int(0.114 * SAMPLE_RATE)
    if d1 < len(out):
        out[d1:, 0] += fx[:-d1, 1] * 0.18
        out[d1:, 1] += fx[:-d1, 0] * 0.18
    if d2 < len(out):
        out[d2:, 0] += fx[:-d2, 0] * 0.10
        out[d2:, 1] += fx[:-d2, 1] * 0.10
    return out


def _build_sidechain_env(n: int, kick_times: list[float]) -> np.ndarray:
    env = np.ones(n, dtype=np.float32)
    t_rel = np.arange(int(0.24 * SAMPLE_RATE), dtype=np.float32) / SAMPLE_RATE
    dip = 1.0 - 0.34 * np.exp(-14.0 * t_rel)
    for kt in kick_times:
        idx = int(round(kt * SAMPLE_RATE))
        end = min(n, idx + len(dip))
        if idx >= 0 and end > idx:
            env[idx:end] = np.minimum(env[idx:end], dip[: end - idx])
    return env


def build_audio_track(out_wav: Path, duration_sec: float = DURATION_SEC) -> Path:
    n = int(round(duration_sec * SAMPLE_RATE))
    music_pad = synth_warm_pad(duration_sec)
    drums = np.zeros((n, 2), dtype=np.float32)
    bass_arp = np.zeros((n, 2), dtype=np.float32)
    sfx_dry = np.zeros((n, 2), dtype=np.float32)
    sfx_wet = np.zeros((n, 2), dtype=np.float32)

    kick = synth_kick()
    rim = synth_rimshot()
    kick_times: list[float] = []

    # 128 BPM Groove Grid (enters clean at beat 4, drops at outro beat 45!)
    for beat_i in range(4, 45):
        bt = beat_i * BEAT
        # 4-on-the-floor kick with light breakdown on beat 22 (fader intro) & beat 37 (build)
        if beat_i not in (22, 37):
            _place(drums, kick, bt, gain=0.88 if beat_i >= 6 else 0.62)
            kick_times.append(bt)
        # Rimshot on beats 2 & 4 (fast momentum!)
        if beat_i >= 6 and (beat_i % 2 == 1) and beat_i < 44:
            _place(drums, rim, bt, gain=0.65)
        # Crisp Swiss-watch hats (offbeat open-ish + 16th micro ticks!)
        if beat_i >= 6 and beat_i < 44:
            _place(drums, synth_hat(0.068, open_amt=0.65, pan=-0.26, seed=beat_i + 10), bt + BEAT * 0.5, gain=0.72)
            for s16 in (0, 2, 3):
                if s16 == 0 and beat_i % 2 == 0:
                    continue
                _place(
                    drums,
                    synth_hat(0.032, open_amt=0.0, pan=0.28 if s16 == 3 else -0.18, seed=beat_i * 7 + s16),
                    bt + s16 * (BEAT * 0.25),
                    gain=0.38,
                )

    # Warm Bass + Felt-Mallet Arpeggio (chords locked to bar segments!)
    arp_defs = [
        (0, 8, 87.31, (261.63, 329.63, 392.00, 440.00)),    # Fmaj9
        (8, 16, 82.41, (293.66, 392.00, 493.88, 392.00)),   # Em7(9)
        (16, 24, 73.42, (261.63, 329.63, 440.00, 349.23)),  # Dm9
        (24, 32, 65.41, (246.94, 293.66, 392.00, 523.25)),  # Cmaj9
        (32, 36, 87.31, (329.63, 392.00, 440.00, 523.25)),  # Fmaj9
        (36, 40, 98.00, (329.63, 392.00, 493.88, 587.33)),  # G6sus4
        (40, 45, 65.41, (261.63, 329.63, 392.00, 493.88)),  # Cmaj9 resolve
    ]
    for b_start, b_end, bass_f, notes in arp_defs:
        for bi in range(b_start, b_end):
            bt = bi * BEAT
            if bi >= 4:
                _place(bass_arp, synth_bass_note(bass_f, BEAT * 0.88), bt, gain=0.72 if bi >= 6 else 0.50)
            if bi >= 6:
                for sub in range(2):
                    nf = notes[(bi * 2 + sub) % len(notes)]
                    pan = -0.35 + ((bi + sub) % 3) * 0.35
                    _place(bass_arp, synth_mallet_note(nf, 0.36, pan=pan), bt + sub * (BEAT * 0.5), gain=0.44)
            elif bi in (1, 2, 3, 4, 5):
                # Subtle opening mallet sparkles
                _place(bass_arp, synth_mallet_note(notes[bi % len(notes)], 0.55, pan=-0.2 + bi * 0.1), bt, gain=0.35)

    # Apply subtle rhythmic sidechain ducking to pad + bass/arp
    sc = _build_sidechain_env(n, kick_times)[:, None]
    music_bus = (music_pad + bass_arp) * sc + drums

    # -----------------------------------------------------------------------
    # Frame-Locked Industrial SFX
    # -----------------------------------------------------------------------
    # Act I: Aperture Wake + Lens ring click + Hero Title
    _place(sfx_dry, synth_shutter_snick(0.0), 0.04, gain=0.95)
    _place(sfx_wet, synth_whoosh(0.45, 280, 2100, -0.5, 0.5, seed=11), 0.08, gain=0.58)
    _place(sfx_dry, synth_tactile_click(1180.0, -0.18), T_TITLE_HIT, gain=0.80)
    _place(sfx_wet, synth_glass_chime(523.25, 0.55, 0.18), T_TITLE_HIT + 0.02, gain=0.55)
    # Riser into Act II explosion
    _place(sfx_wet, synth_riser(0.85, seed=22), T_ACT2_EXPLODE - 0.87, gain=0.72)

    # Act II: Exploded 2.5D Workstation Layer Separation (5 rapid layer peel clicks!)
    _place(sfx_dry, synth_sub_drop(), T_ACT2_EXPLODE, gain=0.82)
    _place(sfx_wet, synth_whoosh(0.48, 260, 2600, -0.65, 0.65, seed=23), T_ACT2_EXPLODE - 0.08, gain=0.72)
    layer_notes = (523.25, 587.33, 659.25, 783.99, 987.77)
    for idx, nf in enumerate(layer_notes):
        lt = T_ACT2_EXPLODE + 0.36 + idx * (BEAT * 0.72)
        pan = -0.58 + idx * 0.29
        _place(sfx_dry, synth_tactile_click(1120 + idx * 95, pan), lt, gain=0.78)
        _place(sfx_wet, synth_glass_chime(nf, 0.42, pan), lt + 0.015, gain=0.48)

    # Act III: Silent CDP Background Clicks + Download Complete
    _place(sfx_wet, synth_whoosh(0.32, 340, 2400, 0.65, -0.65, seed=31), T_ACT3_BROWSER - 0.12, gain=0.68)
    _place(sfx_dry, synth_shutter_snick(0.0), T_ACT3_BROWSER, gain=0.70)
    click_seq = [
        (0.55, 1280, -0.42),
        (1.05, 1380, -0.15),
        (1.55, 1460, 0.12),
        (1.75, 1520, 0.22),
        (1.95, 1600, 0.32),
        (2.35, 1420, 0.38),
    ]
    for off, p, pan in click_seq:
        _place(sfx_dry, synth_tactile_click(p, pan, weight=0.92), T_ACT3_BROWSER + off, gain=0.80)
    _place(sfx_dry, synth_detent_lock(0.35), T_ACT3_BROWSER + 3.05, gain=0.82)
    _place(sfx_wet, synth_glass_chime(783.99, 0.45, 0.35), T_ACT3_BROWSER + 3.06, gain=0.52)

    # Riser -> Act IV Dark Graphite Fader Drop
    _place(sfx_wet, synth_riser(0.60, seed=41), T_ACT4_FADER - 0.62, gain=0.65)
    _place(sfx_dry, synth_sub_drop(), T_ACT4_FADER, gain=0.88)
    _place(sfx_dry, synth_shutter_snick(0.0), T_ACT4_FADER, gain=0.78)
    _place(sfx_wet, synth_fader_glide(T_FADER_DRAG_END - T_FADER_DRAG_START), T_FADER_DRAG_START, gain=0.88)
    # Overshoot tick -> NCC micro-correction detent lock!
    _place(sfx_dry, synth_tactile_click(1520.0, 0.22), T_FADER_DRAG_END + 0.04, gain=0.75)
    _place(sfx_dry, synth_detent_lock(0.18), T_FADER_LOCK, gain=0.92)
    _place(sfx_wet, synth_glass_chime(523.25, 0.65, -0.2), T_FADER_LOCK, gain=0.50)
    _place(sfx_wet, synth_glass_chime(783.99, 0.65, 0.0), T_FADER_LOCK + 0.02, gain=0.48)
    _place(sfx_wet, synth_glass_chime(1046.50, 0.72, 0.22), T_FADER_LOCK + 0.04, gain=0.55)

    # Act V: 4-Quadrant NOCA Safety Montage (crisp rhythmic detents!)
    _place(sfx_wet, synth_whoosh(0.32, 300, 2200, -0.6, 0.6, seed=51), T_ACT5_SAFETY - 0.12, gain=0.65)
    for i in range(4):
        qt = T_ACT5_SAFETY + 0.18 + i * (BEAT * 1.45)
        pan = -0.45 + (i % 2) * 0.90
        _place(sfx_dry, synth_detent_lock(pan), qt, gain=0.78)
        _place(sfx_dry, synth_tactile_click(1260 + i * 110, pan * 0.8), qt + 0.14, gain=0.62)

    # Act VI: Speed Rhythm Proof (slams on every beat!)
    _place(sfx_wet, synth_riser(0.55, seed=61), T_ACT6_SPEED - 0.57, gain=0.62)
    _place(sfx_dry, synth_sub_drop(), T_ACT6_SPEED, gain=0.76)
    for i, freq in enumerate((523.25, 659.25, 783.99, 1046.50)):
        bt = T_ACT6_SPEED + 0.30 + i * (BEAT * 1.05)
        pan = -0.42 + i * 0.28
        _place(sfx_dry, synth_tactile_click(1320 + i * 95, pan), bt, gain=0.76)
        _place(sfx_wet, synth_glass_chime(freq, 0.44, pan), bt + 0.01, gain=0.45)

    # Act VII: Reverse Parallax Lens Lockup & Clean Outro Chord
    _place(sfx_wet, synth_whoosh(0.45, 2200, 320, 0.5, -0.5, seed=71), T_ACT7_OUTRO - 0.18, gain=0.65)
    _place(sfx_dry, synth_shutter_snick(0.0), T_ACT7_OUTRO + 0.02, gain=0.88)
    _place(sfx_dry, synth_sub_drop(), T_ACT7_OUTRO + 0.04, gain=0.78)
    for i, freq in enumerate((261.63, 392.00, 493.88, 587.33, 659.25)):
        _place(sfx_wet, synth_glass_chime(freq, 2.2, -0.35 + i * 0.175), T_ACT7_OUTRO + 0.08 + i * 0.035, gain=0.46)

    mix = music_bus + sfx_dry + _apply_stereo_shimmer(sfx_wet)

    # Clean 28Hz highpass + gentle mastering soft-clip to -1.0 dBFS (~0.89)
    hp = signal.butter(2, 28.0, btype="high", fs=SAMPLE_RATE, output="sos")
    mix[:, 0] = signal.sosfilt(hp, mix[:, 0])
    mix[:, 1] = signal.sosfilt(hp, mix[:, 1])

    # Subtle 3.6 kHz presence sheen for crisp laptop/mobile playback
    b_p, a_p = signal.iirpeak(3600.0, Q=1.4, fs=SAMPLE_RATE)
    mix[:, 0] += signal.lfilter(b_p, a_p, mix[:, 0]) * 0.10
    mix[:, 1] += signal.lfilter(b_p, a_p, mix[:, 1]) * 0.10

    peak = float(np.max(np.abs(mix)))
    if peak > 0.0:
        gain_to_loud = 1.68 / max(0.25, peak)
        mix = np.tanh(mix * gain_to_loud) * 0.89

    # Final 0.06s safety fade-out to avoid click at EOF
    fade_n = int(0.06 * SAMPLE_RATE)
    mix[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]

    pcm = np.clip(mix * 32767.0, -32767, 32767).astype("<i2")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return out_wav


if __name__ == "__main__":
    p = build_audio_track(Path("motion_studio/assets/test_soundtrack.wav"))
    print(f"Built {p} ({p.stat().st_size / 1024:.1f} KB)")
