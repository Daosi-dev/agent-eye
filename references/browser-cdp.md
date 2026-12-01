# Tier 1 Browser CDP Reference (`agent-eye` / `antigravity-control`)

Tier 1 (`scripts/engines/tier1_browser.py`) communicates directly with Chromium-based browsers (**Chrome**, **Edge**, **Brave**) over persistent, pooled Chrome DevTools Protocol (CDP) WebSockets. All browser actions run **100% in the background** without stealing focus or the physical cursor, typically completing in **10–40ms**.

---

## 1. Connecting to a Browser (Auto-Discovery vs Managed Launch)

### Auto-Discovery Order
When you run any browser command without explicit overrides, Tier 1 discovers CDP endpoints in this order:
1. Explicit `--cdp-url` (supports `http://127.0.0.1:9222`, `127.0.0.1:9222`, `9222`, or direct `ws://.../devtools/page/...`).
2. Explicit `--cdp-port <N>`.
3. `DevToolsActivePort` files in:
   - `%LOCALAPPDATA%\AntigravityControl\BrowserProfile\DevToolsActivePort`
   - `%LOCALAPPDATA%\Google\Chrome\User Data\DevToolsActivePort`
   - `%LOCALAPPDATA%\Microsoft\Edge\User Data\DevToolsActivePort`
   - `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\DevToolsActivePort`
4. Parallel non-blocking TCP probe across ports `9222`, `9229`, `9333` (`40ms` timeout, cached negatively for `2.0s` when no browser exposes CDP so desktop commands pay `<0.03ms`).

### Option A: Launch Managed Automation Profile (Recommended)
Uses a persistent profile under `%LOCALAPPDATA%\AntigravityControl\BrowserProfile` so cookies/logins stay warm across sessions without clobbering your daily browser:

```powershell
agent-eye open_browser --url "https://example.com" --browser auto --port 9222
# Headless mode (background scraping/testing, no window shown):
agent-eye open_browser --url "https://example.com" --headless --port 9222
```

Flags:
- `--url <URL>` (default: `about:blank`)
- `--browser auto|chrome|edge|brave` (default: `auto`)
- `--port <N>` (default: `9222`)
- `--headless` (optional)

### Option B: Connect to an Existing Chrome / Edge / Brave Window
Start your browser with remote debugging enabled, then pass `--cdp-port` (or rely on auto-discovery on `9222`):

```powershell
# Example: launch Edge with debugging on port 9333
msedge.exe --remote-debugging-port=9333 --user-data-dir="$env:LOCALAPPDATA\EdgeDebugProfile"

# Target that browser explicitly from any command:
agent-eye snapshot --mode dom --cdp-port 9333
agent-eye navigate --url "https://github.com" --cdp-url "http://127.0.0.1:9333"
```

> **Smart Tab Filtering**: CDP discovery automatically filters out `devtools://`, `chrome-extension://`, `edge-extension://`, and `chrome-untrusted://` targets so commands always hit real web pages.

---

## 2. Fast `snapshot --mode dom` & `b*` Ref Loop

Always start a browser task with `snapshot --mode dom` (or `snapshot --mode auto`, which automatically picks Tier 1 DOM when the active window is a browser with reachable CDP):

```powershell
agent-eye snapshot --mode dom --max-elements 150 --compact
```

What `snapshot --mode dom` does in a single CDP round-trip (~10–18ms):
- Collects visible, enabled interactive elements (`a[href]`, `button`, `input`, `textarea`, `select`, `summary`, `[contenteditable]`, ARIA interactive roles, focusable `[tabindex]`).
- Pierces **open Shadow DOM** roots and **same-origin `<iframe>`** documents automatically.
- Sorts **in-viewport elements first**, top-to-bottom, left-to-right.
- Caches references `b1..bN` in `DOM_REF_CACHE` (**120s TTL**, auto-invalidated on navigation/reload/tab-close) and binds live DOM pointers on `window.__agyRefs`.

