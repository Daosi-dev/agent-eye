# Desktop UIA, OCR, Vision, Managed Terminal & Tray Reference (Tiers 2–5)

Covers native Windows apps, `#32770` dialogs, canvas/GPU apps (CapCut, Godot, Blender, OBS, Unity, Unreal, games), Tier 5 managed shell/file ops, Debug HUD, and System Tray. All commands emit the strict v3.0.0 envelope (`0` ok, `1` error, `2` human/UAC/policy/interrupt, `3` stale/uncertain).

## 1. Tier 2: Fast `CUIAutomation8` Tree, `process_generation` & `uia_action`

`scripts/engines/tier2_uia.py` (facade → `scripts/engines/uia/`) uses `CLSID_CUIAutomation8` (`IUIAutomation2`, `TransactionTimeout=1200ms`, `ConnectionTimeout=500ms`) with `IUIAutomationCacheRequest` and bounded BFS (`FindAllBuildCache(TreeScope_Children)`), skipping offscreen/zero-area nodes.

```powershell
agent-eye snapshot --mode auto --window "Notepad" --compact
agent-eye snapshot --mode tree --window "Settings" --max-elements 120 --max-depth 8
```

Key `data` fields: `elements` (`e1..eN` in `UIA_REF_CACHE`, `120s` TTL) · `state_id` (`st_uia_...`) · `process_generation` (64-char SHA-256 of `HWND + GetProcessTimes FILETIME + UIA RuntimeId`; mismatch → `PROCESS_GENERATION_MISMATCH`, exit `3`) · `partial` / `truncated` (budget-safe partial results instead of timeout).

### Pattern-Authorized `uia_action`
CLI uses `--op`; MCP `uia_action` uses `operation`. Re-verifies `process_generation` and live pattern authority:

```powershell
agent-eye uia_action --ref e4 --op invoke
agent-eye uia_action --ref e7 --op set_text --value "Xin chào!"
agent-eye uia_action --ref e9 --op set_value --value "75"
agent-eye uia_action --ref e11 --op focus    # checks live IsEnabled && IsKeyboardFocusable before SetFocus
```

Supported ops: `invoke`, `press`, `toggle`, `select`, `expand`, `collapse`, `set_text`, `set_value`, `increment`, `decrement`, `scroll_up`, `scroll_down`, `scroll_left`, `scroll_right`, `focus`.

```powershell
# General e* actions & direct text clicks (pass --state-id to pin snapshot)
agent-eye click --ref e4; agent-eye double_click --ref e4; agent-eye right_click --ref e4
agent-eye type --ref e7 --text "Hello" --enter; agent-eye fill --ref e7 --text "New" --enter
agent-eye hover --ref e4; agent-eye scroll --ref e9 --dy -5; agent-eye click --text "Save" --title "Notepad"
```

## 2. `#32770` Open / Save Dialog Fast-Path

On standard `#32770` dialogs, `type --text "C:\Exports\final_cut.mp4" --enter` locates `ComboBoxEx32 → ComboBox → Edit` (IDs `1148`/`1152`) via 64-bit-safe `GetDlgItem`, injects the path with `WM_SETTEXT`, and clicks `IDOK` (`1`) via `BM_CLICK` — immune to IME issues.

## 3. Tier 2.5: Warm WinRT OCR (`Windows.Media.Ocr`)

Canvas/GPU apps (`CANVAS_APP`) route straight to pre-warmed WinRT OCR (`~50ms` baseline, diacritic-insensitive: `"Xuat"` matches `"Xuất"`). Unknown apps missing UIA twice auto-promote for `60s` via `RouteCache`.

```powershell
agent-eye click --text "Export" --title "CapCut"
agent-eye extract --ocr --monitor 0        # or --title "CapCut" | --image "C:\captures\frame.png"
```

On `OCR_TEXT_NOT_FOUND`, `data.fallback_snapshot_path` is returned automatically (disable with `--no-snapshot-on-fail`).

## 4. Tier 3: Outer-Ruler `1000x1000` Vision, `--include-cursor` & DWM Bounds

```powershell
agent-eye snapshot --mode vision --monitor 0 --include-cursor          # real cursor + data.cursor metadata
agent-eye snapshot --mode vision --window "Blender"                    # DWMWA_EXTENDED_FRAME_BOUNDS
agent-eye snapshot --mode vision --monitor 1 --save-raw --out ".\screen.png"
```

