---
name: antigravity-human-control
description: High-speed Windows desktop and Chromium browser automation skill for AI agents. Use whenever operating native Windows apps, Chromium browsers (Chrome, Edge, Brave via background CDP), Win32 Open/Save file dialogs (#32770), or custom-rendered canvas/creative apps (CapCut, Godot, Blender, OBS, games) — including DOM/UIA ref-based clicking and form filling, tabs/navigation/JS eval, WinRT OCR text locating, DPI-accurate Outer-Ruler 1000x1000 vision snapshots, single-stroke Bezier drag-and-verify, multi-step batch pipelines, window/app lifecycle, clipboard, System Tray/Debug HUD, and Vietnamese/Unicode text input.
---

# antigravity-human-control (Agent-Eye v2.2)

Hybrid Windows & Browser control CLI backed by an integrity-isolated Warm Daemon (`<7ms` IPC, background-prewarmed `CUIAutomation8` + WinRT OCR) and a 5-tier Smart Capability Router. Every command prints one JSON object (`ok`, `tier`, `elapsed_ms`, or `code`/`error`).

Always route GUI, browser, window, clipboard, and keyboard/mouse tasks through this CLI instead of ad-hoc `pyautogui` or cold Playwright/Selenium scripts.

## Entrypoints & Global Flags

Prefer the installed CLI shims (`agent-eye` or `antigravity-control` inside `.venv\Scripts\`), or fall back to `$PY $CLI` from any workspace:

```powershell
$HC  = "$HOME\.gemini\config\skills\antigravity-human-control"   # cross-agent: $HOME\.agents\skills\antigravity-human-control
$EXE = "$HC\.venv\Scripts\agent-eye.exe"                         # alias: antigravity-control.exe
# Fallback if entrypoint shim is unavailable:
$PY  = "$HC\.venv\Scripts\python.exe"; $CLI = "$HC\scripts\cli.py"
# Example fallback call: & $PY $CLI doctor --compact
```

Global flags work **before or after** any subcommand:
- `--compact`: strips bulky metadata (`monitors`, `desktop_environment`, `cdp_pool`, `browsers_installed`) for lean agent context.
- `--cdp-port <N>` / `--cdp-url <URL>`: target a specific Chrome/Edge/Brave debugging endpoint (supports `http://...`, port, or `ws://...`).
- `--debug`: display live tier/click/path telemetry on the click-through Debug HUD.

## Fast Decision Tree (Pick the Fastest Tier First)

| Target Surface | Primary Loop | Typical Speed & Mode |
| :--- | :--- | :--- |
| **1. Browser / Web App** *(Chrome, Edge, Brave)* | `snapshot --mode dom` (or `auto`) → act with `--ref b1` (`click`, `fill`, `select`, `hover`, `scroll`, `extract`), `navigate`, `back`/`forward`/`reload`, `tabs`, `wait --selector\|--url`, `eval`, `press`, `browser_screenshot` | **10–40ms**, 100% background via pooled CDP WebSockets |
| **2. Native Desktop App & `#32770` Dialogs** | `snapshot --mode tree` (or `auto`) → act with `--ref e1` (`click`, `type`, `fill`, `hover`, `scroll`), direct `click --text`, or `#32770` `type --text <path> --enter` | **144–507ms** cached `CUIAutomation8` BFS; `<0.03ms` ref lookup |
| **3. Canvas / Custom UI** *(CapCut, Godot, Blender, OBS, Games)* | `click --text "Export"` (WinRT OCR) → if missed, inspect returned `fallback_snapshot_path` or `snapshot --mode vision` (`1000x1000` Outer-Ruler) → `click --x --y` / 3-phase verified `drag` | **~50ms** warm WinRT OCR; **~68ms** 1080p Vision CPU |
| **4. Multi-Step Workflows** *(3+ actions)* | Write JSON array to file → `batch --steps-file steps.json` (or `--steps @steps.json`) | **1 daemon RPC** (eliminates ~300–550ms/turn CLI boot & PowerShell quoting bugs) |

## Automatic 5-Tier Capability Routing

1. **Tier 1 (`tier1_browser`)**: Raw CDP WebSocket pool over Chrome/Edge/Brave (`10–38ms`, background, Shadow DOM + same-origin iframe piercing, `b*` refs).
2. **Tier 2 (`tier2_uia`)**: Cached `CUIAutomation8` (`IUIAutomation2`) bounded BFS (`e*` refs, cooperative partial budgets, semantic Invoke) & `#32770` Open/Save `WM_SETTEXT`/`BM_CLICK` fast-path.
3. **Tier 2.5 (`tier25_ocr`)**: Pre-warmed `Windows.Media.Ocr` worker (`~50ms`, diacritic-insensitive); auto-selected for `CANVAS_APP` processes or after 2 UIA misses.
4. **Tier 3 (`tier3_vision`)**: Per-Monitor DPI v2 `mss` capture + 28px Outer-Ruler `1000x1000` grid + `turbo` (auto cursor restore) or `--human` Bezier/Fitts + 3-phase Drag-Verify-MicroCorrect (`>4px`).
5. **Tier 4 (`tier4_lowlevel`)**: `AttachThreadInput` pre-focus guard, hardware `ScanCode` hotkeys, and Atomic UTF-16LE Clipboard Paste (immune to UniKey/EVKey Vietnamese IME).

## Quick Command Cheat Sheet

```powershell
# Health, daemon, native System Tray companion & click-through Debug HUD
& $EXE doctor --compact
& $EXE daemon status          # start | stop | status | restart
& $EXE tray start             # start | stop | status (native Win32 tray icon, ~0% idle CPU)
& $EXE hud on                 # on | off | status | demo (hotkey: Ctrl+Alt+H)

# Window & app lifecycle + clipboard
& $EXE windows --title "Notepad"
& $EXE launch --target "notepad.exe" --wait-title "Notepad"
& $EXE focus --title "Notepad"
& $EXE close --title "Notepad"
& $EXE clipboard get          # get | set --text "..." | clear

# Browser fast loop (Tier 1 CDP — background, ~15-40ms; auto-discovers 9222/9229/9333 or DevToolsActivePort)
& $EXE open_browser --url "https://example.com" --port 9222 # or target existing browser via --cdp-port / --cdp-url
& $EXE navigate --url "https://example.com/form" --wait-until domcontentloaded
& $EXE back; & $EXE forward; & $EXE reload --ignore-cache
& $EXE snapshot --mode dom --compact
& $EXE fill --ref b3 --text "Xin chào Việt Nam!" --enter    # React/Vue/Angular-safe clear + set
& $EXE select --ref b4 --label "Vietnam"                    # or --value "vn"
& $EXE hover --ref b2                                       # triggers CSS :hover menus in background
& $EXE click --ref b5                                       # also: double_click, right_click
& $EXE press --key "Enter"                                  # Enter, Escape, Tab, Control+a
& $EXE scroll --ref b8 --delta-y 400                        # works on inner scrollable containers
& $EXE wait --selector ".result-card" --timeout-ms 5000     # also: --url "/dashboard", --window, --text
& $EXE tabs --new "https://github.com/Daosi-dev/agent-eye"  # tabs | --switch ID|IDX|Q | --close
& $EXE eval --expr "document.title"
& $EXE browser_screenshot --out "page.png" --full-page

# Desktop UIA fast loop (Tier 2 — background Invoke + cached bounds fallback)
& $EXE snapshot --mode tree --window "Notepad" --max-elements 120 --max-depth 8
& $EXE click --ref e4
& $EXE type --text "Xin chào — Đắk Lắk!" --enter            # Atomic UTF-16LE clipboard paste (restores clipboard)
& $EXE hotkey --keys "ctrl+s"

# Canvas / Vision & verified 3-phase Bezier drag (Tier 2.5 OCR + Tier 3 Outer-Ruler 1000x1000)
& $EXE click --text "Export" --title "CapCut"
& $EXE snapshot --mode vision --monitor 0                   # add --save-raw only if ungridded PNG is needed
& $EXE click --x 512 --y 340 --monitor 0
& $EXE drag --x1 180 --y1 500 --x2 640 --y2 500             # Bezier + NCC verify + micro-correct (>4px)
& $EXE extract --ocr --monitor 0                            # or --image "frame.png"

# Multi-step batch pipeline (prefer --steps-file or @file.json in PowerShell)
# steps.json: [{"action":"navigate","url":"https://example.com"},{"action":"wait_selector","selector":"h1"},{"action":"extract","selector":"h1"}]
& $EXE batch --steps-file ".\steps.json"
```

## Snapshot Modes & Ref Lifecycle

- `snapshot --mode auto` chooses **DOM (`b*`)** when targeting a browser with reachable CDP, **UIA Tree (`e*`)** for native desktop/dialogs, and gracefully falls back to **Vision (`1000x1000` PNG)** if fewer than 3 elements exist or on canvas apps.
- Both `b*` (DOM) and `e*` (UIA) refs stay warm in daemon RAM for **120 seconds** (`<0.03ms` lookup); browser refs auto-invalidate on navigation/reload. On `REF_NOT_FOUND`, simply re-run `snapshot --mode dom|tree`.

## Mandatory Guardrails & Safety Rules

- **`HUMAN_HANDOFF_REQUIRED`**: Returned whenever a CAPTCHA, Cloudflare Turnstile, reCAPTCHA, hCaptcha, or human verification gate is detected. **Stop immediately** and ask the user to complete verification in the visible UI. Never solve or bypass anti-bot challenges.
- **`ELEVATION_REQUIRED`**: Returned (`<1ms` UIPI token check) if the target window runs at Administrator integrity while the daemon is Medium (`daemon_medium` vs `daemon_high`). Report clearly and instruct the user to open an elevated shell via `scripts\open_elevated_shell.ps1` (standard Windows UAC prompt). Never attempt silent UAC/UIPI bypass.
- **`DESKTOP_CAPTURE_UNAVAILABLE`**: Returned if screen capture is blocked by a locked, headless, or sandboxed desktop (`thread_desktop != Default`). Report the block instead of retrying Vision capture (CDP `snapshot --mode dom` / `browser_screenshot` and UIA may still work if reachable).
- **`PROTECTED_PROCESS`**: Returned if `close` targets critical OS/shell processes (`explorer.exe`, `csrss.exe`, `lsass.exe`, etc.).
- **`USER_INTERRUPT`**: Returned if `Ctrl+Alt+Esc` panic hotkey is pressed or physical user mouse movement is detected mid-stroke. Yield control cleanly.
- **Drag verification & Cursor safety**: After precision `drag`, inspect `verify_crop_path` and `micro_corrected`. Default `turbo` click restores the physical mouse position; pass `--no-restore-cursor` or `--human` to keep cursor persistence.

## Progressive Reference Guides (Load Only When Needed)

- **[references/browser-cdp.md](references/browser-cdp.md)** — Connecting existing Chrome/Edge/Brave, `open_browser`, `snapshot --mode dom`, `b*` refs, navigation, tabs, React/Vue-safe `fill`, `select`, container `scroll`, `eval`, `wait`, and background `browser_screenshot`.
- **[references/desktop-uia-vision.md](references/desktop-uia-vision.md)** — `CUIAutomation8` cached tree snapshots (`e*` refs, partial budgets), `#32770` file dialogs, WinRT OCR, Outer-Ruler `1000x1000` Vision, 3-phase Bezier drag + NCC verification, Atomic Vietnamese/Unicode clipboard input, Debug HUD, and System Tray.
- **[references/batch-and-troubleshooting.md](references/batch-and-troubleshooting.md)** — Full `batch` pipeline schema (`--steps-file` / `@file.json`), complete error code recovery table, UAC elevation workflow, and multi-monitor/DPI tips.