Example response element:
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
| `click` | `click --ref b5` or `click --selector "#submit"` or `click --text "Sign in"` | Dispatches real CDP mouse events at element center (`--button left\|right\|middle`, `--clicks 1\|2`). |
| `double_click` | `double_click --ref b5` | Shorthand for `click --clicks 2`. |
| `right_click` | `right_click --ref b5` | Shorthand for `click --button right`. |
| `fill` | `fill --ref b3 --text "hello" [--no-clear] [--enter]` | **Preferred for web forms.** Uses native `HTMLInputElement`/`HTMLTextAreaElement` value setter + dispatches `input` & `change` events (works cleanly with React, Vue, Angular, Svelte). |
| `type` | `type --ref b3 --text "hello" [--enter]` | Focuses element and inserts text via CDP `Input.insertText` (supports full Unicode/Vietnamese). |
| `select` | `select --ref b7 --value "vn"` or `--label "Vietnam"` | Selects an `<option>` inside a `<select>` and dispatches `input` & `change`. |
| `hover` | `hover --ref b2` or `hover --selector ".menu-trigger"` | Moves virtual CDP pointer (`mouseMoved`) to trigger CSS `:hover` dropdowns/tooltips in background. |
| `scroll` | `scroll --ref b8 --delta-y 400` or `--selector "#feed" --delta-y 400` | Dispatches CDP `mouseWheel` at target element center — works on **inner scrollable containers** as well as the page body. Supports `--delta-y`, `--delta-x` (pixels) or `--dy`, `--dx` (ticks). |
| `extract` | `extract --ref b9` or `extract --selector "article"` | Extracts visible `innerText` from the element (or `body` if omitted). |
| `press` | `press --key "Enter"` / `"Escape"` / `"Tab"` / `"Control+a"` | Dispatches CDP `rawKeyDown` + `keyUp` with modifier bitmasks (`Control`, `Alt`, `Shift`, `Meta`). |

---

## 3. Navigation & Multi-Tab Management

```powershell
# Navigate and wait for page load (or domcontentloaded / none)
agent-eye navigate --url "https://daosi-dev.github.io/agent-eye/" --wait-until load --timeout-ms 10000

# History & reload
agent-eye back
agent-eye forward
agent-eye reload --ignore-cache --wait-until domcontentloaded

# List all open page tabs (returns id, index, title, url, active)
agent-eye tabs

# Open a new tab and switch active tracking to it
agent-eye tabs --new "https://github.com/Daosi-dev/agent-eye"

# Switch active tab by 0-based index, target ID, or title/URL substring
agent-eye tabs --switch 0
agent-eye tabs --switch "github.com"

# Close active tab (omit value) or a specific tab
agent-eye tabs --close
agent-eye tabs --close "example.com"
```

---

## 4. Waiting, JavaScript Evaluation & Background Screenshots

### Waiting for Dynamic SPAs
```powershell
# Wait for CSS selector to appear in DOM
agent-eye wait --selector ".dashboard-loaded" --timeout-ms 8000

# Wait for URL substring change (e.g., after OAuth redirect or SPA route change)
agent-eye wait --url "/settings/profile" --timeout-ms 5000

# Wait for specific text inside the browser page (pass --cdp-port or combine with --selector/--url)
agent-eye wait --selector "main" --text "Saved successfully" --timeout-ms 5000
```

### Evaluating JavaScript (`eval`)
Runs inside the active tab via `Runtime.evaluate` with `awaitPromise: true` and `returnByValue: true`:

```powershell
agent-eye eval --expr "document.querySelectorAll('a.repo-link').length"
agent-eye eval --expr "({url: location.href, title: document.title})"
```

### Background Browser Screenshots (`browser_screenshot`)
Uses CDP `Page.captureScreenshot` — captures crisp PNGs even when Chrome/Edge is minimized/occluded behind other windows or running headless:

```powershell
# Viewport screenshot
agent-eye browser_screenshot --out ".\viewport.png"

# Full scrollable page screenshot
agent-eye browser_screenshot --out ".\fullpage.png" --full-page
```

---

## 5. Persistent WebSocket Pool & CAPTCHA Safety Gate

- **Pooled Sessions (`CDPSessionPool`)**: The Warm Daemon keeps WebSocket connections open per target tab and automatically reconnects if a socket drops. Pooled clicks run in **17–38ms** vs **~153ms** for fresh handshakes.
- **Anti-Bot / CAPTCHA Guardrail (`HUMAN_HANDOFF_REQUIRED`)**: Every browser command checks page title/DOM for verification markers (`cf-turnstile`, `g-recaptcha`, `h-captcha`, `"verify you are human"`, `"just a moment..."`, `"are you a robot"`). If triggered, the command aborts cleanly with `code: "HUMAN_HANDOFF_REQUIRED"`. **Stop immediately** and ask the user to complete verification manually in the visible browser window.
