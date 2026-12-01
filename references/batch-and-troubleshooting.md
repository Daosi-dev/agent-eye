# Batch Pipelines, Error Codes & Troubleshooting

---

## 1. Multi-Step `batch` Pipelines (Single Daemon RPC)

Each Windows CLI invocation pays ~250–380ms of Python interpreter boot overhead, whereas the Warm Daemon executes actions in milliseconds (`<7ms` IPC). Whenever a task has **3+ deterministic steps**, pack them into a single `batch` call.

### Recommended Invocation (Avoids PowerShell Quoting Bugs)
Write the JSON step array to a file and pass `--steps-file` (or `@path.json`):

```powershell
# Preferred: explicit file flag
agent-eye batch --steps-file ".\steps.json"

# Shorthand @file syntax (also supports continuing past non-fatal errors)
agent-eye batch --steps "@.\steps.json" --continue-on-error

# Inline JSON (only for tiny 1–2 step sequences)
agent-eye batch --steps '[{"action":"click","ref":"b3"},{"action":"sleep","ms":150}]'
```

Global `--cdp-port` and `--cdp-url` passed to `batch` automatically propagate to every step unless overridden inside an individual step object.

### Supported Batch Actions Schema

| `action` | Key Parameters | Purpose |
| :--- | :--- | :--- |
| `click` / `double_click` / `right_click` | `ref`, `selector`, `text`, `title`, `x`, `y`, `monitor`, `button`, `clicks`, `human`, `no_restore_cursor`, `no_snapshot_on_fail` | Smart-routed click (Ref / CDP / UIA / OCR / Vision). |
| `type` | `text`, `ref`, `selector`, `title`, `human`, `no_clipboard`, `enter` | Atomic UTF-16LE clipboard paste, `#32770` fast-path, or CDP insertText. |
| `fill` | `ref`, `selector`, `text`, `clear` (or `no_clear`), `enter`, `title` | Clear + set input value (React/Vue/Angular-safe on CDP; Ctrl+A+Paste on UIA ref). |
| `hover` | `ref`, `selector`, `x`, `y`, `monitor`, `title` | Move pointer / CDP hover over target. |
| `select` | `ref`, `selector`, `value`, `label` | Select `<option>` in browser `<select>`. |
| `press` | `key`, `title`, `force` | Press key/combo (CDP in browser, Tier 4 scan codes on desktop). |
| `hotkey` | `keys`, `force` | Hardware scan-code hotkey (e.g., `"ctrl+s"`). |
| `drag` | `x1`, `y1`, `x2`, `y2`, `monitor`, `turbo`, `no_verify` | 3-phase Bezier drag + NCC verification. |
| `scroll` | `ref`, `selector`, `delta_y`, `delta_x`, `dy`, `dx`, `x`, `y`, `monitor`, `title` | CDP container `mouseWheel` or Win32 wheel scroll. |
| `snapshot` | `mode` (`auto\|dom\|tree\|vision`), `window`, `monitor`, `max_elements`, `max_depth`, `no_grid`, `save_raw`, `out` | Capture DOM refs, UIA tree, or Vision frame mid-pipeline. |
| `extract` | `ref`, `selector`, `title`, `monitor`, `ocr`, `image` | Extract DOM text, UIA text, or WinRT OCR lines. |
| `navigate` | `url`, `wait_until` (`load\|domcontentloaded\|none`), `timeout_ms` | Navigate active browser tab via CDP. |
| `back` / `forward` / `reload` | `ignore_cache`, `wait_until`, `timeout_ms` (for `reload`) | Browser history & reload. |
| `tabs` / `new_tab` / `switch_tab` / `close_tab` | `url` (`new_tab`), `target` (`switch_tab`/`close_tab`), or `new`/`switch`/`close` (`tabs`) | Manage browser tabs mid-batch. |
| `eval` | `expr` | Evaluate JavaScript expression in active tab. |
| `browser_screenshot` | `out`, `full_page` | Background CDP PNG capture. |
| `wait` | `window`, `text`, `selector`, `url`, `monitor`, `timeout_ms` | Unified wait across window, OCR text, CSS selector, or URL substring. |
| `wait_selector` | `selector`, `timeout_ms` | Wait for CSS selector via CDP. |
| `wait_url` | `url`, `timeout_ms` | Wait for active tab URL to contain substring. |
| `wait_window` | `title`, `timeout_ms` | Wait for visible desktop window matching title. |
| `wait_text` | `text`, `title`, `monitor`, `timeout_ms` | Wait for text via OCR (or CDP DOM if `cdp_port`/`cdp_url` set). |
| `sleep` | `ms` | Short deterministic pause (in milliseconds). |

