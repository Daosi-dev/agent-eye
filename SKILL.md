---
name: antigravity-human-control
description: High-speed Windows desktop and Chromium browser automation skill (Agent-Eye v3.0.0). Use for native Windows apps, Chromium browsers (background CDP with downloads/contexts/clipboard), #32770 file dialogs, canvas/creative apps (CapCut, Godot, Blender, OBS, games), managed terminal ops, safe file ops, SQLite audit/archive recall, and the built-in MCP server — with strict v3.0.0 JSON envelopes, exit codes 0/1/2/3, policy gates, idempotency, state/process-generation integrity, UIA patterns, WinRT OCR, Outer-Ruler 1000x1000 vision, Bezier drag-and-verify, and Vietnamese/Unicode input.
---

# antigravity-human-control (Agent-Eye v3.0.0)

Hybrid Windows & Browser CLI + built-in stdlib MCP server backed by an integrity-isolated Warm Daemon (`<7ms` IPC baseline) and a 5-tier Smart Router plus Tier 5 managed terminal/file ops. Always route GUI, browser, window, clipboard, and input tasks here instead of ad-hoc `pyautogui` or cold Playwright/Selenium scripts.

## Strict v3.0.0 JSON Envelope & Exit Codes

- **Success:** `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}` (`cli_total_ms`/`daemon_ms` inside `data`).
- **Error:** `{"ok": false, "request_id": "...", "error": {"code": "...", "message": "...", "retryable": bool, "uncertain": bool, "details": {...}}}`.
- **Exit codes:** `0` ok · `1` error · `2` human/UAC/policy/interrupt (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` stale/uncertain (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`).

## Entrypoints, MCP & Global Flags

```powershell
$HC  = "$HOME\.gemini\config\skills\antigravity-human-control"   # cross-agent: $HOME\.agents\skills\antigravity-human-control
$EXE = "$HC\.venv\Scripts\agent-eye.exe"                         # alias: antigravity-control.exe
& $EXE mcp --mode full   # 24 core tools upfront  |  --mode lazy: 5 tools + BM25 search_tools
```

Global flags (before or after subcommand): `--compact` (slim `doctor` output) · `--cdp-port <N>` / `--cdp-url <URL>` · `--policy auto|strict` + `--approve-tools` (`strict` fails closed with `POLICY_DENIED`, exit `2`) · `--idempotency-key <KEY>` (SQLite dedup; conflict→`1`, in-progress→`3`) · `--state-id <ID>` · `--request-id <ID>` · `--include-cursor` (vision) · `--debug` (HUD).

## Fast Decision Tree

| Surface | Primary Loop | Notes |
| :--- | :--- | :--- |
| **1. Browser** *(Chrome/Edge/Brave)* | `snapshot --mode dom` → `--ref b1` (`click`, `fill`, `select`, `hover`, `scroll`, `extract`), `navigate`, `tabs`, `downloads`, `context`, `cdp_clipboard`, `wait`, `eval`, `browser_screenshot` | Pooled background CDP (`10–38ms` baseline), `nav_generation` check |
| **2. Native Desktop & `#32770`** | `snapshot --mode tree` → `--ref e1` (`uia_action --op ...`, `click`, `type`, `fill`, `hover`, `scroll`), or `#32770` `type --text <path> --enter` | Cached `CUIAutomation8` BFS + `process_generation` & live patterns |
| **3. Canvas / Custom UI** | `click --text "Export"` (WinRT OCR) → `fallback_snapshot_path` or `snapshot --mode vision [--include-cursor]` → `click --x --y` / 3-phase `drag` | Warm OCR (`~50ms` baseline), Outer-Ruler `1000x1000`, `SCREEN_CHANGED` warning |
| **4. Multi-Step (3+ ops)** | `batch --steps-file steps.json` (or `--steps @steps.json`) | 1 RPC; stops early on safety/stale/uncertain codes |
| **5. Shell & Safe Files** | `terminal_run [--background]` (`op_status`/`op_list`/`op_cancel`), `file_read`/`write`/`copy`/`move`/`list` | Tree cancel, traversal/symlink block, explicit `--overwrite` |

## Quick Command Cheat Sheet

