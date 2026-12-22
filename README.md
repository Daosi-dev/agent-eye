<div align="center">

![Agent-Eye — antigravity-human-control 5-Tier Hybrid Windows & Browser Control](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Version 3.0.0](https://img.shields.io/badge/Version-3.0.0-D4451A.svg)](pyproject.toml)
[![Platform: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

**English** · [Tiếng Việt (README.vi.md)](README.vi.md) · [60fps Showcase](https://daosi-dev.github.io/agent-eye/) · [Agent Skill Spec](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v3.0.0**) is a **high-speed, hybrid Windows computer use, desktop, Chromium browser, and managed-terminal automation skill + built-in MCP server** for **Antigravity**, **Claude Code**, **Codex CLI**, and **Gemini CLI**.

Built on a **Persistent Warm Daemon (`<7 ms` IPC baseline)** and a **5-Tier Smart Capability Router + Tier 5 Managed Terminal & Safe File Ops**, **v3.0.0** adds a NOCA-inspired reliability & safety upgrade: **strict v3.0.0 JSON envelopes & exit codes `0/1/2/3`**, **fail-closed policy gates (`--policy auto|strict` + `--approve-tools`)**, **SQLite idempotency**, **`state_id` / `process_generation` / `nav_generation` / `screen_hash` freshness checks**, **`HeldInputLedger` LIFO auto-release**, **pattern-authorized `uia_action`**, **CDP `downloads` / `context` / `cdp_clipboard`**, **Vision `--include-cursor` & DWM extended-frame bounds**, **integrity-scoped SQLite audit logs & local context compaction**, and a **pure-stdlib MCP server (`--mode full` / `--mode lazy`)**.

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

## Measured Real Windows Baseline Telemetry (v2.1 → v2.2)

Every number below is **measured real Windows baseline/telemetry** (Python 3.12, median latency) comparing v2.1 against v2.2 optimizations. *(Separate v3.0.0 Windows benchmarks are intentionally omitted until re-measured live on Windows hardware.)*

| Operation / Benchmark | v2.1 Baseline | v2.2 Measured (Windows Baseline) | Speedup / Outcome |
| :--- | ---: | ---: | :--- |
| **Dense App UIA Tree Snapshot** *(WinForms, 100+ controls)* | `15,621 ms` *(100% `UIA_TIMEOUT`)* | **`507 ms`** | **~30× faster**, zero timeouts (`ok: true`, partial-safe) |
| **Chrome Accessibility / DOM Snapshot** | `529.5 ms` *(legacy UIA)* | **`144 ms`** *(cached UIA)* · **`10.5–17.9 ms`** *(CDP DOM)* | **3.7× UIA** · **30–50× faster** via `snapshot --mode dom` |
| **Browser Click via Raw CDP** | `152.8 ms` *(fresh WebSocket)* | **`16.9–38 ms`** *(pooled WS)* | **4–9× faster**, 100% background |
| **Closed-Port CDP Probe** *(`doctor` / non-CDP desktop calls)* | `113.5 ms` | **`44.2 ms`** cold · **`0.03 ms`** cached | **>3,700× faster** warm (2s negative cache) |
| **1080p Vision Snapshot CPU** *(Outer-Ruler + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **4.29× faster** (LRU ruler + fast PNG + auto-prune) |
| **Warm Daemon IPC Round-Trip** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** median *(`0.33 ms` server)* | **`<7 ms`** persistent warm IPC + background pre-warm |
| **Cached Element `--ref` Lookup** *(`b1` DOM / `e1` UIA)* | N/A | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Instant ref resolution (`120 s` TTL cache) |

---

## Architecture: 5-Tier Smart Router + Tier 5 Managed Ops

![5-Tier Smart Telemetry Router Architecture](media/architecture.svg)

| Tier | Engine | Best For | Key v3.0.0 Capabilities |
| :--- | :--- | :--- | :--- |
| **Tier 1** | **Raw CDP** (`tier1_browser.py`) | Chrome, Edge, Brave web apps | Persistent `CDPSessionPool`, `snapshot --mode dom` (`b*` refs + Shadow DOM & same-origin iframes), `nav_generation` staleness check, `downloads` (`list\|status\|progress\|set_dir`), `context` (`create\|list\|close`), `cdp_clipboard` (`get\|set`), React/Vue `fill`, `select`, `hover`, `scroll`, `eval`, `wait`, background `browser_screenshot` |
| **Tier 2** | **Fast UIA & `#32770`** (`tier2_uia.py`) | Native Win32, WinForms, WPF, WinUI, Electron, Open/Save dialogs | `CLSID_CUIAutomation8` (`IUIAutomation2`) BFS, `process_generation` (`HWND + GetProcessTimes FILETIME + UIA RuntimeId`), live pattern-authorized `uia_action` (`invoke`, `press`, `toggle`, `select`, `expand`, `collapse`, `set_text`, `set_value`, `increment`, `decrement`, `scroll_*`, live `IsEnabled && IsKeyboardFocusable` `focus`), `#32770` fast-path |
| **Tier 2.5** | **Warm WinRT OCR** (`tier25_ocr.py`) | CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Games | Daemon pre-warmed `Windows.Media.Ocr`, diacritic-insensitive matching, `RouteCache` auto-promotion, automatic `data.fallback_snapshot_path` on miss |
| **Tier 3** | **Outer-Ruler `1000×1000` Vision** (`tier3_vision.py`) | Icon-only canvas handles, sliders, timelines, custom GPUs | Per-Monitor DPI v2 `mss` capture, 28px Outer-Ruler grid, `--include-cursor` real cursor composition, `screen_hash` (pre-cursor) with non-blocking `SCREEN_CHANGED` warnings on raw `--x/--y`, `DWMWA_EXTENDED_FRAME_BOUNDS`, 3-Phase Bezier Drag + NCC micro-correction (`>4 px`) |
| **Tier 4** | **Low-Level Input** (`tier4_lowlevel.py`) | Unicode/Vietnamese typing, hotkeys, window lifecycle | `HeldInputLedger` LIFO auto-release on cancel/error/shutdown, `AttachThreadInput` pre-focus guard, hardware `ScanCode` `SendInput`, Atomic UTF-16LE Clipboard Paste (immune to UniKey/EVKey), safe `launch`/`focus`/`close` |
| **Tier 5** | **Managed Terminal & Safe Files** (`tier5_terminal.py`) | Build/test commands, background jobs, safe file I/O | `terminal_run` (sync/bg, `operation_id`, `2 MB` capture cap), `op_status` (paged), `op_list`, `op_cancel` (process-tree kill / Windows Job Object), `file_read`/`file_write`/`file_copy`/`file_move`/`file_list` (traversal/symlink blocked, refuses overwrite without `--overwrite`) |

---

## Built-In Stdlib MCP Server & v3.0.0 Reliability Layer

### Pure-Stdlib MCP Server (`agent-eye mcp`)
Zero extra dependencies — speaks JSON-RPC 2.0 over stdio (`NDJSON` & `Content-Length:` framing):
- **`--mode full`** *(default)* — exposes all **24 core tools** upfront (`doctor`, `windows`, `window_action`, `snapshot`, `click`, `drag`, `type`, `fill`, `select`, `hover`, `press_keys`, `scroll`, `extract`, `uia_action`, `browser_nav`, `tabs`, `downloads`, `eval`, `browser_screenshot`, `terminal_run`, `file_ops`, `batch`, `events`, `recall_context`).
- **`--mode lazy`** — starts with **5 tools** (`search_tools`, `doctor`, `snapshot`, `events`, `recall_context`) and reveals tools on demand via a local Okapi BM25 index.

Ready-to-paste config for **Antigravity**, **Claude Code**, **Codex CLI**, or **Gemini CLI**:

```json
{
  "mcpServers": {
    "agent-eye": {
      "command": "C:\\Users\\You\\.gemini\\config\\skills\\antigravity-human-control\\.venv\\Scripts\\agent-eye.exe",
      "args": ["mcp", "--mode", "full"]
    }
  }
}
```

> Switch `"full"` to `"lazy"` for minimal context overhead, or append `"--policy", "strict"` (plus `"--approve-tools"` when authorized) to enforce strict policy checks across MCP calls.

### Strict Contracts, Audit Log & Local Context Compaction
- **Strict v3.0.0 Envelopes:**
  - Success: `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}`
  - Error: `{"ok": false, "request_id": "...", "error": {"code": "...", "message": "...", "retryable": bool, "uncertain": bool, "details": {...}}}`
- **CLI Exit Codes:** `0` ok · `1` error · `2` human/UAC/policy/interrupt (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` stale/uncertain (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`).
- **Policy, Risk & Idempotency:** `--policy auto|strict` + `--approve-tools` (fail-closed, no pending queue); risk classes `read-only` / `mutating` / `uncertain`; SQLite WAL `--idempotency-key` (`idempotency_<medium|high>.db`) with SHA-256 response integrity checks; `--state-id` & `--request-id` on every command.
- **SQLite Audit Log:** `events`, `trace`, `stats` backed by integrity-isolated `audit_medium.db` / `audit_high.db` with secret & clipboard redaction and `10,000` events / `14` days retention.
- **Local Context Compaction (no API key):** `compact [--summary-file ...]`, `list_archives`, and `recall_context` (`6,000`-char paged recall, 5-section handoff archive under `archives_medium/` or `archives_high/`).

---

## Migrating from v2.2 → v3.0

- **Breaking JSON Envelope:** Responses moved from flat v2.2 dicts to `data` (success) and structured `error: {code, message, retryable, uncertain, details}` (failure), with `cli_total_ms`/`daemon_ms` nested inside `data` or `error.details`.
- **Semantic Exit Codes:** Handle exit `2` (human/UAC/policy/interrupt — halt) and exit `3` (stale/uncertain — re-snapshot or inspect `events` before retrying).
- **Safe Automation Defaults:** Pass `--state-id` / `--idempotency-key` on critical retries, use `--overwrite` explicitly for file replacements, and optionally enable `--policy strict`.
- **MCP Integration:** Replace custom CLI wrappers with `agent-eye mcp --mode full|lazy`. See [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md) for the full checklist.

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
1. **Zero-Admin Python 3.12 Bootstrap**: Rejects broken Microsoft Store `\Microsoft\WindowsApps\` stubs and auto-installs standalone `uv` (no Admin required) to provision Python 3.12 into `.venv`.
2. **Fast CLI Entrypoints**: Installs both `agent-eye` and `antigravity-control` into `.venv\Scripts\`.
3. **Integrity-Scoped Security Keys**: Generates `session_medium.key` (or `session_high.key` in an Admin shell) with locked-down `icacls` ACLs under `%LOCALAPPDATA%\AntigravityControl\`.
4. **Multi-Agent Skill Junctions**: Links `antigravity-human-control` to `~/.gemini/config/skills/` and `~/.agents/skills/` (pass `-AllAgents` to also link `~/.claude/skills/`).
5. **Warm Daemon, Self-Check & MCP Snippet**: Starts the daemon, runs `doctor`, and prints a ready-to-paste `mcpServers` JSON snippet with your exact install path.

**Installer flags:** `-AllAgents`, `-Dev` (adds `pytest`), `-NoDaemon`, `-InstallDir <path>`, `-SkipVerify`, `-DryRun`.

### Clean Uninstall

Gracefully stops the Warm Daemon, Debug HUD, and System Tray companion, unlinks all skill junctions, and clears runtime state including `audit_*.db*`, `idempotency_*.db*`, and `archives_*/`:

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
.\.venv\Scripts\agent-eye.exe tray start       # start | status | stop
.\.venv\Scripts\pythonw.exe -m scripts.tray_icon
```

- **Live Daemon Telemetry**: Tooltip & menu show `Daemon: Online | Offline`, integrity level (`Medium` / `High`), and active localhost port.
- **1-Click Visual Debug HUD**: Click-through telemetry overlay (`Ctrl+Alt+H`, `agent-eye hud on|off|demo`, or `--debug`) — **0% GPU/CPU when off**.
- **Built-In Doctor Notifications**: Right-click → **Run Health Check (Doctor)** shows a native Windows `NIF_INFO` balloon summary, plus 1-click **Restart / Stop Warm Daemon**.

---

## Comparison: Vision-Only Computer Use vs. `agent-desktop` vs. `Agent-Eye v3.0`

| Capability | Pure Computer Use (Vision-Only) | `agent-desktop` (UIA-Only) | `Agent-Eye` v3.0.0 |
| :--- | :--- | :--- | :--- |
| **Background Browser Automation** | No (steals physical cursor) | Partial (slow Chromium UIA settle) | **Raw CDP (`10–38 ms` baseline)** — pooled WS, `b*` refs, `nav_generation`, `downloads`, `context`, `cdp_clipboard`, `browser_screenshot` |
| **Native Desktop UIA & Lifecycle** | No | Yes | **`CUIAutomation8` BFS** + `uia_action` live patterns, `process_generation`, `#32770` fast-path |
| **Canvas / Creative Apps** | Slow (`4–7 s` LLM loop/click) | Fails (empty UIA) | **Warm WinRT OCR** + Outer-Ruler `1000×1000` Vision (`--include-cursor`, `screen_hash`, DWM bounds) |
| **Precision Sliders & Timeline Drags** | Single blind drag | Refuses headless drag | **3-Phase Verified Drag** (Bezier/Fitts + NCC verify + micro-drag `>4 px`) |
| **Safety, Contracts & Idempotency** | Ad-hoc | Basic | **Strict v3.0.0 envelopes**, exit `0/1/2/3`, `--policy strict`, `--idempotency-key`, `HeldInputLedger` |
| **Terminal, Safe Files & Audit** | External scripts | None | **Tier 5 `terminal_run` + safe `file_*`**, SQLite audit (`events`/`trace`/`stats`) & local `compact`/`recall_context` |
| **MCP Server & Setup** | Manual API/VM | Manual toolchain | **Built-in stdlib MCP (`full`/`lazy` BM25)** + 1-line `irm \| iex` (auto `uv` + Python 3.12) |

---

## Quick Workflows

> **Progressive Skill Docs for AI Agents:** [`SKILL.md`](SKILL.md) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

```powershell
# 1. Tier 1 CDP: background browser + tracked downloads
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # returns state_id + b1..bN refs
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye downloads list                                    # list | status | progress | set_dir --dir <path>
agent-eye browser_screenshot --out "page.png" --full-page

# 2. Tier 2 UIA: pattern-authorized action with process_generation verification
agent-eye snapshot --mode tree --window "Notepad" --compact
agent-eye uia_action --ref e4 --op invoke                   # toggle|select|expand|collapse|set_text|set_value|focus|scroll_*
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter

# 3. Tier 2.5 OCR / Tier 3 Vision with real cursor + Tier 5 managed terminal & safe files
agent-eye click --text "Export" --title "CapCut"
agent-eye snapshot --mode vision --monitor 0 --include-cursor
agent-eye terminal_run --command "pytest -q" --background   # returns operation_id -> op_status / op_cancel
agent-eye file_write --path "notes.md" --content "v3 ready" --overwrite

# 4. Audit log, local compaction & single-RPC batch
agent-eye events --limit 25 --cmd click
agent-eye compact --objective "Ship v3.0.0"                 # returns archive_id -> recall_context
agent-eye batch --steps-file ".\steps.json"
```

---

## Security, Administrator UAC & Mandatory Guardrails

- **100% Localhost Execution**: Daemon binds strictly to `127.0.0.1` with constant-time `hmac.compare_digest` session-key authentication.
- **Integrity-Isolated Daemons & Stores**: Standard terminals use `daemon_medium.json`, `session_medium.key`, `audit_medium.db`, `idempotency_medium.db`, and `archives_medium/`. Elevated shells use the `_high` equivalents with Administrators + SYSTEM ACLs. Targeting an elevated window from Medium returns `ELEVATION_REQUIRED` (exit `2`) so the user can approve a standard UAC prompt via `scripts\open_elevated_shell.ps1`.
- **No CAPTCHA / Anti-Bot Bypass**: Automatically detects Cloudflare Turnstile, reCAPTCHA, hCaptcha, and verification gates across CDP & OCR and halts with `HUMAN_HANDOFF_REQUIRED` (exit `2`).
- **Physical Takeover & Input Recovery**: Yields immediately on physical mouse movement or `Ctrl+Alt+Esc` (`USER_INTERRUPT`, exit `2`), releases held keys/buttons in LIFO order via `HeldInputLedger`, refuses closing OS-critical processes (`PROTECTED_PROCESS`), blocks dangerous shortcuts unless `--force` (`BLOCKED_SHORTCUT`), and reports locked/sandboxed desktops cleanly (`DESKTOP_CAPTURE_UNAVAILABLE`).

---

## Frequently Asked Questions (FAQ)

<details>
<summary><strong>Which AI coding agents work with Agent-Eye out of the box?</strong></summary>

`install.ps1` links the `antigravity-human-control` skill automatically into **Antigravity** (`~/.gemini/config/skills/`), **Codex CLI / Gemini CLI / shared agents** (`~/.agents/skills/`), and with `-AllAgents` into **Claude Code** (`~/.claude/skills/`). In v3.0.0, all of them can also connect directly via the built-in stdio MCP server (`agent-eye mcp --mode full` or `--mode lazy`).
</details>

<details>
<summary><strong>Can it connect to my already-open Chrome, Edge, or Brave browser?</strong></summary>

Yes. Start Chrome/Edge/Brave with `--remote-debugging-port=9222` and pass `--cdp-port 9222` / `--cdp-url http://127.0.0.1:9222`, or let Agent-Eye auto-discover `DevToolsActivePort` and ports `9222`/`9229`/`9333`. Use `agent-eye open_browser` for a dedicated persistent profile or `agent-eye context create` for isolated incognito-like contexts.
</details>

<details>
<summary><strong>Does it work with mixed-DPI multi-monitor setups and Vietnamese IME (UniKey/EVKey)?</strong></summary>

Yes. Every engine enables `PER_MONITOR_AWARE_V2` DPI scaling and uses `DWMWA_EXTENDED_FRAME_BOUNDS` for accurate window bounds. Text input defaults to Atomic UTF-16LE Clipboard Paste (`Ctrl+V` scan codes + automatic clipboard restore), eliminating UniKey/EVKey double-accent corruption.
</details>

<details>
<summary><strong>Why does the README showcase play inline without downloading an MP4?</strong></summary>

GitHub raw `.mp4` links serve `application/octet-stream` with `nosniff`, forcing a file download. Agent-Eye embeds an animated WebP (`media/agent-eye-preview.webp`) directly in Markdown and pairs it with the 60fps stereo HTML5 player on [GitHub Pages](https://daosi-dev.github.io/agent-eye/). Details in [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md).
</details>

---

## Development & Testing

```powershell
# Install with pytest dev dependencies
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev

# Run the full automated test suite
.\.venv\Scripts\pytest.exe -v

# Re-render the 60fps launch film (requires skia-python, scipy, ffmpeg)
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v3-60fps.mp4
```

Repo maintainers: see [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) for GitHub About, Topics, Social Preview (`media/agent-eye-social.png`), and GitHub Pages deployment steps.

Licensed under the [MIT License](LICENSE).