### Example 1: Autonomous Browser Form Pipeline (`web_steps.json`)
```json
[
  {"action": "navigate", "url": "https://example.com/search", "wait_until": "domcontentloaded"},
  {"action": "wait_selector", "selector": "input[name='q']", "timeout_ms": 5000},
  {"action": "fill", "selector": "input[name='q']", "text": "Agent-Eye Windows automation", "enter": true},
  {"action": "wait_selector", "selector": ".results-list", "timeout_ms": 5000},
  {"action": "extract", "selector": ".results-list"},
  {"action": "browser_screenshot", "out": "search_results.png"}
]
```

### Example 2: Canvas Export + `#32770` Save Dialog (`export_steps.json`)
```json
[
  {"action": "click", "text": "Export", "title": "CapCut"},
  {"action": "wait_window", "title": "Save As", "timeout_ms": 4000},
  {"action": "type", "title": "Save As", "text": "C:\\Videos\\final_cut.mp4", "enter": true},
  {"action": "wait_text", "text": "Exported", "title": "CapCut", "timeout_ms": 15000}
]
```

---

## 2. Complete Error Code & Recovery Reference

### Mandatory Safety & OS Guardrails
| Code | Cause | Required Action |
| :--- | :--- | :--- |
| `HUMAN_HANDOFF_REQUIRED` | CAPTCHA, Turnstile, reCAPTCHA, hCaptcha, or human verification gate detected. | **Stop immediately.** Ask the user to solve verification in the visible UI. Never attempt to bypass. |
| `ELEVATION_REQUIRED` | Target window runs as Administrator (High integrity) while daemon is Medium integrity (Windows UIPI). | Report clearly and advise launching an elevated shell via `scripts\open_elevated_shell.ps1`. Never bypass UAC silently. |
| `DESKTOP_CAPTURE_UNAVAILABLE` | Session is locked, headless, or on an isolated sandbox desktop (`thread_desktop != Default`). | Report clearly; do not loop Vision capture. Use Tier 1 CDP (`snapshot --mode dom`, `browser_screenshot`) or Tier 2 UIA if reachable. |
| `PROTECTED_PROCESS` | `close` targeted a critical Windows process (`explorer.exe`, `csrss.exe`, `lsass.exe`, etc.). | Refuse and inform the user; do not force-kill OS processes. |
| `USER_INTERRUPT` | User pressed `Ctrl+Alt+Esc` panic hotkey or moved the physical mouse mid-stroke. | Yield immediately and ask the user before resuming. |
| `BLOCKED_SHORTCUT` | `hotkey` / `press` blocked a dangerous system combo (`alt+f4`, `win+l`, etc.). | Confirm intent before passing `--force`. |

### Browser CDP (`tier1_browser`)
| Code | Cause | Recovery |
| :--- | :--- | :--- |
| `NO_CDP_ENDPOINT` | No Chromium browser listening on `9222/9229/9333` or `DevToolsActivePort`. | Run `open_browser --url "..."` or pass `--cdp-port <N>` / `--cdp-url <URL>`. |
| `REF_NOT_FOUND` | `b*` ref expired (>120s), page navigated, or DOM mutated. | Re-run `snapshot --mode dom` and use the fresh ref. |
| `ELEMENT_NOT_FOUND` | Selector/text/ref not matched in current DOM or iframes. | Run `snapshot --mode dom` or `wait --selector ...` first. |
| `ELEMENT_NOT_EDITABLE` / `INVALID_ELEMENT` / `OPTION_NOT_FOUND` | `fill` targeted non-input, or `select` option mismatch. | Inspect `elements` from `snapshot --mode dom` to verify tag/role and option text/value. |
| `TAB_NOT_FOUND` | `tabs --switch` or `--close` query matched no open tab. | Run `tabs` to list exact indices/IDs/URLs. |
| `CDP_TIMEOUT` / `CDP_CONNECTION_ERROR` / `CDP_START_TIMEOUT` | Browser hung, closed, or port blocked. | Check `doctor`; restart managed browser with `open_browser`. |
| `NO_BROWSER_FOUND` | Neither Chrome, Edge, nor Brave found in Registry/standard paths. | Install Chrome/Edge/Brave or pass a custom browser endpoint via `--cdp-url`. |
| `JS_EVAL_ERROR` / `NAVIGATION_FAILED` | Exception in `--expr` or unreachable URL. | Fix JS expression or check network/URL spelling. |

