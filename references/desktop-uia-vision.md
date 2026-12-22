# Desktop UIA, OCR, Vision, Managed Terminal & Tray Reference (Tiers 2–5)

Use this reference for **native Windows desktop apps** (Win32, WinForms, WPF, WinUI, Electron), **Open/Save dialogs (`#32770`)**, **canvas/creative software** (CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Photoshop, games), **managed shell commands & safe file operations** (Tier 5), and the **Debug HUD / System Tray companion**.

> **v3.0.0 Envelope:** Every command emits `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}` (or strict error envelope). Exit codes: `0` ok, `1` error, `2` human/UAC/policy/interrupt, `3` stale/uncertain.

---

## 1. Tier 2: Fast `CUIAutomation8` Tree Snapshots, `process_generation` & `uia_action`

`scripts/engines/tier2_uia.py` uses `CLSID_CUIAutomation8` (`IUIAutomation2`, `TransactionTimeout=1200ms`, `ConnectionTimeout=500ms`) with `IUIAutomationCacheRequest` and bounded BFS (`FindAllBuildCache(TreeScope_Children)`), skipping offscreen/zero-area nodes and non-container leaves.

### Capture & Act Loop
```powershell
agent-eye snapshot --mode auto --window "Notepad" --compact
agent-eye snapshot --mode tree --window "Settings" --max-elements 120 --max-depth 8
```

Key `data` fields:
- `elements`: `{ref, name, control_type, automation_id, bounds, center_phys, norm_xy, monitor, value?}` (`e1..eN`).
- `state_id`: Snapshot token (`st_uia_...`, `120s` TTL) bound to every emitted `e*` ref.
- `process_generation`: Bounded 64-char SHA-256 of **`HWND + GetProcessTimes FILETIME + UIA RuntimeId`**. Prevents recycled-HWND or restarted-process actions (mismatch fails closed with **`PROCESS_GENERATION_MISMATCH`**, exit `3`).
- `partial` / `truncated`: Dense windows approaching cooperative budget return `ok: true, partial: true, truncated: true` rather than timing out.
- `UIA_REF_CACHE`: Stores `e1..eN` (`120s` TTL) with live COM pointers + physical coordinates.

### Pattern-Authorized `uia_action` (v3.0.0)
Execute explicit semantic Windows UIAutomation control patterns with `process_generation` and live property verification:

```powershell
# CLI flag is --op (MCP tool `uia_action` parameter is `operation`)
agent-eye uia_action --ref e4 --op invoke
agent-eye uia_action --ref e7 --op set_text --value "Xin chào!"
agent-eye uia_action --ref e9 --op set_value --value "75"
agent-eye uia_action --ref e11 --op focus
```

Supported operations (`_SUPPORTED_PATTERN_OPS`):
- **Action / Toggle / Selection:** `invoke`, `press`, `toggle`, `select`, `expand`, `collapse`
- **Value / Range:** `set_text`, `set_value`, `increment`, `decrement`
- **Scroll:** `scroll_up`, `scroll_down`, `scroll_left`, `scroll_right`
- **Focus:** `focus` — re-reads **live `IsEnabled && IsKeyboardFocusable`** immediately before calling `SetFocus` (refuses disabled/non-focusable controls safely).

### General `e*` Ref & Direct Text Clicks
```powershell
agent-eye click --ref e4                   # semantic Invoke/Toggle/Selection -> cached bounds fallback
agent-eye double_click --ref e4
agent-eye right_click --ref e4
agent-eye type --ref e7 --text "Hello" --enter
agent-eye fill --ref e7 --text "Replacement" --enter
agent-eye hover --ref e4
agent-eye scroll --ref e9 --dy -5
agent-eye click --text "Save" --title "Notepad"
```

Pass `--state-id st_uia_...` to enforce an explicit snapshot anchor; `--ref` calls already auto-verify their bound state.

---

## 2. Tier 2: `#32770` Open / Save File Dialog Fast-Path

When target window class is `#32770` (standard Open, Save As, Browse File dialogs):
- `type --text "C:\Exports\final_cut.mp4" --enter` enters the `#32770` fast-path.
- Finds `ComboBoxEx32 -> ComboBox -> Edit` (IDs `1148` / `1152`) via 64-bit-safe `GetDlgItem`, injects path with `WM_SETTEXT`, and submits with `BM_CLICK` on `IDOK` (`1`) — immune to IME interference.