- **Outer-Ruler (`28px`):** `0..1000` coordinates sit outside the frame so UI icons stay unobstructed.
- **`screen_hash`:** Computed on raw pixels **before** cursor composition; later raw `click --x --y` or `drag` emits a non-blocking `SCREEN_CHANGED` warning if pixels drifted.
- **DWM Bounds & Pruning:** Queries `DWMWA_EXTENDED_FRAME_BOUNDS` (attr `9`, fallback `GetWindowRect`), saves fast PNG (`compress_level=1`), and prunes `snapshots\` to 30 newest files.

```powershell
agent-eye click --x 512 --y 340 --monitor 0                  # turbo (restores cursor); --no-restore-cursor | --human
agent-eye drag --x1 180 --y1 500 --x2 640 --y2 500 --monitor 0   # --turbo | --human | --no-verify
```

3-phase drag: (1) handle template capture → (2) Bezier/Fitts stroke (yields on mouse move / `Ctrl+Alt+Esc`) → (3) NCC verify + micro-drag correction if drift `>4px` (`verify_crop_path`, `ncc_score`, `error_px`, `micro_corrected`).

## 5. Tier 4: `HeldInputLedger`, Unicode Paste & Window Lifecycle

- **`HeldInputLedger`:** Tracks held keys/scan codes and mouse buttons (`left`/`right`/`middle`/`x1`/`x2`) per request; releases **LIFO** via `SendInput` on cancel, error, `USER_INTERRUPT`, or shutdown.
- **Atomic UTF-16LE Clipboard Paste:** Saves clipboard → writes UTF-16LE → focuses via `AttachThreadInput` → sends `Ctrl+V` scan codes → restores clipboard (UniKey/EVKey-safe). Use `--no-clipboard` or `--human` for `KEYEVENTF_UNICODE`.
- **Safety:** Destructive combos (`alt+f4`, `ctrl+alt+del`, `win+l`, etc.) return `BLOCKED_SHORTCUT` unless `--force`. `close` blocks OS-critical processes (`PROTECTED_PROCESS`).

```powershell
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter
agent-eye hotkey --keys "ctrl+s" --title "Notepad"; agent-eye press --key "Escape"
agent-eye windows --title "Code" --process "Code.exe"
agent-eye launch --target "notepad.exe" --args "notes.txt" --wait-title "Notepad" --timeout-ms 4000
agent-eye focus --title "Notepad"     # or --hwnd 123456
agent-eye close --title "Notepad"; agent-eye wait --window "Export Complete" --timeout-ms 10000
agent-eye clipboard get               # get | set --text "..." | clear
```

## 6. Tier 5: Managed Terminal & Safe File Ops (`scripts/engines/terminal/`)

Facade: `scripts/engines/tier5_terminal.py`. Terminal ops cap capture at `2_000_000` bytes (`200` max ops), use Windows Job Object / process-tree kill on cancel, and page output (`offset`/`limit`, default `6000`).

```powershell
agent-eye terminal_run --command "python --version" --cwd "." --timeout-s 30
agent-eye terminal_run --command "pytest -v" --shell --background       # -> data.operation_id
agent-eye op_status --operation-id "<op_id>" --offset 0 --limit 6000    # read-only (or --action status)
agent-eye op_list                                                       # read-only (or --action list)
agent-eye op_cancel --operation-id "<op_id>"                            # tree kill (or --action cancel)
```

File ops reject null bytes, path traversal (`PATH_TRAVERSAL_BLOCKED`), and symlinks (`SYMLINK_BLOCKED`). Existing targets fail with `FILE_EXISTS_OVERWRITE_REQUIRED` unless `--overwrite` (plus `--approve-tools` under `strict`). In MCP, all 5 are grouped under `file_ops` (`action: read|write|copy|move|list`).

```powershell
agent-eye file_read --path "src/app.py" --base-dir "." --offset 0 --limit 65536
agent-eye file_write --path "out/report.md" --content "# Report" --mkdirs   # or --content-file --overwrite
agent-eye file_copy --src "a.txt" --dst "b.txt" --base-dir "." --overwrite
agent-eye file_move --src "b.txt" --dst "archive/b.txt" --base-dir "." --overwrite
agent-eye file_list --path "." --base-dir "." --max-entries 200
```

## 7. Debug HUD & Native Win32 System Tray

- **Debug HUD (`scripts/overlay_hud.py`):** Click-through overlay, 0% GPU/CPU when off. Toggle with `Ctrl+Alt+H`, `agent-eye hud on|off|status|demo`, or `--debug`.
- **System Tray (`scripts/tray_icon.py`):** Pure `ctypes` `Shell_NotifyIconW`, ~0% idle CPU, `TaskbarCreated` recovery, integrity-scoped `tray_<medium|high>.json` (`agent-eye tray start|stop|status` or `pythonw.exe -m scripts.tray_icon`). Menu: live status/port, HUD toggle, Doctor `NIF_INFO` balloon, Restart/Stop daemon, GitHub link, Exit.
