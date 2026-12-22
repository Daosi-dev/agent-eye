<div align="center">

![Agent-Eye — antigravity-human-control Skill Điều Khiển Windows & Trình Duyệt Lai 5 Tầng](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Phiên bản 3.0.0](https://img.shields.io/badge/Version-3.0.0-D4451A.svg)](pyproject.toml)
[![Nền tảng: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![Giấy phép: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![Chào đón PR](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

[English (README.md)](README.md) · **Tiếng Việt** · [Xem Phim 60fps](https://daosi-dev.github.io/agent-eye/) · [Đặc tả Skill AI](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v3.0.0**) là **skill điều khiển máy tính Windows (Computer Use), ứng dụng desktop, trình duyệt Chromium, terminal quản lý tiến trình và MCP server tích hợp sẵn** dành cho **Antigravity**, **Claude Code**, **Codex CLI** và **Gemini CLI**.

Xây dựng trên nền **Warm Daemon chạy nền (`<7 ms` IPC baseline)** cùng **Bộ định tuyến thông minh 5 tầng + Tầng 5 quản lý terminal & tệp an toàn**, phiên bản **v3.0.0** nâng cấp toàn diện theo kiến trúc NOCA: **JSON envelope chặt chẽ & mã thoát `0/1/2/3`**, **cổng chính sách fail-closed (`--policy auto|strict` + `--approve-tools`)**, **idempotency SQLite**, **kiểm tra độ tươi `state_id` / `process_generation` / `nav_generation` / `screen_hash`**, **tự động nhả phím/chuột LIFO (`HeldInputLedger`)**, **hành động UIA ủy quyền pattern (`uia_action`)**, **CDP `downloads` / `context` / `cdp_clipboard`**, **Vision `--include-cursor` & viền DWM**, **nhật ký kiểm toán SQLite & nén ngữ cảnh cục bộ**, và **MCP server thuần stdlib (`--mode full` / `--mode lazy`)**.

---

## Phim Giới Thiệu (1080p 60fps Âm Thanh Stereo — Phát Trực Tiếp)

https://github.com/user-attachments/assets/2706e7e9-fea5-468a-abdd-3c417a5b6ad9

> **▶ [Mở Trình Phát Toàn Màn Hình Kèm Mục Lục Chương](https://daosi-dev.github.io/agent-eye/)** — phim giới thiệu 32 giây 1080p 60fps âm thanh Stereo 48kHz dựng nguyên bản bằng Google Skia C++ & SciPy DSP trong [`motion_studio/`](motion_studio/).
>
> <details>
> <summary>Bản xem trước WebP động không tiếng (dành cho trình xem Markdown offline / IDE)</summary>
>
> ![Xem trước Phim Giới Thiệu 60fps của Agent-Eye](media/agent-eye-preview.webp)
>
> </details>

---

## Số Liệu Baseline Thực Tế Trên Windows (Đo Trực Tiếp v2.1 → v2.2)

Toàn bộ số liệu dưới đây là **telemetry baseline đo thực tế trên Windows** (Python 3.12, trung vị thời gian thực thi), so sánh bản v2.1 với bản tối ưu v2.2. *(Chưa công bố benchmark Windows giả lập cho v3.0.0 cho tới khi đo trực tiếp trên phần cứng Windows.)*

| Tác vụ / Benchmark | Bản cũ v2.1 | Đo thực tế v2.2 (Baseline Windows) | Mức tăng tốc / Kết quả |
| :--- | ---: | ---: | :--- |
| **Chụp cây UIA trên app dày đặc** *(WinForms, 100+ control)* | `15,621 ms` *(100% `UIA_TIMEOUT`)* | **`507 ms`** | **Nhanh hơn ~30×**, 0 timeout (trả phần tử từng phần an toàn) |
| **Chụp cấu trúc Chrome (UIA / DOM)** | `529.5 ms` *(UIA cũ)* | **`144 ms`** *(UIA đệm)* · **`10.5–17.9 ms`** *(CDP DOM)* | **Nhanh hơn 3.7× UIA** · **30–50×** qua `snapshot --mode dom` |
| **Click trình duyệt qua Raw CDP** | `152.8 ms` *(mở WS mới)* | **`16.9–38 ms`** *(WS pool tái sử dụng)* | **Nhanh hơn 4–9×**, chạy ngầm 100% |
| **Dò cổng CDP đang đóng** *(`doctor` / app desktop)* | `113.5 ms` | **`44.2 ms`** lần đầu · **`0.03 ms`** cache | **Nhanh hơn >3,700×** khi ấm (negative cache 2 giây) |
| **Xử lý ảnh Vision 1080p CPU** *(Thước viền + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **Nhanh hơn 4.29×** (LRU ruler + PNG mức 1 + tự dọn ảnh cũ) |
| **Độ trễ IPC Warm Daemon** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** trung vị *(`0.33 ms` tại server)* | **`<7 ms`** + tự pre-warm UIA & WinRT OCR ngầm |
| **Tra cứu `--ref` từ bộ nhớ đệm** *(`b1` DOM / `e1` UIA)* | Chưa có | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Phân giải phần tử tức thì (`TTL 120s`) |

---

## Kiến Trúc: Bộ Định Tuyến 5 Tầng + Tầng 5 Quản Lý Terminal & Tệp

![Sơ đồ kiến trúc Bộ định tuyến thông minh 5 tầng của Agent-Eye](media/architecture.svg)

| Tầng | Động cơ | Tối ưu cho | Điểm mới nổi bật bản v3.0.0 |
| :--- | :--- | :--- | :--- |
| **Tầng 1** | **Raw CDP** (`tier1_browser.py`) | Web app trên Chrome, Edge, Brave | `CDPSessionPool`, `snapshot --mode dom` (`b*` ref xuyên Shadow DOM & iframe cùng nguồn), `nav_generation` chống ref cũ, `downloads` (`list\|status\|progress\|set_dir`), `context` (`create\|list\|close`), `cdp_clipboard` (`get\|set`), `fill` React/Vue, `select`, `hover`, `scroll`, `eval`, `wait`, `browser_screenshot` chạy ngầm |
| **Tầng 2** | **UIA Nhanh & `#32770`** (`tier2_uia.py`) | App Windows gốc (Win32, WinForms, WPF, WinUI, Electron), hộp thoại Mở/Lưu tệp | `CLSID_CUIAutomation8` BFS, `process_generation` (`HWND + GetProcessTimes FILETIME + UIA RuntimeId`), `uia_action` ủy quyền pattern trực tiếp (`invoke`, `press`, `toggle`, `select`, `expand`, `collapse`, `set_text`, `set_value`, `increment`, `decrement`, `scroll_*`, kiểm tra trực tiếp `IsEnabled && IsKeyboardFocusable` trước `focus`), fast-path `#32770` |
| **Tầng 2.5** | **WinRT OCR Chạy Ấm** (`tier25_ocr.py`) | CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Game | Daemon tự làm ấm `Windows.Media.Ocr`, khớp chữ không dấu, `RouteCache` tự thăng hạng, tự trả `data.fallback_snapshot_path` khi không thấy chữ |
| **Tầng 3** | **Vision Thước Viền `1000×1000`** (`tier3_vision.py`) | Thanh trượt, timeline, nút icon, ứng dụng GPU | Chụp `mss` Per-Monitor DPI v2, thước viền 28px, `--include-cursor` ghép con trỏ thật, `screen_hash` (tính trước khi ghép con trỏ) kèm cảnh báo không chặn `SCREEN_CHANGED`, viền `DWMWA_EXTENDED_FRAME_BOUNDS`, kéo Bézier 3 pha + NCC bù sai số (`>4 px`) |
| **Tầng 4** | **Input Tầng Thấp** (`tier4_lowlevel.py`) | Gõ Tiếng Việt có dấu, phím tắt, vòng đời cửa sổ | `HeldInputLedger` tự động nhả phím/chuột LIFO khi hủy/lỗi/tắt daemon, `AttachThreadInput`, phím cứng `ScanCode`, Atomic UTF-16LE Clipboard Paste (miễn nhiễm UniKey/EVKey), `launch`/`focus`/`close` an toàn |
| **Tầng 5** | **Terminal & Tệp An Toàn** (`tier5_terminal.py`) | Lệnh build/test, tác vụ nền, đọc/ghi tệp | `terminal_run` (đồng bộ/nền, `operation_id`, giới hạn `2 MB`), `op_status` (phân trang), `op_list`, `op_cancel` (hủy cả cây tiến trình / Windows Job Object), `file_read`/`file_write`/`file_copy`/`file_move`/`file_list` (chặn path traversal/symlink, từ chối ghi đè nếu thiếu `--overwrite`) |

---

## MCP Server Thuần Stdlib & Lớp Bảo Đảm Độ Tin Cậy v3.0.0

### MCP Server Tích Hợp Sẵn (`agent-eye mcp`)
Không cần thư viện ngoài — giao tiếp JSON-RPC 2.0 qua stdio (hỗ trợ cả `NDJSON` và `Content-Length:`):
- **`--mode full`** *(mặc định)* — công bố ngay **24 công cụ cốt lõi** (`doctor`, `windows`, `window_action`, `snapshot`, `click`, `drag`, `type`, `fill`, `select`, `hover`, `press_keys`, `scroll`, `extract`, `uia_action`, `browser_nav`, `tabs`, `downloads`, `eval`, `browser_screenshot`, `terminal_run`, `file_ops`, `batch`, `events`, `recall_context`).
- **`--mode lazy`** — khởi đầu gọn với **5 công cụ** (`search_tools`, `doctor`, `snapshot`, `events`, `recall_context`), mở khóa dần các công cụ khác bằng chỉ mục Okapi BM25 cục bộ.

Cấu hình JSON dùng ngay cho **Antigravity**, **Claude Code**, **Codex CLI** hoặc **Gemini CLI**:

```json
{
  "mcpServers": {
    "agent-eye": {
      "command": "C:\\Users\\You\\.gemini\\config\\skills\\antigravity-human-control\\.venv\\Scripts\\agent-eye.exe",
      "args": ["mcp", "--mode", "full"]
    }
  }
}
```

> Đổi `"full"` thành `"lazy"` để tiết kiệm context window, hoặc thêm `"--policy", "strict"` (kèm `"--approve-tools"` khi được phép) để bật kiểm soát chính sách chặt chẽ.

### Envelope Chuẩn, Nhật Ký Kiểm Toán & Nén Ngữ Cảnh Cục Bộ
- **Strict v3.0.0 Envelope:**
  - Thành công: `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}`
  - Lỗi: `{"ok": false, "request_id": "...", "error": {"code": "...", "message": "...", "retryable": bool, "uncertain": bool, "details": {...}}}`
- **Mã thoát CLI:** `0` thành công · `1` lỗi thường · `2` cần người dùng/UAC/chính sách/ngắt tay (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` trạng thái cũ/không chắc chắn (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`).
- **Chính sách, Rủi ro & Idempotency:** `--policy auto|strict` + `--approve-tools` (fail-closed, không hàng đợi chờ duyệt); phân loại rủi ro `read-only` / `mutating` / `uncertain`; `--idempotency-key` lưu SQLite WAL (`idempotency_<medium|high>.db`) kèm kiểm tra SHA-256; hỗ trợ `--state-id` và `--request-id`.
- **Audit Log SQLite:** `events`, `trace`, `stats` tách theo mức quyền (`audit_medium.db` / `audit_high.db`), tự che mật khẩu/token & clipboard, lưu tối đa `10.000` sự kiện / `14` ngày.
- **Nén ngữ cảnh cục bộ (không cần API key):** `compact [--summary-file ...]`, `list_archives`, `recall_context` (phân trang `6.000` ký tự, bản bàn giao 5 mục lưu tại `archives_medium/` hoặc `archives_high/`).

---

## Nâng Cấp Từ v2.2 → v3.0

- **Thay đổi JSON Envelope (breaking):** Đọc dữ liệu từ `data` khi thành công và từ `error: {code, message, retryable, uncertain, details}` khi lỗi; `cli_total_ms`/`daemon_ms` nằm trong `data` hoặc `error.details`.
- **Phân biệt mã thoát `2` và `3`:** Dừng chờ người dùng khi mã `2`; chụp lại `snapshot` hoặc kiểm tra `events` trước khi thử lại khi mã `3`.
- **Tối ưu an toàn:** Truyền `--state-id` / `--idempotency-key` cho thao tác quan trọng, ghi rõ `--overwrite` khi ghi đè tệp, và cân nhắc bật `--policy strict`.
- **Chuyển sang MCP tích hợp:** Dùng `agent-eye mcp --mode full|lazy` thay vì script bọc CLI rời. Chi tiết tại [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md).

---

## Cài Đặt Không Ma Sát (Không Cần Cài Sẵn Python Hay Quyền Admin)

### Cách 1: Lệnh PowerShell 1 Dòng (Khuyên Dùng)

Chạy thẳng trên máy Windows 10/11 trắng **ngay cả khi chưa cài Python, Git hay không có quyền Administrator**:

```powershell
irm https://raw.githubusercontent.com/Daosi-dev/agent-eye/main/install.ps1 | iex
```

### Cách 2: Nhấp Đúp `install.bat` Hoặc Clone Về Máy

```powershell
git clone https://github.com/Daosi-dev/agent-eye.git
cd agent-eye
# Nhấp đúp install.bat trong File Explorer, hoặc chạy:
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### `install.ps1` Tự Động Làm Những Gì?
1. **Tự động cài Python 3.12 không cần Admin**: Loại bỏ stub `\Microsoft\WindowsApps\` của Microsoft Store và tự tải `uv` (không cần Admin) để tạo `.venv` với Python 3.12.
2. **Lệnh CLI nhanh**: Cài sẵn cả `agent-eye` và `antigravity-control` trong `.venv\Scripts\`.
3. **Khóa phiên bảo mật theo mức quyền**: Tạo `session_medium.key` (hoặc `session_high.key` trong phiên Admin) với quyền `icacls` chặt chẽ tại `%LOCALAPPDATA%\AntigravityControl\`.
4. **Liên kết Skill đa nền tảng AI**: Tạo Junction vào `~/.gemini/config/skills/` và `~/.agents/skills/` (thêm `-AllAgents` cho `~/.claude/skills/`).
5. **Khởi động Daemon, `doctor` & In sẵn cấu hình MCP**: Tự động in đoạn JSON `mcpServers` với đúng đường dẫn cài đặt trên máy bạn.

**Cờ hỗ trợ:** `-AllAgents`, `-Dev` (cài thêm `pytest`), `-NoDaemon`, `-InstallDir <thư_mục>`, `-SkipVerify`, `-DryRun`.

### Gỡ Cài Đặt Sạch Sẽ

Tự động tắt Warm Daemon, Debug HUD và System Tray, gỡ Junction và dọn sạch tệp trạng thái kể cả `audit_*.db*`, `idempotency_*.db*` và `archives_*/`:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
# Cờ tùy chọn: -RemoveVenv (xóa .venv) | -PurgeProfile (xóa BrowserProfile) | -DryRun
```

---

## Biểu Tượng Khay Hệ Thống (System Tray) & Debug HUD

<table>
<tr>
<td width="88" align="center">
  <img src="media/agent-eye-icon.svg" alt="Biểu tượng khẩu độ quang học Agent-Eye" width="64" height="64" />
</td>
<td>
  <strong>Native Win32 System Tray (<code>scripts/tray_icon.py</code>)</strong> — Viết thuần Win32 <code>ctypes</code> (<code>Shell_NotifyIconW</code>), tiêu thụ <strong>~0% CPU khi nhàn rỗi</strong> (không vòng lặp polling, tự phục hồi khi Explorer khởi động lại <code>TaskbarCreated</code>, icon sắc nét 16–256px trên cả giao diện Sáng/Tối).
</td>
</tr>
</table>

```powershell
.\.venv\Scripts\agent-eye.exe tray start       # start | status | stop
.\.venv\Scripts\pythonw.exe -m scripts.tray_icon
```

- **Theo dõi Daemon trực tiếp**: Tooltip & menu hiển thị `Daemon: Online | Offline`, mức quyền (`Medium` / `High`) và cổng localhost đang mở.
- **Debug HUD 1 chạm**: Overlay trong suốt click xuyên qua (`Ctrl+Alt+H`, `agent-eye hud on|off|demo` hoặc `--debug`) — **0% GPU/CPU khi tắt**.
- **Chẩn đoán Doctor trực quan**: Chuột phải → **Run Health Check (Doctor)** hiện bong bóng thông báo `NIF_INFO`, kèm nút **Restart / Stop Warm Daemon**.

---

## So Sánh Nhanh: Computer Use vs. `agent-desktop` vs. `Agent-Eye v3.0`

| Tính năng | Computer Use (Chỉ nhìn ảnh) | `agent-desktop` (Chỉ UIA) | `Agent-Eye` v3.0.0 |
| :--- | :--- | :--- | :--- |
| **Điều khiển ngầm Trình duyệt** | Không (chiếm chuột thật) | Một phần (chậm) | **Raw CDP (`10–38 ms` baseline)** — WS pool, ref `b*`, `nav_generation`, `downloads`, `context`, `cdp_clipboard`, `browser_screenshot` |
| **Cây UIA & Vòng đời cửa sổ** | Không | Có | **`CUIAutomation8` BFS** + `uia_action` pattern trực tiếp, `process_generation`, fast-path `#32770` |
| **App tự vẽ (CapCut, Godot, Blender)** | Chậm (`4–7 s`/lượt AI) | Lỗi / Rỗng | **WinRT OCR ấm** + Vision `1000×1000` (`--include-cursor`, `screen_hash`, viền DWM) |
| **Kéo thanh trượt / Timeline** | Kéo mù 1 lần | Khóa kéo ngầm | **Kéo 3 pha có kiểm chứng** (Bézier/Fitts + NCC + micro-drag `>4 px`) |
| **An toàn, Hợp đồng & Idempotency** | Tùy biến thủ công | Cơ bản | **Envelope v3.0.0**, mã thoát `0/1/2/3`, `--policy strict`, `--idempotency-key`, `HeldInputLedger` |
| **Terminal, Tệp & Kiểm toán** | Script ngoài | Không | **Tầng 5 `terminal_run` + `file_*`**, audit SQLite (`events`/`trace`/`stats`) & `compact`/`recall_context` |
| **MCP Server & Cài đặt** | Thủ công | Thủ công | **MCP thuần stdlib (`full`/`lazy` BM25)** + lệnh 1 dòng `irm \| iex` (tự bootstrap `uv` + Python 3.12) |

---

## Quy Trình Nhanh

> **Tài liệu Skill phân tầng cho AI Agent:** [`SKILL.md`](SKILL.md) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

```powershell
# 1. Tầng 1 CDP: duyệt web ngầm & theo dõi tải xuống
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # trả state_id + ref b1..bN
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye downloads list                                    # list | status | progress | set_dir --dir <path>
agent-eye browser_screenshot --out "page.png" --full-page

# 2. Tầng 2 UIA: hành động pattern trực tiếp có kiểm tra process_generation
agent-eye snapshot --mode tree --window "Notepad" --compact
agent-eye uia_action --ref e4 --op invoke                   # toggle|select|expand|collapse|set_text|set_value|focus|scroll_*
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter

# 3. Tầng 2.5 OCR / Tầng 3 Vision kèm con trỏ thật + Tầng 5 terminal & tệp an toàn
agent-eye click --text "Export" --title "CapCut"
agent-eye snapshot --mode vision --monitor 0 --include-cursor
agent-eye terminal_run --command "pytest -q" --background   # trả operation_id -> op_status / op_cancel
agent-eye file_write --path "notes.md" --content "v3 ready" --overwrite

# 4. Audit log, nén ngữ cảnh cục bộ & batch 1 RPC
agent-eye events --limit 25 --cmd click
agent-eye compact --objective "Hoàn tất v3.0.0"             # trả archive_id -> recall_context
agent-eye batch --steps-file ".\steps.json"
```

---

## Bảo Mật, Quyền Administrator (UAC) & Hàng Rào An Toàn

- **Chạy 100% Cục Bộ (`127.0.0.1`)**: Daemon chỉ lắng nghe loopback và xác thực bằng `hmac.compare_digest`.
- **Cô Lập Theo Mức Quyền (Không Vượt UAC Ngầm)**: Phiên thường dùng `daemon_medium.json`, `session_medium.key`, `audit_medium.db`, `idempotency_medium.db` và `archives_medium/`. Phiên Admin dùng các tệp `_high` với ACL chỉ cho phép Administrators + SYSTEM. Nhắm tới cửa sổ Admin từ phiên thường sẽ trả `ELEVATION_REQUIRED` (mã thoát `2`) để người dùng chủ động chạy `scripts\open_elevated_shell.ps1`.
- **Không Vượt CAPTCHA / Anti-Bot**: Tự động phát hiện Cloudflare Turnstile, reCAPTCHA, hCaptcha trên cả CDP & OCR và dừng ngay với `HUMAN_HANDOFF_REQUIRED` (mã thoát `2`).
- **Nhường Quyền Vật Lý & Khôi Phục Input**: Dừng ngay khi bạn di chuột thật hoặc bấm `Ctrl+Alt+Esc` (`USER_INTERRUPT`, mã thoát `2`), tự nhả phím/chuột theo thứ tự LIFO bằng `HeldInputLedger`, từ chối đóng tiến trình hệ thống (`PROTECTED_PROCESS`), chặn phím tắt nguy hiểm trừ khi có `--force` (`BLOCKED_SHORTCUT`), và báo rõ nếu màn hình bị khóa/sandbox (`DESKTOP_CAPTURE_UNAVAILABLE`).

---

## Câu Hỏi Thường Gặp (FAQ)

<details>
<summary><strong>Agent-Eye tương thích với những AI Agent nào?</strong></summary>

`install.ps1` tự động liên kết skill `antigravity-human-control` vào **Antigravity** (`~/.gemini/config/skills/`), **Codex CLI / Gemini CLI / chuẩn chung** (`~/.agents/skills/`), và thêm cờ `-AllAgents` cho **Claude Code** (`~/.claude/skills/`). Từ bản v3.0.0, mọi agent hỗ trợ MCP đều có thể kết nối thẳng qua `agent-eye mcp --mode full` hoặc `--mode lazy`.
</details>

<details>
<summary><strong>Có thể điều khiển trình duyệt Chrome, Edge, Brave đang mở sẵn không?</strong></summary>

Có. Mở trình duyệt với `--remote-debugging-port=9222` rồi truyền `--cdp-port 9222` / `--cdp-url http://127.0.0.1:9222`, hoặc để Agent-Eye tự dò `DevToolsActivePort` và các cổng `9222`/`9229`/`9333`. Dùng `agent-eye open_browser` để mở hồ sơ riêng hoặc `agent-eye context create` để tạo ngữ cảnh cô lập.
</details>

<details>
<summary><strong>Có chạy chuẩn trên đa màn hình khác DPI và khi bật bộ gõ UniKey/EVKey không?</strong></summary>

Có. Toàn bộ động cơ bật `PER_MONITOR_AWARE_V2` và dùng `DWMWA_EXTENDED_FRAME_BOUNDS` cho tọa độ cửa sổ chính xác. Chế độ nhập chữ mặc định dùng Atomic UTF-16LE Clipboard Paste (`Ctrl+V` + tự khôi phục clipboard), không bị loạn dấu do UniKey/EVKey.
</details>

<details>
<summary><strong>Tại sao video trong README tự phát được ngay mà không bị ép tải file MP4?</strong></summary>

Link `.mp4` raw của GitHub trả header `application/octet-stream` kèm `nosniff` khiến trình duyệt phải tải về. Agent-Eye nhúng bản xem trước WebP động (`media/agent-eye-preview.webp`) kèm trình phát HTML5 1080p 60fps Stereo trên [GitHub Pages](https://daosi-dev.github.io/agent-eye/). Chi tiết tại [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md).
</details>

---

## Phát Triển & Kiểm Thử

```powershell
# Cài đặt kèm thư viện kiểm thử pytest
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev

# Chạy toàn bộ bộ test tự động
.\.venv\Scripts\pytest.exe -v

# Dựng lại phim giới thiệu 60fps (cần skia-python, scipy, ffmpeg)
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v3-60fps.mp4
```

Dành cho maintainer: xem [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) để cập nhật About, Topics, Social Preview (`media/agent-eye-social.png`) và GitHub Pages.

Phát hành theo giấy phép [MIT License](LICENSE).
