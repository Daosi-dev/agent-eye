<div align="center">

![Agent-Eye — antigravity-human-control Skill Điều Khiển Windows & Trình Duyệt Lai 5 Tầng](media/agent-eye-banner.svg)

<br />

[![Windows CI](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/Daosi-dev/agent-eye/actions/workflows/ci.yml)
[![Phiên bản 3.0.0](https://img.shields.io/badge/Version-3.0.0-D4451A.svg)](pyproject.toml)
[![Nền tảng: Windows 10 | 11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6.svg)](pyproject.toml)
[![Python 3.10–3.14](https://img.shields.io/badge/Python-3.10--3.14-3776AB.svg)](pyproject.toml)
[![Giấy phép: MIT](https://img.shields.io/badge/License-MIT-111318.svg)](LICENSE)
[![Chào đón PR](https://img.shields.io/badge/PRs-welcome-16A34A.svg)](https://github.com/Daosi-dev/agent-eye/pulls)

[English](README.md) · **Tiếng Việt** · [Xem Phim 60fps](https://daosi-dev.github.io/agent-eye/) · [Đặc tả Skill](SKILL.md)

</div>

---

**Agent-Eye** (`antigravity-human-control` **v3.0.0**) là skill tự động hóa Windows desktop, trình duyệt Chromium và terminal quản lý tiến trình kèm **MCP server thuần stdlib** dành cho **Antigravity**, **Claude Code**, **Codex CLI** và **Gemini CLI**.

Vận hành trên **Warm Daemon (`<7 ms` IPC baseline)** và **Bộ định tuyến 5 tầng + Tầng 5 Quản lý Terminal & Tệp**, bản v3.0.0 bổ sung JSON envelope chặt chẽ (mã thoát `0/1/2/3`), cổng chính sách fail-closed (`--policy strict`), idempotency SQLite, kiểm tra độ tươi `state_id` / `process_generation` / `nav_generation` / `screen_hash`, tự nhả phím/chuột LIFO (`HeldInputLedger`), `uia_action`, CDP `downloads`/`context`/`cdp_clipboard`, Vision `--include-cursor` & viền DWM, audit log SQLite và nén ngữ cảnh cục bộ.

## Phim Giới Thiệu (1080p 60fps Stereo)

https://github.com/user-attachments/assets/2706e7e9-fea5-468a-abdd-3c417a5b6ad9

> **▶ [Mở Trình Phát Toàn Màn Hình](https://daosi-dev.github.io/agent-eye/)** — phim 24s 1080p 60fps stereo (128 BPM + foley công nghiệp + tách lớp parallax Nano Banana) dựng trong [`motion_studio/`](motion_studio/) (xem [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md)).
>
> <details>
> <summary>Bản xem trước WebP không tiếng (v4 Nano Banana Parallax)</summary>
>
> ![Xem trước Phim Giới Thiệu 60fps v4 của Agent-Eye](media/agent-eye-preview-v4.webp)
>
> </details>

## Số Liệu Baseline Thực Tế Trên Windows (v2.1 → v2.2)

Trung vị độ trễ đo thực tế trên Windows (Python 3.12). *Chưa công bố benchmark Windows cho v3.0.0 cho tới khi đo trực tiếp trên phần cứng Windows.*

| Tác vụ | Bản cũ v2.1 | Đo thực tế v2.2 | Tăng tốc / Kết quả |
| :--- | ---: | ---: | :--- |
| **Cây UIA app dày đặc** *(WinForms, 100+ control)* | `15,621 ms` *(timeout)* | **`507 ms`** | **~30× nhanh hơn**, 0 timeout |
| **Chụp Chrome** *(UIA / CDP DOM)* | `529.5 ms` *(UIA)* | **`144 ms`** UIA · **`10.5–17.9 ms`** DOM | **3.7× UIA** · **30–50× CDP** |
| **Click trình duyệt qua Raw CDP** | `152.8 ms` *(WS mới)* | **`16.9–38 ms`** *(WS pool)* | **4–9× nhanh hơn**, chạy ngầm |
| **Dò cổng CDP đang đóng** | `113.5 ms` | **`44.2 ms`** lạnh · **`0.03 ms`** cache | **>3,700× nhanh hơn** khi ấm (cache 2s) |
| **Xử lý Vision 1080p CPU** *(Thước + PNG)* | `291.1 ms` | **`67.9 ms`** *(1366×768: `56.7 ms`)* | **4.29× nhanh hơn** |
| **IPC Warm Daemon** *(`ping`, `TCP_NODELAY`)* | `<10 ms` | **`6.4 ms`** *(`0.33 ms` server)* | **`<7 ms`** + tự pre-warm |
| **Tra cứu `--ref` đệm** *(`b1` / `e1`)* | Chưa có | **`<0.03 ms`** *(`0.001–0.022 ms`)* | Tức thì (`TTL 120s`) |

## Kiến Trúc: Bộ Định Tuyến 5 Tầng + Tầng 5 Quản Lý

![Sơ đồ kiến trúc Bộ định tuyến thông minh 5 tầng của Agent-Eye](media/architecture.svg)

| Tầng | Động cơ & Gói con | Tối ưu cho | Điểm mới v3.0.0 |
| :--- | :--- | :--- | :--- |
| **Tầng 1** | **Raw CDP** (`scripts/engines/browser/`) | Chrome, Edge, Brave | `CDPSessionPool`, `snapshot --mode dom` (ref `b*`, Shadow DOM/iframe), `nav_generation`, `downloads`, `context`, `cdp_clipboard`, `fill` React/Vue, `browser_screenshot` |
| **Tầng 2** | **UIA Nhanh** (`scripts/engines/uia/`) | Win32, WinForms, WPF, WinUI, Electron, `#32770` | `CUIAutomation8` BFS, `process_generation`, `uia_action` ủy quyền pattern (gồm `focus` live), fast-path `#32770` |
| **Tầng 2.5** | **WinRT OCR ấm** (`tier25_ocr.py`) | CapCut, Godot, Blender, OBS, Unity, Game | `Windows.Media.Ocr` làm ấm sẵn, khớp không dấu, tự thăng hạng `RouteCache`, `fallback_snapshot_path` |
| **Tầng 3** | **Vision `1000×1000`** (`tier3_vision.py`) | Icon, thanh trượt, timeline, GPU | Per-Monitor DPI v2, thước viền 28px, `--include-cursor`, `screen_hash` trước khi ghép con trỏ, viền DWM, kéo Bézier 3 pha + NCC |
| **Tầng 4** | **Input tầng thấp** (`tier4_lowlevel.py`) | Tiếng Việt, phím tắt, vòng đời cửa sổ | `HeldInputLedger` nhả LIFO, `AttachThreadInput`, `ScanCode`, dán UTF-16LE nguyên tử (không loạn dấu UniKey/EVKey), `launch`/`focus`/`close` |
| **Tầng 5** | **Terminal & Tệp** (`scripts/engines/terminal/`) | Build, test, job nền, đọc/ghi tệp | `terminal_run` (giới hạn `2 MB`, `op_status`/`op_list`/`op_cancel` diệt cây tiến trình), `file_read`/`write`/`copy`/`move`/`list` (chặn traversal/symlink, cần `--overwrite`) |

## MCP Server Thuần Stdlib & Hợp Đồng v3.0.0

JSON-RPC 2.0 thuần stdlib qua stdio (`scripts/mcp/`, hỗ trợ `NDJSON` & `Content-Length:`). **`--mode full`** *(mặc định)* mở ngay **24 công cụ**; **`--mode lazy`** khởi đầu **5 công cụ** (`search_tools`, `doctor`, `snapshot`, `events`, `recall_context`) tìm kiếm qua Okapi BM25 cục bộ.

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

> Đổi sang `"lazy"` để tiết kiệm context, hoặc thêm `"--policy", "strict"` (kèm `"--approve-tools"` khi được phép).

- **Envelope:** ok `{"ok": true, "request_id": "...", "data": {...}, "warnings": [...]}` · lỗi `{"ok": false, "request_id": "...", "error": {"code", "message", "retryable", "uncertain", "details"}}`.
- **Mã thoát:** `0` ok · `1` lỗi · `2` người dùng/UAC/chính sách/ngắt tay (`HUMAN_HANDOFF_REQUIRED`, `ELEVATION_REQUIRED`, `POLICY_DENIED`, `USER_INTERRUPT`) · `3` cũ/không chắc chắn (`STALE_STATE`, `PROCESS_GENERATION_MISMATCH`, `UNCERTAIN_ACTION`, `UIA_TIMEOUT`, `CDP_TIMEOUT`, `SERVICE_TRANSPORT_ERROR`, `RPC_ERROR`, `IDEMPOTENCY_IN_PROGRESS`).
- **Chính sách & Idempotency:** `--policy auto|strict` + `--approve-tools` (fail-closed); phân loại rủi ro `read-only` / `mutating` / `uncertain`; `--idempotency-key` SQLite WAL; `--state-id` & `--request-id`.
- **Audit & Nén ngữ cảnh:** `audit_<medium|high>.db` cô lập theo quyền (`events`, `trace`, `stats`, tự che bí mật/clipboard, `10,000` sự kiện / `14` ngày) + `compact`, `list_archives`, `recall_context` (không cần API key, phân trang `6,000` ký tự).

## Cài Đặt & Gỡ Bỏ Nhanh

```powershell
# Cài 1 dòng không cần Admin (tự tải uv + Python 3.12 + .venv + liên kết skill + daemon)
irm https://raw.githubusercontent.com/Daosi-dev/agent-eye/main/install.ps1 | iex

# Clone cục bộ (hoặc nhấp đúp install.bat):
git clone https://github.com/Daosi-dev/agent-eye.git && cd agent-eye
powershell -ExecutionPolicy Bypass -File .\install.ps1   # -AllAgents -Dev -NoDaemon -InstallDir -SkipVerify -DryRun

# Gỡ cài đặt sạch (dừng daemon/HUD/tray, gỡ junction & xóa DB audit/idempotency/archives):
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 # -RemoveVenv -PurgeProfile -DryRun
```

`install.ps1` bỏ qua stub Python của Microsoft Store, tạo `.venv`, cài `agent-eye` / `antigravity-control`, tạo khóa ACL `session_<medium|high>.key`, liên kết `~/.gemini/config/skills/` & `~/.agents/skills/` (`-AllAgents` thêm `~/.claude/skills/`), bật daemon, chạy `doctor` và in sẵn JSON `mcpServers`.

## Khay Hệ Thống (System Tray) & Debug HUD

<table>
<tr>
<td width="76" align="center"><img src="media/agent-eye-icon.svg" alt="Biểu tượng Agent-Eye" width="52" height="52" /></td>
<td><strong>Win32 System Tray (<code>scripts/tray_icon.py</code>)</strong> — thuần <code>ctypes</code> <code>Shell_NotifyIconW</code>, ~0% CPU nhàn rỗi, tooltip trạng thái/mức quyền/cổng daemon, tự phục hồi <code>TaskbarCreated</code>, bong bóng Doctor <code>NIF_INFO</code> và nút bật/tắt Debug HUD (<code>Ctrl+Alt+H</code>, 0% GPU/CPU khi tắt).</td>
</tr>
</table>

```powershell
.\.venv\Scripts\agent-eye.exe tray start     # start | status | stop (hoặc: hud on|off|demo)
```

## Quy Trình Nhanh

> Tài liệu cho AI Agent: [`SKILL.md`](SKILL.md) · [`references/browser-cdp.md`](references/browser-cdp.md) · [`references/desktop-uia-vision.md`](references/desktop-uia-vision.md) · [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md)

```powershell
# Tầng 1 CDP: duyệt web ngầm & theo dõi tải xuống
agent-eye open_browser --url "https://example.com" --port 9222
agent-eye snapshot --mode dom --compact                     # trả state_id + b1..bN
agent-eye fill --ref b3 --text "Xin chào Agent-Eye!" --enter
agent-eye downloads list                                    # list | status | progress | set_dir --dir <path>

# Tầng 2 UIA / Tầng 2.5 OCR / Tầng 3 Vision
agent-eye snapshot --mode tree --window "Notepad" --compact
agent-eye uia_action --ref e4 --op invoke                   # toggle|select|expand|set_text|set_value|focus|scroll_*
agent-eye click --text "Export" --title "CapCut"
agent-eye snapshot --mode vision --monitor 0 --include-cursor

# Tầng 5 terminal, tệp an toàn, audit, nén ngữ cảnh & batch
agent-eye terminal_run --command "pytest -q" --background   # -> operation_id (op_status / op_cancel)
agent-eye file_write --path "notes.md" --content "v3 ready" --overwrite
agent-eye events --limit 25 --cmd click
agent-eye compact --objective "Hoàn tất v3.0.0"             # -> archive_id (recall_context)
agent-eye batch --steps-file ".\steps.json"
```

## An Toàn, UAC & Nâng Cấp v2.2 → v3.0

- **Cô lập Localhost & UAC:** Daemon lắng nghe `127.0.0.1` (`hmac.compare_digest`). Phiên thường và Admin tách biệt `daemon_<medium|high>.json`, `session_*.key`, `audit_*.db`, `idempotency_*.db` và `archives_*/`. Nhắm vào cửa sổ Admin từ phiên thường trả `ELEVATION_REQUIRED` (mã `2`) → chạy `scripts\open_elevated_shell.ps1`.
- **Dừng bắt buộc:** Phát hiện CAPTCHA/Turnstile/reCAPTCHA/hCaptcha (`HUMAN_HANDOFF_REQUIRED`, mã `2`), nhường quyền khi di chuột thật hoặc `Ctrl+Alt+Esc` (`USER_INTERRUPT`, mã `2`), tự nhả phím/chuột LIFO (`HeldInputLedger`), chặn `close` tiến trình hệ thống (`PROTECTED_PROCESS`) và phím tắt nguy hiểm trừ khi có `--force` (`BLOCKED_SHORTCUT`).
- **Nâng cấp v2.2 → v3.0:** Đọc `data` / `error: {code, message, retryable, uncertain, details}` (thay dict phẳng cũ); xử lý mã thoát `2` (dừng) & `3` (chụp lại/kiểm tra); dùng `--state-id`, `--idempotency-key`, `--overwrite`; chuyển sang `agent-eye mcp --mode full|lazy`. Chi tiết: [`references/batch-and-troubleshooting.md`](references/batch-and-troubleshooting.md).

## Cấu Trúc Mô-Đun & Phát Triển

Mã nguồn được tách gọn sau các facade mỏng: `scripts/router/` (định tuyến & fallback), `scripts/mcp/` (BM25 & stdio server), `scripts/engines/browser/` (CDP pool, DOM, downloads/context), `scripts/engines/uia/` (cache & pattern `CUIAutomation8`), và `scripts/engines/terminal/` (cây tiến trình & tệp an toàn).

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe -m motion_studio.render_launch_film --out media\agent-eye-launch-v4-60fps.mp4
```

Maintainer: [`docs/GITHUB_SEO_CHECKLIST.md`](docs/GITHUB_SEO_CHECKLIST.md) · [`docs/VIDEO_HOSTING.md`](docs/VIDEO_HOSTING.md) · Giấy phép [MIT](LICENSE).