---

## 3. Tier 2.5: Persistent Warm WinRT OCR (`Windows.Media.Ocr`)

For GPU/canvas apps (`CapCut`, `JianYing`, `Godot`, `Blender`, `OBS`, `Unity`, `Unreal`, `Photoshop`, `Premiere`, `After Effects`, games), the router classifies the process as `CANVAS_APP` and routes directly to **Tier 2.5 WinRT OCR**. Unknown apps that miss UIA twice auto-promote to Tier 2.5 for 60s via `RouteCache`.

- Pre-warmed asynchronously by `bridge_daemon` (`~50ms` measured Windows baseline).
- Diacritic-insensitive matching (`"Xuat"` matches `"Xuất"`).

```powershell
agent-eye click --text "Export" --title "CapCut"
agent-eye extract --ocr --monitor 0
agent-eye extract --ocr --title "CapCut"
agent-eye extract --ocr --image "C:\captures\frame.png"
```

On `OCR_TEXT_NOT_FOUND`, the response includes `data.fallback_snapshot_path` (disable with `--no-snapshot-on-fail`) so you can inspect and click via Vision coordinates with zero extra turn.

---

## 4. Tier 3: Outer-Ruler `1000x1000` Vision, `--include-cursor`, `screen_hash` & DWM Bounds

```powershell
agent-eye snapshot --mode vision --monitor 0
agent-eye snapshot --mode vision --monitor 0 --include-cursor          # composites real cursor onto PNG
agent-eye snapshot --mode vision --window "Blender"                   # uses DWMWA_EXTENDED_FRAME_BOUNDS
agent-eye snapshot --mode vision --monitor 1 --save-raw --out ".\screen.png"
```

- **Outer-Ruler Border (`28px`)**: Labels (`0..1000`) live *outside* the screenshot margin so UI icons remain unobstructed.
- **`--include-cursor` (v3.0.0)**: Composites the live OS cursor shape/hotspot onto the captured image and returns cursor metadata in `data.cursor`.
- **`screen_hash` (v3.0.0)**: Computed on raw pixels **before** cursor composition so cursor movement alone never triggers false drift. Subsequent raw coordinate `click --x --y` or `drag` emits a **non-blocking `SCREEN_CHANGED` warning** in `warnings[]` if the current screen hash changed.
- **DWM Extended-Frame Bounds**: Window captures and metadata query `DWMWA_EXTENDED_FRAME_BOUNDS` (attribute `9`, falling back to `GetWindowRect`) to exclude Windows 10/11 invisible drop-shadow margins.
- **Fast PNG & Pruning**: Uses `compress_level=1`, skips duplicate raw PNG unless `--save-raw`, prunes `%LOCALAPPDATA%\AntigravityControl\snapshots\` to 30 newest files.

### Click & 3-Phase Verified Bezier Drag
```powershell
agent-eye click --x 512 --y 340 --monitor 0                  # default turbo (restores cursor)
agent-eye click --x 512 --y 340 --no-restore-cursor          # leave cursor on target
agent-eye click --x 512 --y 340 --human                      # Bezier / Fitts kinematics
agent-eye drag --x1 180 --y1 500 --x2 640 --y2 500 --monitor 0   # --turbo | --human | --no-verify
```

Drag phases: (1) grayscale handle template capture, (2) single-stroke Bezier/Fitts drag yielding on physical mouse move or `Ctrl+Alt+Esc`, (3) vectorized NCC verification with automatic micro-drag correction if drift `>4px` (`verify_crop_path`, `ncc_score`, `error_px`, `micro_corrected`).

---

## 5. Tier 4: Low-Level Input, `HeldInputLedger`, Unicode Paste & Window Lifecycle

- **`HeldInputLedger` (v3.0.0)**: Tracks held virtual keys, scan codes, and mouse buttons (`left`, `right`, `middle`, `x1`, `x2`) per request ID. Guarantees **LIFO auto-release** via Win32 `SendInput` keyup/mouseup on cancel, error, `USER_INTERRUPT`, or daemon shutdown.
- **Atomic UTF-16LE Clipboard Paste**: Saves clipboard, writes UTF-16LE text, focuses via `AttachThreadInput`, sends `Ctrl+V` hardware scan codes, and restores clipboard — immune to UniKey/EVKey double-accent bugs. Pass `--no-clipboard` or `--human` for `KEYEVENTF_UNICODE` keystrokes.
- **Hotkeys & Safety Blocks**: Destructive combos (`alt+f4`, `ctrl+alt+del`, `win+l`, etc.) return `BLOCKED_SHORTCUT` unless `--force`.

```powershell
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter
agent-eye hotkey --keys "ctrl+s" --title "Notepad"
agent-eye press --key "Escape"
agent-eye windows --title "Code" --process "Code.exe"
agent-eye launch --target "notepad.exe" --args "notes.txt" --wait-title "Notepad" --timeout-ms 4000
agent-eye focus --title "Notepad"                            # or --hwnd 123456
agent-eye close --title "Notepad"                            # blocks protected OS processes (PROTECTED_PROCESS)
agent-eye wait --window "Export Complete" --timeout-ms 10000
agent-eye clipboard get                                      # get | set --text "..." | clear
```

---

## 6. Tier 5: Managed Terminal & Safe File Operations (`tier5_terminal.py`, v3.0.0)

### Managed Terminal (`terminal_run`, `op_status`, `op_list`, `op_cancel`)
Runs commands with bounded output capture (`DEFAULT_MAX_OUTPUT_BYTES = 2_000_000`, `DEFAULT_MAX_OPERATIONS = 200`), optional Windows Job Object / process-tree cancellation, and paged output inspection (`offset`/`limit`, default `6000`):

```powershell
# Synchronous run (risk: mutating; pass --approve-tools under --policy strict)
agent-eye terminal_run --command "python --version" --cwd "." --timeout-s 30

