# Desktop UIA, WinRT OCR, Vision & Tray Reference (Tiers 2–4)

Use this reference when automating **native Windows desktop applications** (Win32, WinForms, WPF, WinUI, Electron), **Open/Save file dialogs (`#32770`)**, **custom-rendered canvas/creative software** (CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Photoshop, games), or managing the **Debug HUD** and **System Tray companion**.

---

## 1. Tier 2: Fast `CUIAutomation8` Tree Snapshots & `e*` Refs

`scripts/engines/tier2_uia.py` uses modern `CLSID_CUIAutomation8` (`IUIAutomation2`, `TransactionTimeout=1200ms`, `ConnectionTimeout=500ms`) with `IUIAutomationCacheRequest` and bounded breadth-first search (`FindAllBuildCache(TreeScope_Children)`), skipping offscreen elements, zero-area nodes, and non-container leaves.

### Capture & Act Loop
```powershell
# Auto mode picks UIA tree for DESKTOP_APP / FILE_DIALOG (falls back to Vision if <3 elements)
agent-eye snapshot --mode auto --window "Notepad" --compact

# Explicit UIA tree with custom budget
agent-eye snapshot --mode tree --window "Settings" --max-elements 120 --max-depth 8
```

Response properties to watch:
- `elements`: list of `{ref, name, control_type, automation_id, bounds, center_phys, norm_xy, monitor, value?}` with refs `e1..eN`.
- `partial` / `truncated`: If a very dense window approaches its cooperative time/node budget, Tier 2 returns **`ok: true, partial: true, truncated: true`** with all valid elements collected so far instead of timing out!
- `UIA_REF_CACHE`: stores `e1..eN` (120s TTL) with live COM pointers + physical coordinates (`<0.03ms` lookup).

### Using `e*` Refs
```powershell
agent-eye click --ref e4                  # Semantic Invoke/Toggle/SelectionItem (background) -> falls back to cached bounds click
agent-eye double_click --ref e4
agent-eye right_click --ref e4
agent-eye type --ref e7 --text "Hello" --enter
agent-eye fill --ref e7 --text "Replacement text" --enter   # Clicks ref, Ctrl+A + Backspace, Atomic Clipboard paste
agent-eye hover --ref e4
agent-eye scroll --ref e9 --dy -5
```

### Direct Text Click (`click --text`)
```powershell
agent-eye click --text "Save" --title "Notepad"
```
Uses `CreatePropertyConditionEx(..., IgnoreCase)` + cached BFS fallback (`~10ms` on native WinForms). If the control exposes no semantic Invoke pattern (`UIA_NO_PATTERN_HAS_BOUNDS`), the router automatically clicks its physical center via Tier 3.

---

## 2. Tier 2: `#32770` Open / Save File Dialog Fast-Path

When the target window class is `#32770` (standard Windows Open, Save As, Browse File dialogs):
- `type --text "C:\Exports\final_cut.mp4" --enter` automatically enters the `#32770` fast-path.
- Locates the filename `Edit` control inside `ComboBoxEx32 -> ComboBox -> Edit` (control IDs `1148` / `1152`) via 64-bit-safe `GetDlgItem`, injects the full path with `WM_SETTEXT`, and submits with `BM_CLICK` on `IDOK` (`1`) — 100% immune to IME interference.

---

## 3. Tier 2.5: Persistent Warm WinRT OCR (`Windows.Media.Ocr`)

For custom-rendered GPU/canvas apps (`CapCut`, `JianYing`, `Godot`, `Blender`, `OBS`, `Unity`, `Unreal`, `Photoshop`, `Premiere`, `After Effects`, games), the router classifies the process as `CANVAS_APP` and routes directly to **Tier 2.5 WinRT OCR** (skipping empty UIA trees). For unknown apps that miss UIA twice consecutively, `RouteCache` auto-promotes them to Tier 2.5 for 60 seconds.

- Pre-warmed asynchronously by `bridge_daemon` on startup (eliminating cold PowerShell/WinRT startup latency).
- Diacritic-insensitive matching (e.g., `"Xuat"` matches `"Xuất"`).

```powershell
# Locate text via WinRT OCR (~50ms warm) and click its center
agent-eye click --text "Export" --title "CapCut"

# Extract all OCR lines from monitor, window, or an existing image file
agent-eye extract --ocr --monitor 0
agent-eye extract --ocr --title "CapCut"
agent-eye extract --ocr --image "C:\captures\frame.png"
```

> **Zero-Extra-Turn Miss Recovery**: When `click --text` returns `OCR_TEXT_NOT_FOUND`, it automatically captures a gridded Vision screenshot and includes `"fallback_snapshot_path"` in the JSON response (disable with `--no-snapshot-on-fail`). Inspect that image directly and click with `--x --y`.

---

## 4. Tier 3: Outer-Ruler `1000x1000` Vision & 3-Phase Bezier Drag

