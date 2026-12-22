# Tier 1 Browser CDP Reference (`agent-eye` v3.0.0)

Tier 1 (`scripts/engines/tier1_browser.py`) communicates directly with Chromium-based browsers (**Chrome**, **Edge**, **Brave**) over persistent, pooled Chrome DevTools Protocol (CDP) WebSockets. All browser actions run **100% in the background** without stealing focus or the physical cursor (real Windows baseline: **10–38ms** for DOM snapshots and pooled clicks).

> **v3.0.0 Envelope:** All commands below return `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}` (or the strict error envelope). Pass `--policy strict --approve-tools` when invoking mutating browser actions under strict policy.

---

## 1. Connecting to a Browser (Auto-Discovery vs Managed Launch)

### Auto-Discovery Order
1. Explicit `--cdp-url` (`http://127.0.0.1:9222`, `127.0.0.1:9222`, `9222`, or direct `ws://.../devtools/page/...`).
2. Explicit `--cdp-port <N>`.
3. `DevToolsActivePort` files in:
   - `%LOCALAPPDATA%\AntigravityControl\BrowserProfile\DevToolsActivePort`
   - `%LOCALAPPDATA%\Google\Chrome\User Data\DevToolsActivePort`
   - `%LOCALAPPDATA%\Microsoft\Edge\User Data\DevToolsActivePort`
   - `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\DevToolsActivePort`
4. Parallel non-blocking TCP probe across ports `9222`, `9229`, `9333` (`40ms` timeout, cached negatively for `2.0s` so desktop calls pay `<0.03ms`).

### Option A: Launch Managed Automation Profile (Recommended)
Persistent profile under `%LOCALAPPDATA%\AntigravityControl\BrowserProfile`:

```powershell
agent-eye open_browser --url "https://example.com" --browser auto --port 9222
# Headless mode (no window shown):
agent-eye open_browser --url "https://example.com" --headless --port 9222
```

Flags: `--url <URL>` (default `about:blank`), `--browser auto|chrome|edge|brave` (default `auto`), `--port <N>` (default `9222`), `--headless`.

### Option B: Connect to an Existing Chrome / Edge / Brave Window
```powershell
msedge.exe --remote-debugging-port=9333 --user-data-dir="$env:LOCALAPPDATA\EdgeDebugProfile"
agent-eye snapshot --mode dom --cdp-port 9333
agent-eye navigate --url "https://github.com" --cdp-url "http://127.0.0.1:9333"
```

> **Smart Tab Filtering**: Auto-discovery skips `devtools://`, `chrome-extension://`, `edge-extension://`, and `chrome-untrusted://` targets so commands always hit real web pages.

---

## 2. Fast `snapshot --mode dom`, `state_id`, `nav_generation` & `b*` Refs

```powershell
agent-eye snapshot --mode dom --max-elements 150 --compact
```

In a single CDP round-trip, `snapshot --mode dom`:
- Collects visible, enabled interactive elements (`a[href]`, `button`, `input`, `textarea`, `select`, `summary`, `[contenteditable]`, ARIA roles, focusable `[tabindex]`).
- Pierces **open Shadow DOM** roots and **same-origin `<iframe>`** documents automatically.
- Sorts **in-viewport elements first**, top-to-bottom, left-to-right.
- Caches `b1..bN` refs in `DOM_REF_CACHE` (**120s TTL**), binds them on `window.__agyRefs`, and records a v3.0.0 `state_id` (`st_dom_...`) plus URL and `nav_generation`.

### Automatic `nav_generation` & `state_id` Staleness Protection (v3.0.0)
- `navigate`, `back`, `forward`, and `reload` increment the tab's `nav_generation` counter and return `"nav_generation": <int>` inside `data`. Tab close drops it.
- Mutating calls targeting a `--ref b*` automatically verify the bound `state_id`, URL, and `nav_generation` before executing (you can also pass `--state-id st_dom_...` explicitly). If the tab navigated or the snapshot expired, Agent-Eye refuses the stale action with **`STALE_STATE`** (exit code `3`). Simply re-run `snapshot --mode dom`.

Example element entry inside `data.elements`:
```json
{
  "ref": "b3",
  "tag": "input",
  "role": "textbox",
  "name": "Search repositories",
  "selector": "#query-input",
  "bbox": [310, 82, 420, 38],
  "x": 520.0,
  "y": 101.0,
  "in_viewport": true,
  "type": "search"
}
```

### Acting on `b*` Refs (or CSS Selectors)