### Desktop UIA, OCR & Input (`tier2` / `tier25` / `tier4`)
| Code | Cause | Recovery |
| :--- | :--- | :--- |
| `REF_NOT_FOUND` | `e*` ref expired (>120s) or overwritten by a newer snapshot. | Re-run `snapshot --mode tree --window "..."`. |
| `UIA_TIMEOUT` / `UIA_EMPTY_TREE` / `UIA_NOT_FOUND` | App is custom-rendered (canvas/game) or unresponsive to UIA. | Fall back to `click --text "..."` (WinRT OCR) or `snapshot --mode vision` + `click --x --y`. |
| `DIALOG_EDIT_NOT_FOUND` | Non-standard file dialog without `#32770` Edit ID `1148`/`1152`. | Use `snapshot --mode tree` on the dialog window and target the Edit ref. |
| `OCR_TEXT_NOT_FOUND` | Text not visible on screen or occluded. | Inspect `fallback_snapshot_path` returned in JSON, scroll/focus window, or click via Vision coordinates. |
| `OCR_UNAVAILABLE` / `OCR_WORKER_CRASH` | Windows OCR language pack missing or PowerShell worker crashed. | Run `doctor` to inspect `winrt_ocr`; restart daemon (`daemon restart`) or use Vision `snapshot --mode vision`. |
| `WINDOW_NOT_FOUND` | No visible window matches `--title` / `--hwnd`. | Run `windows` to inspect exact titles and process names. |
| `CLIPBOARD_LOCKED` | Another app holds the Win32 clipboard open. | Retry once or pass `--no-clipboard` to `type`. |

### Daemon, CLI & Batch
| Code | Cause | Recovery |
| :--- | :--- | :--- |
| `DAEMON_UNAVAILABLE` / `DAEMON_START_FAILED` / `AUTH_FAILED` | Stale `daemon_*.json` or mismatched `session_*.key`. | Run `agent-eye daemon restart`; if persistent, re-run `.\install.ps1`. |
| `STEPS_FILE_NOT_FOUND` / `INVALID_STEPS_JSON` / `UNKNOWN_BATCH_ACTION` | Missing file, malformed JSON, or unsupported `action` name. | Validate JSON array syntax against the table above and check file path. |
| `WAIT_TIMEOUT` / `WAIT_WINDOW_TIMEOUT` / `WAIT_TEXT_TIMEOUT` | Target condition did not appear within `--timeout-ms`. | Increase `--timeout-ms` or inspect current screen with `snapshot --mode auto`. |

---

## 3. UAC & Administrator Windows (`ELEVATION_REQUIRED`)

Windows UIPI enforces strict isolation between Medium-integrity and High-integrity (Administrator) processes:
- **Standard terminals** connect to `daemon_medium.json` authenticated by `session_medium.key` (current-user ACL).
- **Elevated Administrator terminals** connect to `daemon_high.json` authenticated by `session_high.key` (Administrators + SYSTEM ACL only — Medium processes cannot read or hijack it).
- When `ELEVATION_REQUIRED` is returned, run the sanctioned UAC launcher:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\open_elevated_shell.ps1
  ```
  Approve the standard Windows UAC dialog, then execute commands targeting the elevated app from that Administrator terminal.

---

## 4. Multi-Monitor & Mixed-DPI Notes

- Run `agent-eye doctor` (without `--compact`) to inspect every monitor's `index`, `left`, `top`, `width`, `height`, and `dpi_scale`.
- `snapshot --mode vision --monitor N` and `click --x X --y Y --monitor N` both use `0..1000` normalized coordinates scoped to monitor `N` (`0` = primary display).
- When using `snapshot --mode vision --window "Title"`, check `capture_bounds` in the response: `0..1000` grid coordinates map to the captured window rectangle (or pass `monitor` coordinates from a full-monitor snapshot when using `click --x --y --monitor N`).
- For precise window clicking without coordinate math, prefer `--ref b*` (browser), `--ref e*` (desktop UIA), or `click --text` (OCR) — all resolve physical DPI coordinates automatically.