### Vision Snapshots
```powershell
agent-eye snapshot --mode vision --monitor 0
agent-eye snapshot --mode vision --window "Blender"
agent-eye snapshot --mode vision --monitor 1 --save-raw --out ".\screen.png"
```
- **Outer-Ruler Border (`28px`)**: Coordinate labels (`0..1000`) are drawn *outside* the screenshot margin with subtle sparse hairlines so UI icons and labels are never obscured.
- **Fast Encoding**: Default skips writing a duplicate raw PNG (pass `--save-raw` only when needed), uses fast PNG `compress_level=1` (~57ms on 1366×768, ~68ms on 1920×1080), and automatically prunes `%LOCALAPPDATA%\AntigravityControl\snapshots\` to the 30 newest files.
- **Coordinate System**: `--x` and `--y` are normalized `0..1000` across the selected `--monitor` (`0` = primary). Per-Monitor DPI v2 mapping (`scripts/display_mapper.py`) converts accurately across mixed-DPI displays (e.g., 150% laptop + 100% 4K monitor).

### Click Modes (`turbo` vs `--human`)
```powershell
# Default turbo mode: instant click + restores original user cursor position
agent-eye click --x 512 --y 340 --monitor 0

# Keep cursor at target after clicking
agent-eye click --x 512 --y 340 --no-restore-cursor

# Human-like minimum-jerk Bezier curve + Fitts's Law timing
agent-eye click --x 512 --y 340 --human
```

### 3-Phase Bezier Drag + NCC Verification & Micro-Correction
Ideal for video timelines (CapCut/Premiere), audio faders, sliders, node graphs (Blender/Godot), and canvas handles:

```powershell
agent-eye drag --x1 180 --y1 500 --x2 640 --y2 500 --monitor 0
# Optional flags: --turbo (faster stroke), --human (default smooth curve), --no-verify (skip NCC check)
```
How it works:
1. **Capture**: Grabs a grayscale template patch around the drag handle at `(x1, y1)`.
2. **Execute**: Performs a single-stroke Bezier/Fitts drag to `(x2, y2)` with pre-release settle dwell (yielding immediately if physical user mouse movement or `Ctrl+Alt+Esc` occurs).
3. **Verify & Micro-Correct**: Runs vectorized Normalized Cross-Correlation (NCC) around `(x2, y2)`. If the handle drifted by `>4px`, automatically applies a precision micro-drag correction and outputs `verify_crop_path`, `ncc_score`, `error_px`, and `micro_corrected`.

---

## 5. Tier 4: Vietnamese/Unicode Typing, Hotkeys & Window Lifecycle

### Atomic UTF-16LE Clipboard Paste (Default)
```powershell
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter
```
Saves the user's current clipboard, writes UTF-16LE text, focuses target window via `AttachThreadInput`, sends `Ctrl+V` hardware scan codes, and restores the prior clipboard atomically — 100% immune to UniKey/EVKey/IME mangling.
- Pass `--no-clipboard` or `--human` to type via `KEYEVENTF_UNICODE` keystrokes instead.

### Hotkeys & Safety Blocks
```powershell
agent-eye hotkey --keys "ctrl+s" --title "Notepad"
agent-eye press --key "Escape"
```
Destructive system shortcuts (`alt+f4`, `ctrl+alt+del`, `win+l`, etc.) return `BLOCKED_SHORTCUT` unless explicitly confirmed with `--force`.

### Window & Clipboard Lifecycle
```powershell
agent-eye windows --title "Code" --process "Code.exe"
agent-eye launch --target "notepad.exe" --args "notes.txt" --wait-title "Notepad" --timeout-ms 4000
agent-eye focus --title "Notepad"        # or --hwnd 123456
agent-eye close --title "Notepad"        # refuses protected OS/shell processes (PROTECTED_PROCESS)
agent-eye wait --window "Export Complete" --timeout-ms 10000
agent-eye clipboard get
agent-eye clipboard set --text "Copied text"
agent-eye clipboard clear
```

---

## 6. Visual Debug HUD & Native Win32 System Tray Companion

### Click-Through Debug HUD (`overlay_hud.py`)
- Consumes **0% GPU/CPU when off** (daemon checks `hud.json` via lightweight `mtime` cache).
- Toggle anytime with `Ctrl+Alt+H`, CLI, or System Tray:
  ```powershell
  agent-eye hud on       # start transparent click-through telemetry overlay
  agent-eye hud demo     # render sample Bezier path + click ring
  agent-eye hud status
  agent-eye hud off
  ```
- Or pass `--debug` on any single command to auto-launch and display that step's tier badge & target markers.

### Native Win32 System Tray Companion (`tray_icon.py`)
Pure Win32 `ctypes` (`Shell_NotifyIconW`, `~0%` idle CPU, zero polling, `TaskbarCreated` auto-recovery, integrity-scoped `tray_<medium|high>.json`):

```powershell
agent-eye tray start
agent-eye tray status
agent-eye tray stop
# Or run directly without a console window:
.\.venv\Scripts\pythonw.exe -m scripts.tray_icon
```

Right-click menu features:
- Live status header (`Agent-Eye v2.2 · Daemon: Online|Offline (Medium|High)` + port in tooltip)
- **Toggle Debug HUD (`Ctrl+Alt+H`)**
- **Run Health Check (Doctor)** (displays native Windows `NIF_INFO` balloon notification)
- **Restart Warm Daemon** / **Stop Warm Daemon**
- **Open GitHub Repository** / **Exit Tray**