```powershell
# Health, daemon, tray, HUD & window lifecycle
& $EXE doctor --compact; & $EXE daemon status; & $EXE tray start; & $EXE hud on   # Ctrl+Alt+H
& $EXE windows --title "Notepad"; & $EXE launch --target "notepad.exe" --wait-title "Notepad"
& $EXE focus --title "Notepad"; & $EXE close --title "Notepad"; & $EXE clipboard get

# Tier 1: Browser CDP
& $EXE open_browser --url "https://example.com" --port 9222
& $EXE navigate --url "https://example.com/form" --wait-until domcontentloaded
& $EXE snapshot --mode dom --compact                                # state_id + b1..bN
& $EXE fill --ref b3 --text "Xin chào Việt Nam!" --enter --state-id st_dom_...
& $EXE select --ref b4 --label "Vietnam"; & $EXE hover --ref b2; & $EXE click --ref b5
& $EXE tabs --new "https://github.com/Daosi-dev/agent-eye"          # --switch | --close
& $EXE downloads list                                               # list|status|progress|set_dir --dir <p>
& $EXE context create --url "https://example.com" --dispose-on-detach
& $EXE cdp_clipboard get                                            # get|set --text "..."
& $EXE wait --selector ".card" --timeout-ms 5000; & $EXE eval --expr "document.title"
& $EXE browser_screenshot --out "page.png" --full-page

# Tier 2 UIA, Tier 2.5 OCR & Tier 3 Vision
& $EXE snapshot --mode tree --window "Notepad" --max-elements 120 --max-depth 8
& $EXE uia_action --ref e4 --op invoke                              # toggle|select|expand|collapse|set_text|set_value|increment|decrement|scroll_*|focus
& $EXE type --text "Xin chào — Đắk Lắk!" --enter; & $EXE hotkey --keys "ctrl+s"
& $EXE click --text "Export" --title "CapCut"
& $EXE snapshot --mode vision --monitor 0 --include-cursor          # state_id + screen_hash
& $EXE click --x 512 --y 340 --monitor 0
& $EXE drag --x1 180 --y1 500 --x2 640 --y2 500                     # Bezier + NCC micro-correct (>4px)

# Tier 5 terminal/files, audit, local compaction & batch
& $EXE terminal_run --command "pytest -q" --background              # -> operation_id
& $EXE op_status --operation-id op_... --offset 0 --limit 6000      # also: op_list | op_cancel
& $EXE file_read --path "notes.txt" --base-dir "." --offset 0 --limit 65536
& $EXE file_write --path "out.txt" --content "hello" --overwrite    # also: file_copy | file_move | file_list
& $EXE events --limit 50 --cmd click --ok true                      # also: trace | stats
& $EXE compact --objective "Finish form" --max-events 200           # -> archive_id; list_archives | recall_context
& $EXE batch --steps-file ".\steps.json"
```

## State Integrity & Mandatory Guardrails

- **Freshness:** `snapshot` returns `state_id` (`120s` TTL) plus `process_generation` (`HWND + FILETIME + RuntimeId`), `nav_generation` (DOM), or pre-cursor `screen_hash` (Vision). Ref calls auto-verify (`STALE_STATE` / `PROCESS_GENERATION_MISMATCH`, exit `3`); raw `--x/--y` warns `SCREEN_CHANGED` on drift.
- **`HeldInputLedger`:** Tracks held keys/buttons per request and auto-releases LIFO on cancel, error, or daemon shutdown.
- **Policy:** Under `--policy strict`, read-only calls pass; `mutating`/`uncertain` (`eval`, `batch`, `terminal_run --action run`, overwrites) require `--approve-tools` (`POLICY_DENIED`, exit `2`).
- **Hard Stops:** `HUMAN_HANDOFF_REQUIRED` (`2`: CAPTCHA/Turnstile/reCAPTCHA/hCaptcha — stop & ask user) · `ELEVATION_REQUIRED` (`2`: use `scripts\open_elevated_shell.ps1`) · `USER_INTERRUPT` (`2`: `Ctrl+Alt+Esc`/physical mouse — yield) · `DESKTOP_CAPTURE_UNAVAILABLE` / `PROTECTED_PROCESS` (`1`: report block).

## Progressive Reference Guides

- [references/browser-cdp.md](references/browser-cdp.md) — CDP discovery, `dom` snapshots, `b*` refs, `nav_generation`, `downloads`, `context`, `cdp_clipboard`, tabs, `eval`, `browser_screenshot`.
- [references/desktop-uia-vision.md](references/desktop-uia-vision.md) — `CUIAutomation8` tree, `uia_action`, `process_generation`, `#32770`, WinRT OCR, `--include-cursor`/`screen_hash`/DWM bounds, Bezier drag, Tier 5 `terminal_run` & `file_*`, HUD & Tray.
- [references/batch-and-troubleshooting.md](references/batch-and-troubleshooting.md) — v3.0.0 envelope, exit codes `0/1/2/3`, policy/idempotency, `batch` schema, SQLite audit & compaction, MCP (`full`/`lazy`), v2.2→v3.0 migration, error recovery, UAC & DPI.