| Command | Usage | Notes |
| :--- | :--- | :--- |
| `click` | `click --ref b5` / `--selector "#submit"` / `--text "Sign in"` | Dispatches real CDP mouse events (`--button left\|right\|middle`, `--clicks 1\|2`, optional `--state-id`, `--idempotency-key`). |
| `double_click` / `right_click` | `double_click --ref b5` / `right_click --ref b5` | Shorthands for `click --clicks 2` and `click --button right`. |
| `fill` | `fill --ref b3 --text "hello" [--no-clear] [--enter]` | **Preferred for web forms.** Uses native value setter + `input`/`change` events (React/Vue/Angular/Svelte-safe). |
| `type` | `type --ref b3 --text "hello" [--enter]` | Focuses element and inserts Unicode/Vietnamese text via CDP `Input.insertText`. |
| `select` | `select --ref b7 --value "vn"` or `--label "Vietnam"` | Selects `<option>` in `<select>` and dispatches `input` & `change`. |
| `hover` | `hover --ref b2` or `--selector ".menu-trigger"` | Moves virtual CDP pointer (`mouseMoved`) to trigger CSS `:hover` menus in background. |
| `scroll` | `scroll --ref b8 --delta-y 400` | Dispatches CDP `mouseWheel` at target center — works on **inner scrollable containers** as well as body (`--delta-y`/`--delta-x` px or `--dy`/`--dx` ticks). |
| `extract` | `extract --ref b9` or `--selector "article"` | Reads visible `innerText` (read-only). |
| `press` | `press --key "Enter"` / `"Escape"` / `"Tab"` / `"Control+a"` | CDP `rawKeyDown` + `keyUp` with modifier bitmasks (`Control`, `Alt`, `Shift`, `Meta`). |

---

## 3. Navigation & Multi-Tab Management

```powershell
agent-eye navigate --url "https://daosi-dev.github.io/agent-eye/" --wait-until load --timeout-ms 10000
agent-eye back
agent-eye forward
agent-eye reload --ignore-cache --wait-until domcontentloaded

# Tab management
agent-eye tabs                                                # list open page tabs (id, index, title, url, active)
agent-eye tabs --new "https://github.com/Daosi-dev/agent-eye" # open tab & switch active tracking
agent-eye tabs --switch 0                                     # switch by 0-based index, target ID, or query
agent-eye tabs --switch "github.com"
agent-eye tabs --close                                        # close active tab (or pass ID/index/query)
```

---

## 4. Downloads, Isolated Browser Contexts & CDP Clipboard (v3.0.0)

### Tracked Downloads (`downloads`)
Pumps CDP download events via `DownloadTracker` (read-only for `list`/`status`/`progress`, mutating for `set_dir`):

```powershell
# List all tracked downloads
agent-eye downloads list

# Inspect a specific download or all progress entries
agent-eye downloads status --guid "<download-guid>"
agent-eye downloads progress --guid "<download-guid>"

# Configure target download directory via CDP (CLI uses --dir; MCP downloads tool uses download_dir)
agent-eye downloads set_dir --dir "C:\Temp\AgentDownloads"
```

### Isolated Browser Contexts (`context`)
Manage incognito-like isolated contexts via `BrowserContextTracker` (`list` is read-only; `create`/`close` are mutating). Note: `context` is exposed via CLI/daemon RPC (not as a separate core MCP tool):

```powershell
# Create an isolated browser context (optional proxy, initial URL, dispose-on-detach)
agent-eye context create --url "https://example.com" --proxy "http://127.0.0.1:8080" --dispose-on-detach

# List active contexts
agent-eye context list

# Close a context by ID
agent-eye context close --context-id "<context-id>"
```

### Browser Clipboard (`cdp_clipboard`)
Read or write clipboard strictly inside the browser context (without clobbering the OS clipboard when supported). Note: `cdp_clipboard` is exposed via CLI/daemon RPC:

```powershell
agent-eye cdp_clipboard get
agent-eye cdp_clipboard set --text "Copied inside browser"
```

> **Audit Redaction:** Both `clipboard` and `cdp_clipboard` payloads are truncated to `256` chars and redacted when stored in `audit_<medium|high>.db`.

---

## 5. Waiting, JavaScript Evaluation & Background Screenshots

```powershell
# Wait for CSS selector, URL substring, or text inside browser page
agent-eye wait --selector ".dashboard-loaded" --timeout-ms 8000
agent-eye wait --url "/settings/profile" --timeout-ms 5000
agent-eye wait --selector "main" --text "Saved successfully" --timeout-ms 5000

# Evaluate JS in active tab (risk: uncertain — requires --approve-tools under --policy strict)
agent-eye eval --expr "document.querySelectorAll('a.repo-link').length"
agent-eye eval --expr "({url: location.href, title: document.title})"

# Background-safe CDP PNG capture (works occluded/minimized/headless)
agent-eye browser_screenshot --out ".\viewport.png"
agent-eye browser_screenshot --out ".\fullpage.png" --full-page
```

---

## 6. Persistent WebSocket Pool & CAPTCHA Safety Gate

- **Pooled Sessions (`CDPSessionPool`)**: Warm Daemon keeps WebSocket connections open per target tab and reconnects automatically if dropped.
- **Anti-Bot / CAPTCHA Guardrail (`HUMAN_HANDOFF_REQUIRED`, exit `2`)**: Checks page title/DOM for verification markers (`cf-turnstile`, `g-recaptcha`, `h-captcha`, `"verify you are human"`, `"just a moment..."`, `"are you a robot"`). On trigger, aborts cleanly with `ok: false`, `error.code: "HUMAN_HANDOFF_REQUIRED"`. **Stop immediately** and ask the user to complete verification manually in the visible browser window.
