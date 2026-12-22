# Tier 1 Browser CDP Reference (`agent-eye` v3.0.0)

Tier 1 (`scripts/engines/tier1_browser.py` facade → `scripts/engines/browser/`) talks directly to **Chrome**, **Edge**, and **Brave** over persistent pooled CDP WebSockets — **100% background** with zero cursor/focus theft (real Windows baseline: **10–38ms** DOM snapshots & pooled clicks).

> All commands return the strict v3.0.0 envelope (`data` / `error`). Under `--policy strict`, pass `--approve-tools` for mutating calls.

## 1. Connecting (Auto-Discovery vs Managed Launch)

Auto-discovery order:
1. Explicit `--cdp-url` (`http://127.0.0.1:9222`, `127.0.0.1:9222`, `9222`, or `ws://.../devtools/page/...`).
2. Explicit `--cdp-port <N>`.
3. `DevToolsActivePort` under `%LOCALAPPDATA%` for `AntigravityControl\BrowserProfile`, `Google\Chrome\User Data`, `Microsoft\Edge\User Data`, or `BraveSoftware\Brave-Browser\User Data`.
4. Parallel TCP probe on `9222`, `9229`, `9333` (`40ms` timeout, `2.0s` negative cache → `<0.03ms` warm).

*Extension/devtools targets (`devtools://`, `chrome-extension://`, `edge-extension://`, `chrome-untrusted://`) are skipped automatically.*

```powershell
# Option A: Managed persistent profile (%LOCALAPPDATA%\AntigravityControl\BrowserProfile)
agent-eye open_browser --url "https://example.com" --browser auto --port 9222   # add --headless to hide

# Option B: Attach to an existing Chrome / Edge / Brave debug window
msedge.exe --remote-debugging-port=9333 --user-data-dir="$env:LOCALAPPDATA\EdgeDebugProfile"
agent-eye snapshot --mode dom --cdp-port 9333
agent-eye navigate --url "https://github.com" --cdp-url "http://127.0.0.1:9333"
```

## 2. `snapshot --mode dom`, `state_id`, `nav_generation` & `b*` Refs

```powershell
agent-eye snapshot --mode dom --max-elements 150 --compact
```

In one CDP round-trip, `snapshot --mode dom`:
- Collects visible, enabled interactive controls (piercing **open Shadow DOM** & **same-origin `<iframe>`**).
- Sorts in-viewport elements first; caches `b1..bN` (`DOM_REF_CACHE`, `120s` TTL) on `window.__agyRefs`.
- Issues `state_id` (`st_dom_...`) bound to URL and tab `nav_generation`.

**Staleness protection:** `navigate`, `back`, `forward`, and `reload` increment `nav_generation` in `data`; closing a tab drops it. Mutating `--ref b*` calls verify `state_id`, URL, and `nav_generation` and reject stale refs with **`STALE_STATE`** (exit `3`) — re-run `snapshot --mode dom`.

Example `data.elements[]` item:
```json
{"ref":"b3","tag":"input","role":"textbox","name":"Search repositories","selector":"#query-input","bbox":[310,82,420,38],"x":520.0,"y":101.0,"in_viewport":true,"type":"search"}
```

| Command | Usage | Notes |
| :--- | :--- | :--- |
| `click` | `click --ref b5` / `--selector "#submit"` / `--text "Sign in"` | CDP mouse events (`--button`, `--clicks`, `--state-id`, `--idempotency-key`). |
| `double_click` / `right_click` | `double_click --ref b5` / `right_click --ref b5` | Shorthands for `--clicks 2` / `--button right`. |
| `fill` | `fill --ref b3 --text "hello" [--no-clear] [--enter]` | **Preferred for forms.** Native value setter + `input`/`change` (React/Vue/Angular/Svelte). |
| `type` | `type --ref b3 --text "hello" [--enter]` | Focuses element + CDP `Input.insertText` (Unicode/Vietnamese). |
| `select` | `select --ref b7 --value "vn"` or `--label "Vietnam"` | Selects `<option>` + fires `input`/`change`. |
| `hover` | `hover --ref b2` / `--selector ".menu"` | Virtual `mouseMoved` for CSS `:hover` menus in background. |
| `scroll` | `scroll --ref b8 --delta-y 400` | CDP `mouseWheel` on inner containers or body (`--delta-y`/`--delta-x` or `--dy`/`--dx`). |
| `extract` | `extract --ref b9` / `--selector "article"` | Reads visible `innerText` (read-only). |
| `press` | `press --key "Enter"` / `"Control+a"` | CDP `rawKeyDown`+`keyUp` with modifiers (`Control`, `Alt`, `Shift`, `Meta`). |

## 3. Navigation & Tabs

```powershell
agent-eye navigate --url "https://daosi-dev.github.io/agent-eye/" --wait-until load --timeout-ms 10000
agent-eye back; agent-eye forward; agent-eye reload --ignore-cache --wait-until domcontentloaded

agent-eye tabs                                                # list open page tabs
agent-eye tabs --new "https://github.com/Daosi-dev/agent-eye" # open & track
agent-eye tabs --switch 0                                     # 0-based index, target ID, or query
agent-eye tabs --switch "github.com"
agent-eye tabs --close                                        # close active (or ID/index/query)
```

## 4. Downloads, Isolated Contexts & CDP Clipboard (v3.0.0)

```powershell
# Tracked downloads (list/status/progress read-only; set_dir mutating — MCP uses download_dir)
agent-eye downloads list
agent-eye downloads status --guid "<download-guid>"
agent-eye downloads progress --guid "<download-guid>"
agent-eye downloads set_dir --dir "C:\Temp\AgentDownloads"

# Isolated incognito-like contexts (CLI/daemon RPC only; list read-only, create/close mutating)
agent-eye context create --url "https://example.com" --proxy "http://127.0.0.1:8080" --dispose-on-detach
agent-eye context list
agent-eye context close --context-id "<context-id>"

# Browser-scoped clipboard (CLI/daemon RPC only; audit-redacted & truncated to 256 chars)
agent-eye cdp_clipboard get
agent-eye cdp_clipboard set --text "Copied inside browser"
```

## 5. Waiting, JavaScript Eval & Background Screenshots

```powershell
agent-eye wait --selector ".dashboard-loaded" --timeout-ms 8000
agent-eye wait --url "/settings/profile" --timeout-ms 5000
agent-eye wait --selector "main" --text "Saved successfully" --timeout-ms 5000

# Risk: uncertain (requires --approve-tools under --policy strict)
agent-eye eval --expr "document.querySelectorAll('a.repo-link').length"
agent-eye eval --expr "({url: location.href, title: document.title})"

# Works occluded, minimized, or headless
agent-eye browser_screenshot --out ".\viewport.png"
agent-eye browser_screenshot --out ".\fullpage.png" --full-page
```

## 6. WebSocket Pool & CAPTCHA Safety Gate

- **`CDPSessionPool`:** Warm Daemon keeps pooled WebSockets open per target tab and auto-reconnects on drop.
- **Anti-Bot Guardrail (`HUMAN_HANDOFF_REQUIRED`, exit `2`):** Checks title/DOM for `cf-turnstile`, `g-recaptcha`, `h-captcha`, `"verify you are human"`, `"just a moment..."`, and `"are you a robot"`. **Stop immediately** and ask the user to complete verification manually.
