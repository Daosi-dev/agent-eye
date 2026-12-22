---
name: antigravity-human-control
description: High-speed Windows desktop and Chromium browser automation skill for AI agents (Agent-Eye v3.0.0). Use whenever operating native Windows apps, Chromium browsers (Chrome, Edge, Brave via background CDP with downloads/contexts/clipboard), Win32 Open/Save file dialogs (#32770), custom-rendered canvas/creative apps (CapCut, Godot, Blender, OBS, games), managed terminal ops, safe file operations, SQLite audit/archive recall, or the built-in MCP server — with strict v3.0.0 JSON envelopes, policy gates, idempotency, state/process-generation integrity, pattern-authorized UIA actions, WinRT OCR, Outer-Ruler 1000x1000 vision snapshots, Bezier drag-and-verify, and Vietnamese/Unicode input.
---

# antigravity-human-control (Agent-Eye v3.0.0)

Hybrid Windows & Browser control CLI + built-in stdlib MCP server backed by an integrity-isolated Warm Daemon (`<7ms` IPC measured baseline, pre-warmed `CUIAutomation8` + WinRT OCR) and a 5-tier Smart Capability Router plus Tier 5 managed terminal/file ops.

Always route GUI, browser, window, clipboard, and keyboard/mouse tasks through this CLI (or `agent-eye mcp`) instead of ad-hoc `pyautogui` or cold Playwright/Selenium scripts.

## Strict v3.0.0 JSON Envelope & Exit Codes

Every command emits one strict v3.0.0 JSON envelope (breaking change from v2.2 flat dicts):
- **Success:** `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}`
- **Error:** `{"ok": false, "request_id": "...", "error": {"code": "...", "message": "...", "retryable": bool, "uncertain": bool, "details": {...}}}` *(optional `"warnings"` when present)*
- **CLI timing:** `cli_total_ms` / `daemon_ms` live inside `data` (ok) or `error.details` (error).
- **Exit codes:** `0` = ok · `1` = error · `2` = human/UAC/policy/interrupt (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` = stale/uncertain (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`, or any error with `uncertain: true`).

## Entrypoints, MCP & Global Flags

```powershell
$HC  = "$HOME\.gemini\config\skills\antigravity-human-control"   # cross-agent: $HOME\.agents\skills\antigravity-human-control
$EXE = "$HC\.venv\Scripts\agent-eye.exe"                         # alias: antigravity-control.exe
# Fallback: $PY = "$HC\.venv\Scripts\python.exe"; $CLI = "$HC\scripts\cli.py"
# Built-in MCP (stdio, pure stdlib):
& $EXE mcp --mode full   # 24 core tools upfront
& $EXE mcp --mode lazy   # 5 initial tools (search_tools BM25 + doctor/snapshot/events/recall_context)
```

Global flags work **before or after** any subcommand:
- `--compact`: strips bulky `doctor` metadata (`monitors`, `desktop_environment`, `cdp_pool`, `browsers_installed`) while keeping core/state/ID fields.
- `--cdp-port <N>` / `--cdp-url <URL>`: target a Chrome/Edge/Brave debugging endpoint.
- `--policy auto|strict` & `--approve-tools`: under `strict`, `mutating`/`uncertain` actions (and file overwrites) fail closed with `POLICY_DENIED` (exit `2`) unless `--approve-tools` is passed (no pending queue).
- `--idempotency-key <KEY>`: SQLite-backed replay/dedup (`idempotency_<medium|high>.db`); returns `IDEMPOTENCY_CONFLICT` (exit `1`) on payload mismatch or `IDEMPOTENCY_IN_PROGRESS` (exit `3`).
- `--state-id <ID>` & `--request-id <ID>`: explicit snapshot freshness check & caller trace correlation.
- `--include-cursor`: composites real mouse cursor onto vision snapshots (`screen_hash` still hashes raw pixels pre-cursor).
- `--debug`: display live tier/click/path telemetry on the click-through Debug HUD.

## Fast Decision Tree (Pick the Fastest Tier First)

| Target Surface | Primary Loop | Notes |
| :--- | :--- | :--- |
| **1. Browser / Web App** *(Chrome, Edge, Brave)* | `snapshot --mode dom` → `--ref b1` (`click`, `fill`, `select`, `hover`, `scroll`, `extract`), `navigate`, `tabs`, `downloads`, `context`, `cdp_clipboard`, `wait`, `eval`, `browser_screenshot` | Background pooled CDP WebSockets (`10–38ms` baseline), `nav_generation` staleness check |
| **2. Native Desktop & `#32770` Dialogs** | `snapshot --mode tree` → `--ref e1` (`uia_action --op ...`, `click`, `type`, `fill`, `hover`, `scroll`), or `#32770` `type --text <path> --enter` | Cached `CUIAutomation8` BFS + live pattern authority & `process_generation` check |
| **3. Canvas / Custom UI** *(CapCut, Godot, Blender, OBS, Games)* | `click --text "Export"` (WinRT OCR) → inspect `fallback_snapshot_path` or `snapshot --mode vision [--include-cursor]` → `click --x --y` / 3-phase verified `drag` | Warm WinRT OCR (`~50ms` baseline), Outer-Ruler `1000x1000` Vision, `SCREEN_CHANGED` warning on raw coords |
| **4. Multi-Step Workflows** *(3+ actions)* | Write JSON array → `batch --steps-file steps.json` (or `--steps @steps.json`) | 1 daemon RPC; stops early on safety/stale/uncertain codes even with `--continue-on-error` |
| **5. Managed Shell & Safe Files** | `terminal_run [--background]` (`op_status`/`op_list`/`op_cancel`), `file_read`/`file_write`/`file_copy`/`file_move`/`file_list` | Process-tree cancel, traversal/symlink blocking, explicit `--overwrite` |

## Quick Command Cheat Sheet

```powershell
# Health, MCP, daemon, System Tray & Debug HUD
& $EXE doctor --compact
& $EXE daemon status          # start | stop | status | restart
& $EXE tray start             # start | stop | status (native Win32 tray, ~0% idle CPU)
& $EXE hud on                 # on | off | status | demo (hotkey: Ctrl+Alt+H)

# Window & app lifecycle + clipboard
& $EXE windows --title "Notepad"
& $EXE launch --target "notepad.exe" --wait-title "Notepad"
& $EXE focus --title "Notepad"
& $EXE close --title "Notepad"
& $EXE clipboard get          # get | set --text "..." | clear

# Tier 1: Browser CDP (background, pooled WS)
& $EXE open_browser --url "https://example.com" --port 9222
& $EXE navigate --url "https://example.com/form" --wait-until domcontentloaded
& $EXE snapshot --mode dom --compact                                # returns state_id + b1..bN refs
& $EXE fill --ref b3 --text "Xin chào Việt Nam!" --enter --state-id st_dom_...
& $EXE select --ref b4 --label "Vietnam"                            # or --value "vn"
& $EXE hover --ref b2; & $EXE click --ref b5; & $EXE scroll --ref b8 --delta-y 400
& $EXE tabs --new "https://github.com/Daosi-dev/agent-eye"          # --switch ID|IDX|Q | --close
& $EXE downloads list                                               # list | status | progress | set_dir --dir <path>
& $EXE context create --url "https://example.com" --dispose-on-detach   # create | list | close --context-id <id>
& $EXE cdp_clipboard get                                            # get | set --text "..."
& $EXE wait --selector ".result-card" --timeout-ms 5000             # --url, --window, --text
& $EXE eval --expr "document.title"
& $EXE browser_screenshot --out "page.png" --full-page

# Tier 2: Desktop UIA & pattern-authorized actions
& $EXE snapshot --mode tree --window "Notepad" --max-elements 120 --max-depth 8
& $EXE uia_action --ref e4 --op invoke                              # toggle|select|expand|collapse|set_text|set_value|increment|decrement|scroll_*|focus
& $EXE type --text "Xin chào — Đắk Lắk!" --enter                    # Atomic UTF-16LE clipboard paste
& $EXE hotkey --keys "ctrl+s"

# Tier 2.5 OCR & Tier 3 Vision
& $EXE click --text "Export" --title "CapCut"
& $EXE snapshot --mode vision --monitor 0 --include-cursor          # returns state_id + screen_hash
& $EXE click --x 512 --y 340 --monitor 0
& $EXE drag --x1 180 --y1 500 --x2 640 --y2 500                     # Bezier + NCC verify + micro-correct (>4px)
& $EXE extract --ocr --monitor 0                                    # or --image "frame.png"

# Tier 5: Managed terminal & safe file operations
& $EXE terminal_run --command "pytest -q" --background              # returns operation_id
& $EXE op_status --operation-id op_... --offset 0 --limit 6000      # also: op_list | op_cancel --operation-id op_...
& $EXE file_read --path "notes.txt" --base-dir "." --offset 0 --limit 65536
& $EXE file_write --path "out.txt" --content "hello" --overwrite    # refuses overwrite without --overwrite
& $EXE file_copy --src "a.txt" --dst "b.txt" --overwrite            # also: file_move | file_list --path "."

# Audit log & local context compaction (no API key required)
& $EXE events --limit 50 --cmd click --ok true                      # also: --after-seq, --filter-request-id
& $EXE trace --target-request-id "<request_id>"
& $EXE stats
& $EXE compact --objective "Finish form submission" --max-events 200   # optional --summary-file <path>
& $EXE list_archives
& $EXE recall_context --archive-id "<archive_id>" --offset 0 --limit 6000

# Multi-step batch pipeline
& $EXE batch --steps-file ".\steps.json"
```

## State Integrity & Mandatory Guardrails

- **State & Process Integrity:** Every `snapshot` issues a `state_id` (`120s` TTL) plus `process_generation` (`HWND + GetProcessTimes FILETIME + UIA RuntimeId` SHA-256), `nav_generation` (DOM), or `screen_hash` (Vision). Refs auto-verify on mutating actions/`uia_action` (returning `STALE_STATE` / `PROCESS_GENERATION_MISMATCH`, exit `3`). Raw `--x/--y` `click`/`drag` emits a non-blocking `SCREEN_CHANGED` warning if the screen hash drifted.
- **`HeldInputLedger`:** Held keys/mouse buttons are tracked per request and auto-released in LIFO order on cancel, error, or daemon shutdown.
- **Policy & Risk:** Read-only commands stay allowed under `--policy strict`; `mutating`/`uncertain` (`eval`, `batch`, `terminal_run --action run`, overwrites) require `--approve-tools` (fail-closed `POLICY_DENIED`, exit `2`).
- **Safety Stops:**
  - **`HUMAN_HANDOFF_REQUIRED`** (exit `2`): CAPTCHA / Turnstile / reCAPTCHA / hCaptcha detected. **Stop immediately** and ask the user to complete verification manually.
  - **`ELEVATION_REQUIRED`** (exit `2`): High-integrity target from Medium daemon. Advise `scripts\open_elevated_shell.ps1` (standard UAC prompt). Never bypass UAC.
  - **`USER_INTERRUPT`** (exit `2`): `Ctrl+Alt+Esc` panic hotkey or physical mouse movement (`uncertain: true` if mid-mutation). Yield cleanly.
  - **`DESKTOP_CAPTURE_UNAVAILABLE`** / **`PROTECTED_PROCESS`** (exit `1`): Report the block instead of retrying or force-killing OS processes.

## Progressive Reference Guides (Load Only When Needed)

- **[references/browser-cdp.md](references/browser-cdp.md)** — CDP auto-discovery, `snapshot --mode dom`, `b*` refs, `nav_generation`, `downloads`, `context`, `cdp_clipboard`, navigation, tabs, React/Vue `fill`, `eval`, `wait`, and background `browser_screenshot`.
- **[references/desktop-uia-vision.md](references/desktop-uia-vision.md)** — `CUIAutomation8` tree snapshots, `uia_action` live pattern authority, `process_generation`, `#32770` dialogs, WinRT OCR, `--include-cursor` / `screen_hash` / DWM bounds, 3-phase Bezier drag, Tier 5 `terminal_run` & `file_*`, Unicode clipboard, HUD & Tray.
- **[references/batch-and-troubleshooting.md](references/batch-and-troubleshooting.md)** — Strict v3.0.0 envelope, exit codes 0/1/2/3, policy/idempotency, `batch` schema & early-stop codes, SQLite audit & local compaction/recall, MCP config (`full`/`lazy`), v2.2→v3.0 migration, error recovery table, UAC & multi-monitor/DPI tips.
