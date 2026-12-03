<div align="center">

![Agent-Eye — antigravity-human-control Skill Điều Khiển Windows & Trình Duyệt Lai 5 Tầng](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Phiên bản 2.2.0](https://img.shields.io/badge/Version-2.2.0-D4451A.svg)](pyproject.toml)
[![Nền tảng: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![Giấy phép: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![Chào đón PR](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

[English (README.md)](README.md) · **Tiếng Việt** · [Xem Phim 60fps](https://daosi-dev.github.io/agent-eye/) · [Đặc tả Skill AI](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v2.2.0**) là **skill điều khiển máy tính Windows (Computer Use), ứng dụng desktop và trình duyệt Chromium tốc độ cao** dành cho **Antigravity**, **Claude Code**, **Codex CLI** và **Gemini CLI**.

Thay vì để AI agent tốn 4–7 giây mỗi cú click bằng vòng lặp chụp ảnh mù hoặc bó tay trên phần mềm tự vẽ giao diện khi chỉ dùng UIA, Agent-Eye định tuyến mọi thao tác qua **Warm Daemon chạy nền (`<7 ms` IPC)** và **Bộ định tuyến thông minh 5 tầng** — kết hợp **Raw CDP WebSocket Pool (`10–38 ms` chạy ngầm trình duyệt)**, **Cây UI Automation `CUIAutomation8` có bộ đệm (`<0.03 ms` tra cứu ref)**, **WinRT OCR chạy ấm (`~50 ms`)** cho app đồ họa/canvas (CapCut, Godot, Blender, OBS, game), **Lưới Thước Viền `1000×1000` chuẩn Per-Monitor DPI v2**, **Kéo Bézier 3 pha + Hậu kiểm bù sai số NCC**, và **Dán Clipboard Atomic UTF-16LE chuẩn Tiếng Việt có dấu**.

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

## Benchmark Hiệu Năng Thực Tế (Đo Trực Tiếp Trên Windows v2.1 → v2.2)

Toàn bộ số liệu dưới đây được đo thực tế trên Windows (Python 3.12, trung vị thời gian thực thi), so sánh nền v2.1 với bản tối ưu v2.2.0:

| Tác vụ / Benchmark | Bản cũ v2.1 | Đo thực tế v2.2.0 | Mức tăng tốc / Kết quả |
| :--- | ---: | ---: | :--- |
| **Chụp cây UIA trên app dày đặc** *(WinForms, 100+ control)* | `15,621 ms` *(100% `UIA_TIMEOUT`)* | **`507 ms`** | **Nhanh hơn ~30×**, 0 timeout (trả phần tử từng phần an toàn) |
| **Chụp cấu trúc Chrome (UIA / DOM)** | `529.5 ms` *(UIA cũ)* | **`144 ms`** *(UIA đệm)* · **`10.5–17.9 ms`** *(CDP DOM)* | **Nhanh hơn 3.7× UIA** · **30–50×** qua `snapshot --mode dom` |
| **Click trình duyệt qua Raw CDP** | `152.8 ms` *(mở WS mới)* | **`16.9–38 ms`** *(WS pool tái sử dụng)* | **Nhanh hơn 4–9×**, chạy ngầm 100% |
| **Dò cổng CDP đang đóng** *(`doctor` / app desktop)* | `113.5 ms` | **`44.2 ms`** lần đầu · **`0.03 ms`** cache | **Nhanh hơn >3,700×** khi ấm (negative cache 2 giây) |
| **Xử lý ảnh Vision 1080p CPU** *(Thước viền + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **Nhanh hơn 4.29×** (LRU ruler + PNG mức 1 + tự dọn ảnh cũ) |
| **Độ trễ IPC Warm Daemon** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** trung vị *(`0.33 ms` tại server)* | **`<7 ms`** + tự pre-warm UIA & WinRT OCR ngầm |
| **Tra cứu `--ref` từ bộ nhớ đệm** *(`b1` DOM / `e1` UIA)* | Chưa có | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Phân giải phần tử tức thì (`TTL 120s`) |

---

## Kiến Trúc: Bộ Định Tuyến Thông Minh 5 Tầng

![Sơ đồ kiến trúc Bộ định tuyến thông minh 5 tầng của Agent-Eye](media/architecture.svg)

| Tầng | Động cơ | Tối ưu cho | Điểm nổi bật bản v2.2 |
| :--- | :--- | :--- | :--- |
| **Tầng 1** | **Raw CDP** (`tier1_browser.py`) | Web app trên Chrome, Edge, Brave | `CDPSessionPool` tái sử dụng WebSocket, `snapshot --mode dom` (`b*` ref xuyên Shadow DOM & iframe cùng nguồn), `navigate`/`back`/`forward`/`reload`, `tabs`, `fill` tương thích React/Vue/Angular, `select`, `hover`, `scroll` trong vùng cuộn con, `eval`, `wait --selector/--url`, `browser_screenshot` chạy ngầm |
| **Tầng 2** | **UIA Nhanh & `#32770`** (`tier2_uia.py`) | App Windows gốc (Win32, WinForms, WPF, WinUI, Electron), hộp thoại Mở/Lưu tệp | `CLSID_CUIAutomation8` (`IUIAutomation2`) + `IUIAutomationCacheRequest` BFS có giới hạn, bộ đệm ref `e*`, gọi Invoke/Toggle/Selection ngầm, trả kết quả từng phần không treo, fast-path hộp thoại `#32770` (`ComboBoxEx32→Edit`) |
| **Tầng 2.5** | **WinRT OCR Chạy Ấm** (`tier25_ocr.py`) | CapCut, JianYing, Godot, Blender, OBS, Unity, Unreal, Game | Daemon tự làm ấm `Windows.Media.Ocr` (`~50 ms`), khớp chữ không phân biệt dấu, `RouteCache` tự thăng hạng sau 2 lần miss UIA, tự đính kèm `fallback_snapshot_path` khi không thấy chữ |
| **Tầng 3** | **Vision Thước Viền `1000×1000`** (`tier3_vision.py`) | Thanh trượt, timeline, nút chỉ có icon, ứng dụng GPU | Chụp `mss` chuẩn Per-Monitor DPI v2, thước viền 28px nằm ngoài không che UI, chế độ `turbo` (tự trả chuột về chỗ cũ) hoặc `--human` Bézier/Fitts, kéo 3 pha + hậu kiểm NCC tự bù sai số (`>4 px`) |
| **Tầng 4** | **Input Tầng Thấp** (`tier4_lowlevel.py`) | Gõ Tiếng Việt có dấu, phím tắt, quản lý cửa sổ | `AttachThreadInput` bảo vệ focus, phím cứng `ScanCode`, **Atomic UTF-16LE Clipboard Paste** (không lỗi dấu với UniKey/EVKey, tự khôi phục clipboard cũ), `launch`/`focus`/`close` an toàn |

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
1. **Tự động cài Python 3.12 không cần Admin**: Chủ động loại bỏ stub giả `\Microsoft\WindowsApps\` của Microsoft Store, dò `uv` → `py -3` → `PATH` → thư mục chuẩn để xác thực Python `≥ 3.10` + `venv`, và nếu máy chưa có sẽ tự tải `uv` (không cần Admin) để tạo `.venv` với Python 3.12.
2. **Lệnh CLI nhanh**: Cài sẵn cả 2 lệnh `agent-eye` và `antigravity-control` trong `.venv\Scripts\`.
3. **Khóa phiên bảo mật theo mức quyền**: Tạo `session_medium.key` (hoặc `session_high.key` trong phiên Admin) với quyền `icacls` chặt chẽ tại `%LOCALAPPDATA%\AntigravityControl\`.
4. **Liên kết Skill đa nền tảng AI**: Tự động tạo Windows Directory Junction vào `~/.gemini/config/skills/` và `~/.agents/skills/` (thêm `-AllAgents` để gắn luôn `~/.claude/skills/`).
5. **Khởi động Warm Daemon & kiểm tra `doctor`**: Chạy nền daemon (làm ấm sẵn UIA + WinRT OCR) và báo cáo trạng thái hệ thống.

**Cờ hỗ trợ:** `-AllAgents`, `-Dev` (cài thêm `pytest`), `-NoDaemon`, `-InstallDir <thư_mục>`, `-SkipVerify`, `-DryRun`.

### Gỡ Cài Đặt Sạch Sẽ

Tự động tắt Warm Daemon, Debug HUD và biểu tượng System Tray, gỡ toàn bộ Junction và dọn tệp tạm:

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
  <strong>Native Win32 System Tray (<code>scripts/tray_icon.py</code>)</strong> — Viết thuần Win32 <code>ctypes</code> (<code>Shell_NotifyIconW</code>), tiêu thụ <strong>~0% CPU khi nhàn rỗi</strong> (không chạy vòng lặp polling, tự phục hồi khi Explorer khởi động lại <code>TaskbarCreated</code>, icon sắc nét 16–256px trên cả giao diện Sáng/Tối).
</td>
</tr>
</table>

```powershell
# Bật / xem trạng thái / tắt biểu tượng khay hệ thống
.\.venv\Scripts\agent-eye.exe tray start       # hoặc: antigravity-control tray start
.\.venv\Scripts\agent-eye.exe tray status
.\.venv\Scripts\agent-eye.exe tray stop

# Hoặc chạy trực tiếp không hiện cửa sổ dòng lệnh:
.\.venv\Scripts\pythonw.exe -m scripts.tray_icon
```

- **Theo dõi Daemon trực tiếp**: Rê chuột xem tooltip & menu hiển thị `Daemon: Online | Offline`, mức quyền (`Medium` / `High`) và cổng localhost đang mở.
- **Bật/Tắt Debug HUD 1 chạm**: Overlay trong suốt cho phép click xuyên qua (`Ctrl+Alt+H`, `agent-eye hud on|off|demo` hoặc gắn `--debug` vào bất kỳ lệnh nào) — **0% GPU/CPU khi tắt**.
- **Chẩn đoán Doctor bằng thông báo Windows**: Chuột phải → **Run Health Check (Doctor)** hiện bong bóng thông báo `NIF_INFO` tóm tắt DPI, màn hình, CDP, UIA và WinRT OCR, kèm nút **Restart / Stop Warm Daemon**.

---

## So Sánh Nhanh: Computer Use vs. `agent-desktop` vs. `Agent-Eye`

| Tính năng | Computer Use (Chỉ nhìn ảnh) | `agent-desktop` (Chỉ UIA) | `Agent-Eye` / `antigravity-human-control` v2.2 |
| :--- | :--- | :--- | :--- |
| **Điều khiển ngầm Trình duyệt** | Không (chiếm chuột thật) | Một phần (chậm khi Chromium settle) | **Raw CDP đầy đủ (`10–38 ms`)** — WS pool, ref `dom`, tab, `fill` React/Vue, `eval`, chụp ảnh ngầm |
| **Cây UIA & Quản lý cửa sổ** | Không | Có (`snapshot`, `launch`, `focus`, `close`) | **`CUIAutomation8` BFS nhanh** + ref `e*` (`<0.03 ms`), hộp thoại `#32770`, vòng đời cửa sổ & clipboard |
| **App tự vẽ (CapCut, Godot, Blender)** | Chậm (`4–7 s`/lần gọi AI nhìn ảnh) | Lỗi / Rỗng (`UIA` không đọc được) | **Tức thì** (`~50 ms` WinRT OCR chạy ấm + `~68 ms` Lưới Thước Viền `1000×1000`) |
| **Kéo thanh trượt / Timeline** | Kéo mù 1 lần dễ lệch | Khóa `mouse-down`/`drag` khi chạy ngầm | **Kéo 3 pha có kiểm chứng** (Bézier/Fitts + NCC hậu kiểm + micro-drag bù `>4 px`) |
| **Gõ Tiếng Việt có dấu** | Dễ vỡ dấu với UniKey / EVKey | `set-value` hạn chế; `type` cần `--headed` | **Atomic UTF-16LE Clipboard Paste** (không dính lỗi bộ gõ, tự trả clipboard cũ) |
| **Độ trễ & Chuỗi nhiều bước** | Cao theo từng lượt LLM | Trung bình theo lần gọi CLI | **Warm Daemon (`<7 ms` IPC)** + gộp chuỗi 1 RPC qua `batch --steps-file` |
| **Cài đặt & Khay hệ thống** | Cấu hình thủ công | Cài đặt thủ công | **1 dòng `irm \| iex` (tự bootstrap `uv` + Python 3.12)** + Win32 Tray & Debug HUD |

---

## Quy Trình Tự Động Hóa Trình Duyệt & Desktop

> **Tài liệu Skill phân tầng cho AI Agent:** [`SKILL.md`](SKILL.md) (cây quyết định nhanh) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

### 1. Tự Động Hóa Trình Duyệt Chạy Ngầm (Tầng 1 CDP)
```powershell
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # ~10-18ms -> trả về ref b1..bN
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye click --ref b5                                    # ~17-38ms qua WebSocket pool
agent-eye wait --selector ".results" --timeout-ms 5000
agent-eye tabs --new "https://daosi-dev.github.io/agent-eye/"
agent-eye browser_screenshot --out "page.png" --full-page   # Chụp PNG chạy ngầm 100%
```

### 2. Ứng Dụng Windows Gốc & Hộp Thoại `#32770` (Tầng 2 UIA)
```powershell
agent-eye launch --target "notepad.exe" --wait-title "Notepad"
agent-eye snapshot --mode tree --window "Notepad" --compact # CUIAutomation8 đệm -> ref e1..eN
agent-eye click --ref e4
agent-eye type --text "Xin chào Việt Nam — Đắk Lắk!" --enter
agent-eye hotkey --keys "ctrl+s"
agent-eye wait --window "Save As" --timeout-ms 3000
agent-eye type --title "Save As" --text "C:\Temp\demo.txt" --enter   # #32770 WM_SETTEXT + BM_CLICK
```

### 3. App Đồ Họa / Canvas & Chuỗi Lệnh `batch` (Tầng 2.5 & 3)
```powershell
# Click trực tiếp bằng WinRT OCR (~50ms; tự trả fallback_snapshot_path nếu không tìm thấy chữ)
agent-eye click --text "Export" --title "CapCut"

# Kéo 1 mạch Bézier + hậu kiểm NCC bù sai số cho timeline/slider
agent-eye drag --x1 180 --y1 500 --x2 640 --y2 500 --monitor 0

# Gom N bước vào 1 lần gọi daemon (tránh hoàn toàn lỗi escape dấu ngoặc JSON trong PowerShell)
agent-eye batch --steps-file ".\steps.json"
```

---

## Bảo Mật, Quyền Administrator (UAC) & Hàng Rào An Toàn

- **Chạy 100% Cục Bộ (`127.0.0.1`)**: Daemon chỉ lắng nghe trên loopback nội bộ và xác thực khóa phiên bằng `hmac.compare_digest`.
- **Tách Biệt Daemon Theo Mức Quyền (Không Vượt UAC Ngầm)**: Phiên thường dùng `daemon_medium.json` + `session_medium.key` (ACL người dùng hiện tại). Phiên Administrator dùng `daemon_high.json` + `session_high.key` (khóa ACL chỉ cho phép Administrators và SYSTEM). Khi lệnh nhắm vào cửa sổ quyền Admin từ phiên thường, Agent-Eye trả `ELEVATION_REQUIRED` trong `<1 ms` để người dùng chủ động mở hộp thoại UAC chuẩn của Windows:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\open_elevated_shell.ps1
  ```
- **Không Vượt CAPTCHA / Anti-Bot**: Tự động phát hiện Cloudflare Turnstile, reCAPTCHA, hCaptcha trên cả CDP & OCR và dừng ngay với mã `HUMAN_HANDOFF_REQUIRED` để người dùng tự xác minh.
- **Nhường Quyền Vật Lý & Bảo Vệ Hệ Thống**: Dừng ngay khi bạn di chuyển chuột thật hoặc bấm `Ctrl+Alt+Esc` (`USER_INTERRUPT`), từ chối đóng các tiến trình hệ thống trọng yếu như `explorer.exe`/`csrss.exe`/`lsass.exe` (`PROTECTED_PROCESS`), chặn phím tắt nguy hiểm trừ khi có `--force` (`BLOCKED_SHORTCUT`), và báo rõ nếu màn hình bị khóa/sandbox (`DESKTOP_CAPTURE_UNAVAILABLE`).

---

## Câu Hỏi Thường Gặp (FAQ)

<details>
<summary><strong>Agent-Eye tương thích với những AI Agent nào?</strong></summary>

`install.ps1` tự động liên kết skill `antigravity-human-control` vào **Antigravity** (`~/.gemini/config/skills/`), **Codex CLI / Gemini CLI / chuẩn chung** (`~/.agents/skills/`), và thêm cờ `-AllAgents` cho **Claude Code** (`~/.claude/skills/`). Bạn cũng có thể gọi trực tiếp `agent-eye` hoặc `antigravity-control` từ bất kỳ script Python, MCP server hay PowerShell nào.
</details>

<details>
<summary><strong>Có thể điều khiển trình duyệt Chrome, Edge, Brave đang mở sẵn không?</strong></summary>

Có. Khởi chạy trình duyệt với cờ `--remote-debugging-port=9222` (hoặc cổng tùy chọn) rồi truyền `--cdp-port 9222` / `--cdp-url http://127.0.0.1:9222`, hoặc để Agent-Eye tự dò `DevToolsActivePort` và các cổng `9222`/`9229`/`9333`. Nếu muốn tách riêng hồ sơ làm việc an toàn, dùng `agent-eye open_browser`.
</details>

<details>
<summary><strong>Có chạy chuẩn trên đa màn hình khác DPI và khi bật bộ gõ UniKey/EVKey không?</strong></summary>

Có. Toàn bộ động cơ bật chế độ `PER_MONITOR_AWARE_V2` giúp quy đổi tọa độ `0..1000` trên từng màn hình (`--monitor N`) chính xác đến từng pixel vật lý. Chế độ nhập chữ mặc định dùng Atomic UTF-16LE Clipboard Paste (`Ctrl+V` + tự khôi phục clipboard cũ), gõ tiếng Việt có dấu mượt mà không bao giờ bị loạn dấu do UniKey/EVKey.
</details>

<details>
<summary><strong>Tại sao video trong README tự phát được ngay mà không bị trình duyệt ép tải file MP4?</strong></summary>

Link `.mp4` raw của GitHub trả về header `application/octet-stream` kèm `nosniff` khiến trình duyệt buộc phải tải về. Agent-Eye nhúng sẵn bản xem trước WebP động 2.45 MB (`media/agent-eye-preview.webp`) tự phát mượt ngay trong README, kết hợp trang [GitHub Pages](https://daosi-dev.github.io/agent-eye/) phát trực tiếp bản 1080p 60fps Stereo 48kHz. Xem chi tiết tại [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md).
</details>

---

## Phát Triển & Kiểm Thử

```powershell
# Cài đặt kèm thư viện kiểm thử pytest
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev

# Chạy toàn bộ bộ test tự động (UIA perf, CDP pool/router, installer, system tray, core)
.\.venv\Scripts\pytest.exe -v

# Dựng lại phim giới thiệu 60fps (cần skia-python, scipy, ffmpeg)
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v3-60fps.mp4
```

Dành cho maintainer: xem [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) để cập nhật About, 20 Topics, Social Preview (`media/agent-eye-social.png`) và bật GitHub Pages.

Phát hành theo giấy phép [MIT License](LICENSE).
