<div align="center">

![Agent-Eye — antigravity-human-control 5-Tier Hybrid Windows & Browser Control](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Version 3.0.0](https://img.shields.io/badge/Version-3.0.0-D4451A.svg)](pyproject.toml)
[![Platform: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

**English** · [Tiếng Việt](README.vi.md) · [60fps Showcase](https://daosi-dev.github.io/agent-eye/) · [Skill Spec](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v3.0.0**) is a fast, hybrid Windows desktop, Chromium browser, and managed-terminal automation skill + built-in stdlib MCP server for **Antigravity**, **Claude Code**, **Codex CLI**, and **Gemini CLI**.

Powered by a persistent **Warm Daemon (`<7 ms` IPC baseline)** and a **5-Tier Smart Router + Tier 5 Managed Ops**, v3.0.0 adds strict JSON envelopes (`0/1/2/3` exit codes), fail-closed policy gates (`--policy strict`), SQLite idempotency, `state_id` / `process_generation` / `nav_generation` / `screen_hash` freshness checks, `HeldInputLedger` LIFO auto-release, pattern-authorized `uia_action`, CDP `downloads`/`context`/`cdp_clipboard`, Vision `--include-cursor` & DWM bounds, SQLite audit logs, and local context compaction.

## Launch Film (1080p 60fps Stereo)

https://github.com/user-attachments/assets/2706e7e9-fea5-468a-abdd-3c417a5b6ad9

> **▶ [Open Full-Screen Showcase](https://daosi-dev.github.io/agent-eye/)** — 24s 1080p 60fps stereo film (128 BPM + industrial foley + Nano Banana 2.5D parallax layers) built in [`motion_studio/`](motion_studio/) (see [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md)).
>
> <details>
> <summary>Silent Animated WebP Preview (v4 Nano Banana Parallax)</summary>
>
> ![Agent-Eye v4 60fps Launch Film Preview](media/agent-eye-preview-v4.webp)
>
> </details>

## Measured Windows Baseline Telemetry (v2.1 → v2.2)

Measured real Windows median latency (Python 3.12). *v3.0.0 Windows benchmarks are intentionally omitted until re-measured on Windows hardware.*

| Operation | v2.1 Baseline | v2.2 Measured | Speedup / Outcome |
| :--- | ---: | ---: | :--- |
| **Dense App UIA Tree** *(WinForms, 100+ controls)* | `15,621 ms` *(timeout)* | **`507 ms`** | **~30× faster**, zero timeouts |
| **Chrome Snapshot** *(UIA / CDP DOM)* | `529.5 ms` *(UIA)* | **`144 ms`** UIA · **`10.5–17.9 ms`** DOM | **3.7× UIA** · **30–50× CDP** |
| **Browser Click via Raw CDP** | `152.8 ms` *(new WS)* | **`16.9–38 ms`** *(pooled WS)* | **4–9× faster**, background |
| **Closed-Port CDP Probe** | `113.5 ms` | **`44.2 ms`** cold · **`0.03 ms`** cached | **>3,700× faster** warm (2s cache) |
| **1080p Vision Snapshot CPU** *(Ruler + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **4.29× faster** |
| **Warm Daemon IPC** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** *(`0.33 ms` server)* | **`<7 ms`** + pre-warm |
| **Cached `--ref` Lookup** *(`b1` / `e1`)* | N/A | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Instant (`120 s` TTL) |

## Architecture: 5-Tier Smart Router + Tier 5 Managed Ops

![5-Tier Smart Telemetry Router Architecture](media/architecture.svg)

| Tier | Engine & Subpackage | Best For | Key v3.0.0 Capabilities |
| :--- | :--- | :--- | :--- |
| **Tier 1** | **Raw CDP** (`scripts/engines/browser/`) | Chrome, Edge, Brave | `CDPSessionPool`, `snapshot --mode dom` (`b*` refs, Shadow DOM/iframes), `nav_generation`, `downloads`, `context`, `cdp_clipboard`, React/Vue `fill`, `browser_screenshot` |
| **Tier 2** | **Fast UIA** (`scripts/engines/uia/`) | Win32, WinForms, WPF, WinUI, Electron, `#32770` | `CUIAutomation8` BFS, `process_generation`, pattern-authorized `uia_action` (incl. live `focus`), `#32770` fast-path |
| **Tier 2.5** | **Warm WinRT OCR** (`tier25_ocr.py`) | CapCut, Godot, Blender, OBS, Unity, games | Pre-warmed `Windows.Media.Ocr`, diacritic-insensitive match, `RouteCache` promotion, `fallback_snapshot_path` |
| **Tier 3** | **Vision `1000×1000`** (`tier3_vision.py`) | Icon handles, sliders, timelines, GPUs | Per-Monitor DPI v2, 28px Outer-Ruler, `--include-cursor`, pre-cursor `screen_hash`, DWM bounds, 3-phase Bezier drag + NCC |
| **Tier 4** | **Low-Level Input** (`tier4_lowlevel.py`) | Unicode/Vietnamese, hotkeys, lifecycle | `HeldInputLedger` LIFO release, `AttachThreadInput`, `ScanCode`, Atomic UTF-16LE paste (UniKey/EVKey-safe), `launch`/`focus`/`close` |
| **Tier 5** | **Terminal & Files** (`scripts/engines/terminal/`) | Builds, tests, bg jobs, safe file I/O | `terminal_run` (`2 MB` cap, `op_status`/`op_list`/`op_cancel` tree kill), `file_read`/`write`/`copy`/`move`/`list` (traversal/symlink blocked, explicit `--overwrite`) |

## Built-In Stdlib MCP Server & v3.0.0 Contracts

Pure-stdlib JSON-RPC 2.0 over stdio (`scripts/mcp/`, `NDJSON` & `Content-Length:`). **`--mode full`** *(default)* exposes **24 tools**; **`--mode lazy`** starts with **5 tools** (`search_tools`, `doctor`, `snapshot`, `events`, `recall_context`) backed by local Okapi BM25.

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

> Use `"lazy"` for minimal context overhead, or append `"--policy", "strict"` (plus `"--approve-tools"` when authorized).

- **Envelope:** ok `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}` · error `{"ok": false, "request_id": "...", "error": {"code", "message", "retryable", "uncertain", "details"}}`.
- **Exit Codes:** `0` ok · `1` error · `2` human/UAC/policy/interrupt (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` stale/uncertain (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`).
- **Policy & Idempotency:** `--policy auto|strict` + `--approve-tools` (fail-closed); risk classes `read-only` / `mutating` / `uncertain`; SQLite WAL `--idempotency-key`; `--state-id` & `--request-id`.
- **Audit & Local Compaction:** Integrity-isolated `audit_<medium|high>.db` (`events`, `trace`, `stats`, secret/clipboard redaction, `10,000` events / `14` days) + no-API-key `compact`, `list_archives`, `recall_context` (`6,000`-char paging).

## Quick Install & Uninstall

```powershell
# One-line zero-admin Windows install (bootstraps uv + Python 3.12 + .venv + skills + daemon)
irm https://raw.githubusercontent.com/Daosi-dev/agent-eye/main/install.ps1 | iex

# Local clone (or double-click install.bat):
git clone https://github.com/Daosi-dev/agent-eye.git && cd agent-eye
powershell -ExecutionPolicy Bypass -File .\install.ps1   # -AllAgents -Dev -NoDaemon -InstallDir -SkipVerify -DryRun

# Clean uninstall (stops daemon/HUD/tray, removes junctions & audit/idempotency/archives DBs):
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 # -RemoveVenv -PurgeProfile -DryRun
```

`install.ps1` rejects broken Microsoft Store Python stubs, provisions `.venv`, installs `agent-eye` / `antigravity-control`, creates ACL-locked `session_<medium|high>.key`, links `~/.gemini/config/skills/` & `~/.agents/skills/` (`-AllAgents` adds `~/.claude/skills/`), starts the daemon, runs `doctor`, and prints your `mcpServers` JSON.

## System Tray Companion & Debug HUD

<table>
<tr>
<td width="76" align="center"><img src="media/agent-eye-icon.svg" alt="Agent-Eye Icon" width="52" height="52" /></td>
<td><strong>Win32 System Tray (<code>scripts/tray_icon.py</code>)</strong> — pure <code>ctypes</code> <code>Shell_NotifyIconW</code>, ~0% idle CPU, live daemon status/integrity/port tooltip, Explorer <code>TaskbarCreated</code> recovery, Doctor <code>NIF_INFO</code> balloon, and 1-click Debug HUD toggle (<code>Ctrl+Alt+H</code>, 0% GPU/CPU when off).</td>
</tr>
</table>

```powershell
.\.venv\Scripts\agent-eye.exe tray start     # start | status | stop (or: hud on|off|demo)
```

## Quick Workflows

> Agent docs: [`SKILL.md`](SKILL.md) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

```powershell
# Tier 1 CDP: background browser + tracked downloads
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # returns state_id + b1..bN
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye downloads list                                    # list | status | progress | set_dir --dir <path>

# Tier 2 UIA / Tier 2.5 OCR / Tier 3 Vision
agent-eye snapshot --mode tree --window "Notepad" --compact
agent-eye uia_action --ref e4 --op invoke                   # toggle|select|expand|set_text|set_value|focus|scroll_*
agent-eye click --text "Export" --title "CapCut"
agent-eye snapshot --mode vision --monitor 0 --include-cursor

# Tier 5 managed terminal, safe files, audit, compaction & batch
agent-eye terminal_run --command "pytest -q" --background   # -> operation_id (op_status / op_cancel)
agent-eye file_write --path "notes.md" --content "v3 ready" --overwrite
agent-eye events --limit 25 --cmd click
agent-eye compact --objective "Ship v3.0.0"                 # -> archive_id (recall_context)
agent-eye batch --steps-file ".\steps.json"
```

## Safety, UAC & v2.2 → v3.0 Migration

- **Localhost & UAC Isolation:** Daemon binds to `127.0.0.1` (`hmac.compare_digest`). Standard vs elevated shells isolate `daemon_<medium|high>.json`, `session_*.key`, `audit_*.db`, `idempotency_*.db`, and `archives_*/`. Elevated targets return `ELEVATION_REQUIRED` (exit `2`) → run `scripts\open_elevated_shell.ps1`.
- **Mandatory Stops:** Detects CAPTCHA/Turnstile/reCAPTCHA/hCaptcha (`HUMAN_HANDOFF_REQUIRED`, exit `2`), yields to physical mouse or `Ctrl+Alt+Esc` (`USER_INTERRUPT`, exit `2`), releases held inputs LIFO (`HeldInputLedger`), blocks OS-critical `close` (`PROTECTED_PROCESS`), and blocks dangerous hotkeys unless `--force` (`BLOCKED_SHORTCUT`).
- **v2.2 → v3.0 Migration:** Parse `data` / `error: {code, message, retryable, uncertain, details}` (breaking change from flat dicts); handle exit `2` (halt) & `3` (re-snapshot/inspect); pass `--state-id`, `--idempotency-key`, and `--overwrite`; adopt `agent-eye mcp --mode full|lazy`. Full checklist in [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md).

## Modular Layout & Development

Core logic is split into clean subpackages behind thin facades: `scripts/router/` (capability routing & fallback), `scripts/mcp/` (BM25 + stdio server), `scripts/engines/browser/` (CDP pool, DOM, downloads/contexts), `scripts/engines/uia/` (`CUIAutomation8` cache & actions), and `scripts/engines/terminal/` (process tree & safe file ops).

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v4-60fps.mp4
```

Maintainers: [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) · [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md) · Licensed under [MIT](LICENSE).
