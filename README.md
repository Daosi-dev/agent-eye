<div align="center">

![Agent-Eye — antigravity-human-control 5-Tier Hybrid Windows & Browser Control](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Version 2.2.0](https://img.shields.io/badge/Version-2.2.0-D4451A.svg)](pyproject.toml)
[![Platform: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

**English** · [Tiếng Việt (README.vi.md)](README.vi.md) · [60fps Showcase](https://daosi-dev.github.io/agent-eye/) · [Agent Skill Spec](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v2.2.0**) is a **high-speed, hybrid Windows computer use, desktop, and Chromium browser automation skill** built for **Antigravity**, **Claude Code**, **Codex CLI**, and **Gemini CLI**.

Instead of forcing AI agents to burn 4–7 seconds per click on blind vision loops or fail on custom-rendered apps with UIA-only trees, Agent-Eye routes every action through a **Persistent Warm Daemon (`<7 ms` IPC)** and a **5-Tier Smart Capability Router** combining **pooled Raw CDP WebSockets (`10–38 ms` background browser automation)**, **cached `CUIAutomation8` UI Automation trees (`<0.03 ms` ref lookup)**, **warm WinRT OCR (`~50 ms`)** for canvas software (CapCut, Godot, Blender, OBS, games), **Per-Monitor DPI v2 Outer-Ruler `1000×1000` Vision**, **3-Phase Bezier Drag + NCC Micro-Correction**, and **Atomic UTF-16LE Vietnamese/Unicode Clipboard Input**.

---

## Launch Film (1080p 60fps Stereo — Plays Inline)

https://github.com/user-attachments/assets/2706e7e9-fea5-468a-abdd-3c417a5b6ad9

> **▶ [Open Full-Screen Showcase & Chapter Player](https://daosi-dev.github.io/agent-eye/)** — 32s 1080p 60fps 48kHz Stereo launch film rendered natively with Google Skia C++ & SciPy DSP in [`motion_studio/`](motion_studio/).
>
> <details>
> <summary>Silent Animated WebP Preview (for offline / local IDE Markdown viewers)</summary>
>
> ![Agent-Eye 60fps Launch Film Preview](media/agent-eye-preview.webp)
>
> </details>

---

## Measured Performance Benchmarks (Real Windows v2.1 → v2.2)

Every number below was measured live on Windows (Python 3.12, median latency) comparing the v2.1 baseline against v2.2 optimizations:

| Operation / Benchmark | v2.1 Baseline | v2.2.0 Measured | Speedup / Outcome |
| :--- | ---: | ---: | :--- |
| **Dense App UIA Tree Snapshot** *(WinForms, 100+ controls)* | `15,621 ms` *(100% `UIA_TIMEOUT`)* | **`507 ms`** | **~30× faster**, zero timeouts (`ok: true`, partial-safe) |
| **Chrome Accessibility / DOM Snapshot** | `529.5 ms` *(legacy UIA)* | **`144 ms`** *(cached UIA)* · **`10.5–17.9 ms`** *(CDP DOM)* | **3.7× UIA** · **30–50× faster** via `snapshot --mode dom` |
| **Browser Click via Raw CDP** | `152.8 ms` *(fresh WebSocket)* | **`16.9–38 ms`** *(pooled WS)* | **4–9× faster**, 100% background |
| **Closed-Port CDP Probe** *(`doctor` / non-CDP desktop calls)* | `113.5 ms` | **`44.2 ms`** cold · **`0.03 ms`** cached | **>3,700× faster** warm (2s negative cache) |
| **1080p Vision Snapshot CPU** *(Outer-Ruler + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **4.29× faster** (LRU ruler + fast PNG + auto-prune) |
| **Warm Daemon IPC Round-Trip** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** median *(`0.33 ms` server)* | **`<7 ms`** persistent warm IPC + background pre-warm |
| **Cached Element `--ref` Lookup** *(`b1` DOM / `e1` UIA)* | N/A | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Instant ref resolution (`120 s` TTL cache) |

---

## Architecture: 5-Tier Smart Telemetry Router

![5-Tier Smart Telemetry Router Architecture](media/architecture.svg)

| Tier | Engine | Best For | Key v2.2 Capabilities |
| :--- | :--- | :--- | :--- |
| **Tier 1** | **Raw CDP** (`tier1_browser.py`) | Chrome, Edge, Brave web apps | Persistent `CDPSessionPool`, `snapshot --mode dom` (`b*` refs piercing Shadow DOM & same-origin iframes), `navigate`/`back`/`forward`/`reload`, `tabs`, React/Vue-safe `fill`, `select`, `hover`, container `scroll`, `eval`, `wait --selector/--url`, background `browser_screenshot` |
| **Tier 2** | **Fast UIA & `#32770`** (`tier2_uia.py`) | Native Win32, WinForms, WPF, WinUI, Electron, Open/Save dialogs | `CLSID_CUIAutomation8` (`IUIAutomation2`) + `IUIAutomationCacheRequest` bounded BFS, `e*` ref cache, background Invoke/Toggle/Selection patterns, cooperative partial budgets, `#32770` `ComboBoxEx32→Edit` fast-path |
| **Tier 2.5** | **Warm WinRT OCR** (`tier25_ocr.py`) | CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Games | Daemon pre-warmed `Windows.Media.Ocr` (`~50 ms`), diacritic-insensitive matching, `RouteCache` auto-promotion, automatic `fallback_snapshot_path` on miss |
| **Tier 3** | **Outer-Ruler `1000×1000` Vision** (`tier3_vision.py`) | Icon-only canvas handles, sliders, timelines, custom GPUs | Per-Monitor DPI v2 `mss` capture, 28px non-occluding Outer-Ruler grid, Adaptive `turbo` (auto cursor restore) & `--human` Bezier/Fitts cursor, 3-Phase Drag + vectorized NCC micro-correction (`>4 px`) |
| **Tier 4** | **Low-Level Input** (`tier4_lowlevel.py`) | Unicode/Vietnamese typing, hotkeys, window lifecycle | `AttachThreadInput` pre-focus guard, hardware `ScanCode` `SendInput`, Atomic UTF-16LE Clipboard Paste (immune to UniKey/EVKey; restores original clipboard), safe `launch`/`focus`/`close` |

---

## Zero-Friction Installation (No Python or Admin Needed)

### Option 1: One-Line Remote PowerShell Installer (Recommended)

Works on a fresh Windows 10/11 PC **even without Python, Git, or Administrator rights**:

```powershell
irm https://raw.githubusercontent.com/Daosi-dev/agent-eye/main/install.ps1 | iex
```

### Option 2: Double-Click or Local Clone

```powershell
git clone https://github.com/Daosi-dev/agent-eye.git
cd agent-eye
# Either double-click install.bat in File Explorer, or run:
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### What `install.ps1` Automates
1. **Zero-Admin Python 3.12 Bootstrap**: Actively rejects broken Microsoft Store `\Microsoft\WindowsApps\` stubs, checks `uv` → `py -3` → `PATH` → standard installs for valid Python `≥ 3.10` + `venv`, and if missing automatically installs standalone `uv` (no Admin required) to provision Python 3.12 into `.venv`.
2. **Fast CLI Entrypoints**: Installs both `agent-eye` and `antigravity-control` into `.venv\Scripts\`.
3. **Integrity-Scoped Security Keys**: Generates `session_medium.key` (or `session_high.key` in an Admin shell) with locked-down `icacls` ACLs under `%LOCALAPPDATA%\AntigravityControl\`.
4. **Multi-Agent Skill Junctions**: Links `antigravity-human-control` via Windows Directory Junctions to `~/.gemini/config/skills/` and `~/.agents/skills/` (pass `-AllAgents` to also link `~/.claude/skills/`).
5. **Warm Daemon & Self-Check**: Starts the background daemon (pre-warming UIA + WinRT OCR) and runs `doctor`.

**Installer flags:** `-AllAgents`, `-Dev` (adds `pytest`), `-NoDaemon`, `-InstallDir <path>`, `-SkipVerify`, `-DryRun`.

### Clean Uninstall

Gracefully stops the Warm Daemon, Debug HUD, and System Tray companion, unlinks all skill junctions, and clears runtime state:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
# Optional flags: -RemoveVenv (delete .venv) | -PurgeProfile (delete BrowserProfile) | -DryRun
```

---

## Native System Tray Companion & Debug HUD

<table>
<tr>
<td width="88" align="center">
  <img src="media/agent-eye-icon.svg" alt="Agent-Eye Optical Aperture Icon" width="64" height="64" />
</td>
<td>
  <strong>Native Win32 System Tray (<code>scripts/tray_icon.py</code>)</strong> — Pure <code>ctypes</code> <code>Shell_NotifyIconW</code> companion consuming <strong>~0% idle CPU</strong> (zero polling loops, automatic <code>TaskbarCreated</code> Explorer restart recovery, multi-size 16–256px crisp light/dark icon).
</td>
</tr>
</table>

```powershell
# Start / inspect / stop the System Tray companion
.\.venv\Scripts\agent-eye.exe tray start       # or: antigravity-control tray start
.\.venv\Scripts\agent-eye.exe tray status
.\.venv\Scripts\agent-eye.exe tray stop

# Or launch directly without a console window:
.\.venv\Scripts\pythonw.exe -m scripts.tray_icon
```

- **Live Daemon Telemetry**: Hover tooltip & menu header show `Daemon: Online | Offline`, integrity level (`Medium` / `High`), and active localhost port.
- **1-Click Visual Debug HUD**: Toggle the transparent click-through telemetry overlay (`Ctrl+Alt+H`, `agent-eye hud on|off|demo`, or `--debug` on any command) — **0% GPU/CPU when off**.
- **Built-In Doctor Notifications**: Right-click → **Run Health Check (Doctor)** displays a native Windows `NIF_INFO` balloon summary of DPI, monitors, CDP, UIA, and WinRT OCR readiness, plus 1-click **Restart / Stop Warm Daemon**.

---

## Comparison: Vision-Only Computer Use vs. `agent-desktop` vs. `Agent-Eye`

| Capability | Pure Computer Use (Vision-Only) | `agent-desktop` (UIA-Only) | `Agent-Eye` / `antigravity-human-control` v2.2 |
| :--- | :--- | :--- | :--- |
| **Background Browser Automation** | No (steals physical cursor) | Partial (slow Chromium UIA settle) | **Full Raw CDP (`10–38 ms`)** — pooled WS, `dom` refs, tabs, React/Vue `fill`, `eval`, background PNG |
| **Native Desktop UIA & Lifecycle** | No | Yes (`snapshot`, `launch`, `focus`, `close`) | **Fast `CUIAutomation8` BFS** + `e*` refs (`<0.03 ms` lookup), `#32770` file dialogs, full lifecycle & clipboard |
| **Canvas / Creative Apps (CapCut, Godot, Blender)** | Slow (`4–7 s` LLM vision loop/click) | Fails (UIA empty or `AMBIGUOUS_TARGET`) | **Instant** (`~50 ms` warm WinRT OCR + `~68 ms` Outer-Ruler `1000×1000` Vision fallback) |
| **Precision Sliders & Timeline Drags** | Single blind drag | Refuses `mouse-down`/`drag` headless | **3-Phase Verified Drag** (Bezier/Fitts + vectorized NCC verify + micro-drag `>4 px`) |
| **Vietnamese / Unicode Typing** | Mangled by UniKey / EVKey IME | `set-value` limited; `type` needs `--headed` | **Atomic UTF-16LE Clipboard Paste** (100% IME-proof, restores prior clipboard) |
| **Latency & Multi-Step Workflows** | High per-turn overhead | Medium per-CLI boot | **Warm Daemon (`<7 ms` IPC)** + single-RPC `batch --steps-file` pipelines |
| **Zero-Friction Setup & Tray** | Manual API/VM setup | Manual binary/toolchain | **1-line `irm \| iex` (auto `uv` + Python 3.12)** + native Win32 Tray & Debug HUD |

---

## Browser + Desktop Agent Workflows

> **Progressive Skill Docs for AI Agents:** [`SKILL.md`](SKILL.md) (lean decision tree) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

### 1. Autonomous Background Browser Workflow (Tier 1 CDP)
```powershell
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # ~10-18ms -> returns b1..bN refs
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye click --ref b5                                    # ~17-38ms pooled WebSocket
agent-eye wait --selector ".results" --timeout-ms 5000
agent-eye tabs --new "https://daosi-dev.github.io/agent-eye/"
agent-eye browser_screenshot --out "page.png" --full-page   # 100% background PNG
```

### 2. Native Windows Desktop & `#32770` File Dialog Workflow (Tier 2 UIA)
```powershell
agent-eye launch --target "notepad.exe" --wait-title "Notepad"
agent-eye snapshot --mode tree --window "Notepad" --compact # cached CUIAutomation8 -> e1..eN refs
agent-eye click --ref e4
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter
agent-eye hotkey --keys "ctrl+s"
agent-eye wait --window "Save As" --timeout-ms 3000
agent-eye type --title "Save As" --text "C:\Temp\demo.txt" --enter   # #32770 direct WM_SETTEXT + BM_CLICK
```

### 3. Canvas / Creative Apps & Multi-Step Batch (Tiers 2.5 & 3)
```powershell
# Direct WinRT OCR click (~50ms warm; returns fallback_snapshot_path automatically if missed)
agent-eye click --text "Export" --title "CapCut"

# Precision 3-phase Bezier drag on timeline/slider + NCC micro-correction
agent-eye drag --x1 180 --y1 500 --x2 640 --y2 500 --monitor 0

# Pack N desktop/browser steps into 1 daemon RPC (avoids PowerShell JSON quoting bugs)
agent-eye batch --steps-file ".\steps.json"
```

---

## Security, Administrator UAC & Mandatory Guardrails

- **100% Localhost Execution**: Daemon binds strictly to `127.0.0.1` with constant-time `hmac.compare_digest` session-key authentication.
- **Integrity-Isolated Daemons (Zero Silent UAC Bypass)**: Standard terminals use `daemon_medium.json` + `session_medium.key` (current-user ACL). Elevated Administrator terminals use `daemon_high.json` + `session_high.key` (Administrators + SYSTEM ACL only). When targeting an elevated app from a Medium shell, Agent-Eye returns `ELEVATION_REQUIRED` in `<1 ms` so the user can approve a standard Windows UAC prompt via:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\open_elevated_shell.ps1
  ```
- **No CAPTCHA / Anti-Bot Bypass**: Automatically detects Cloudflare Turnstile, reCAPTCHA, hCaptcha, and verification gates across CDP & OCR and halts with `HUMAN_HANDOFF_REQUIRED`.
- **Physical Takeover & Process Safety**: Yields immediately on physical mouse movement or `Ctrl+Alt+Esc` (`USER_INTERRUPT`), refuses closing OS-critical processes like `explorer.exe`/`csrss.exe`/`lsass.exe` (`PROTECTED_PROCESS`), blocks dangerous shortcuts unless `--force` (`BLOCKED_SHORTCUT`), and reports locked/sandboxed desktops cleanly (`DESKTOP_CAPTURE_UNAVAILABLE`).

---

## Frequently Asked Questions (FAQ)

<details>
<summary><strong>Which AI coding agents work with Agent-Eye out of the box?</strong></summary>

`install.ps1` links the `antigravity-human-control` skill automatically into **Antigravity** (`~/.gemini/config/skills/`), **Codex CLI / Gemini CLI / shared agents** (`~/.agents/skills/`), and with `-AllAgents` into **Claude Code** (`~/.claude/skills/`). You can also call `agent-eye` or `antigravity-control` directly from any custom Python agent, MCP server, or PowerShell workflow.
</details>

<details>
<summary><strong>Can it connect to my already-open Chrome, Edge, or Brave browser?</strong></summary>

Yes. Start Chrome/Edge/Brave with `--remote-debugging-port=9222` (or any custom port) and pass `--cdp-port 9222` / `--cdp-url http://127.0.0.1:9222`, or let Agent-Eye auto-discover `DevToolsActivePort` and ports `9222`/`9229`/`9333`. Prefer isolation? Use `agent-eye open_browser` to launch a dedicated persistent profile without touching your personal browser.
</details>

<details>
<summary><strong>Does it work with mixed-DPI multi-monitor setups and Vietnamese IME (UniKey/EVKey)?</strong></summary>

Yes. Every engine enables `PER_MONITOR_AWARE_V2` DPI scaling and maps `--monitor N` normalized `0..1000` coordinates to exact physical pixels. Text input defaults to Atomic UTF-16LE Clipboard Paste (`Ctrl+V` scan codes + automatic clipboard restore), eliminating UniKey/EVKey double-accent corruption on Windows.
</details>

<details>
<summary><strong>Why does the README showcase play inline without downloading an MP4?</strong></summary>

GitHub raw `.mp4` links serve `application/octet-stream` with `nosniff`, forcing a file download. Agent-Eye embeds a lightweight 2.45 MB animated WebP (`media/agent-eye-preview.webp`) directly in Markdown for instant auto-play, and pairs it with our static 60fps stereo HTML5 player on [GitHub Pages](https://daosi-dev.github.io/agent-eye/). Details in [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md).
</details>

---

## Development & Testing

```powershell
# Install with pytest dev dependencies
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev

# Run the full automated test suite (UIA perf, CDP pool/router, installer, system tray, core)
.\.venv\Scripts\pytest.exe -v

# Re-render the 60fps launch film (requires skia-python, scipy, ffmpeg)
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v3-60fps.mp4
```

Repo maintainers: see [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) for GitHub About, Topics, Social Preview (`media/agent-eye-social.png`), and GitHub Pages deployment steps.

Licensed under the [MIT License](LICENSE).