# Background run -> returns data.operation_id
agent-eye terminal_run --command "pytest -v" --shell --background
agent-eye op_status --operation-id "<op_id>" --offset 0 --limit 6000   # read-only
agent-eye op_list                                                      # read-only
agent-eye op_cancel --operation-id "<op_id>"                           # kills full process tree

# Equivalent --action form on terminal_run:
agent-eye terminal_run --action status --operation-id "<op_id>"
agent-eye terminal_run --action list
agent-eye terminal_run --action cancel --operation-id "<op_id>"
```

### Safe File Operations (`file_read`, `file_write`, `file_copy`, `file_move`, `file_list`)
Every file op rejects null bytes, path traversal (`PATH_TRAVERSAL_BLOCKED`), and symlinks (`SYMLINK_BLOCKED`). Writes/copies/moves **refuse to overwrite existing files** (`FILE_EXISTS_OVERWRITE_REQUIRED`) unless `--overwrite` is explicitly passed (and under `--policy strict`, overwrites also require `--approve-tools`):

```powershell
# Read (read-only, paged; default limit 65536, engine max 1_000_000)
agent-eye file_read --path "src/app.py" --base-dir "." --offset 0 --limit 65536

# Atomic write (from --content or --content-file)
agent-eye file_write --path "out/report.md" --content "# Report" --mkdirs
agent-eye file_write --path "out/report.md" --content-file ".\draft.md" --overwrite

# Copy / Move / List
agent-eye file_copy --src "a.txt" --dst "b.txt" --base-dir "." --overwrite
agent-eye file_move --src "b.txt" --dst "archive/b.txt" --base-dir "." --overwrite
agent-eye file_list --path "." --base-dir "." --max-entries 200
```

> **MCP tool:** Inside `agent-eye mcp`, all 5 file actions are grouped under the single `file_ops` tool (`action: read|write|copy|move|list`).

---

## 7. Visual Debug HUD & Native Win32 System Tray Companion

- **Debug HUD (`overlay_hud.py`)**: Click-through overlay consuming **0% GPU/CPU when off**. Toggle with `Ctrl+Alt+H`, `agent-eye hud on|off|status|demo`, or `--debug` on any command.
- **Native Win32 System Tray (`tray_icon.py`)**: Pure `ctypes` `Shell_NotifyIconW`, `~0%` idle CPU, `TaskbarCreated` auto-recovery, integrity-scoped `tray_<medium|high>.json`:
  ```powershell
  agent-eye tray start   # start | stop | status (or: pythonw.exe -m scripts.tray_icon)
  ```
  Right-click menu: live daemon status + port, **Toggle Debug HUD (`Ctrl+Alt+H`)**, **Run Health Check (Doctor)** balloon (`NIF_INFO`), **Restart / Stop Warm Daemon**, **Open GitHub Repository**, **Exit Tray**.
