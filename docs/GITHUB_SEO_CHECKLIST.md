# GitHub Repository SEO, Social Preview & Pages Launch Checklist

Use this ready-to-paste checklist on **`https://github.com/Daosi-dev/agent-eye`** after merging `v2.2.0` to `main` to maximize GitHub Search ranking, Google discoverability, link previews (X/Twitter, Discord, LinkedIn, Slack), and instant 60fps video playback.

---

## 1. Repository "About" Sidebar (`Edit repository details`)

Click the gear icon next to **About** on the right sidebar of `https://github.com/Daosi-dev/agent-eye`:

- **Description** *(313 characters — fits strictly under GitHub's 350-char cap)*:
  ```text
  High-speed 5-tier Windows desktop & browser automation skill for AI agents (Antigravity, Claude Code, Codex CLI, Gemini CLI). Pooled Raw CDP (<18ms DOM), cached CUIAutomation8 UIA, WinRT OCR (~50ms), Outer-Ruler 1000x1000 Vision, Bezier drag, Vietnamese Unicode input, Warm Daemon (<7ms IPC) & native System Tray.
  ```

- **Website**:
  ```text
  https://daosi-dev.github.io/agent-eye/
  ```

- **Topics** *(20 high-intent GitHub topics — exact maximum allowed by GitHub)*:
  ```text
  windows-automation computer-use ai-agent desktop-automation browser-automation chrome-devtools-protocol ui-automation winrt-ocr antigravity claude-code codex-cli gemini-cli agent-skills python windows gui-automation cdp uia vietnamese-ime system-tray
  ```

  Individual checklist of all 20 topics:
  1. `windows-automation`
  2. `computer-use`
  3. `ai-agent`
  4. `desktop-automation`
  5. `browser-automation`
  6. `chrome-devtools-protocol`
  7. `ui-automation`
  8. `winrt-ocr`
  9. `antigravity`
  10. `claude-code`
  11. `codex-cli`
  12. `gemini-cli`
  13. `agent-skills`
  14. `python`
  15. `windows`
  16. `gui-automation`
  17. `cdp`
  18. `uia`
  19. `vietnamese-ime`
  20. `system-tray`

- **Include in the home page**: Keep **Releases** checked (and **Packages** unchecked unless publishing to PyPI/GHCR).

---

## 2. Social Preview Image (1280×640 OpenGraph Card)

1. Open **Settings → General → Social preview**.
2. Click **Edit → Upload an image...**
3. Select [`media/agent-eye-social.png`](../media/agent-eye-social.png) (`1280×640` RGB, Swiss Editorial card featuring the 5-tier latency table and agent strip).
4. Verify the preview card renders crisply when sharing `https://github.com/Daosi-dev/agent-eye` on X/Twitter, Discord, LinkedIn, or Slack.

---

## 3. Enable GitHub Pages (`docs/` → Live 60fps Stereo Launch Player)

1. Open **Settings → Pages**.
2. Under **Build and deployment → Source**, choose **Deploy from a branch**.
3. Set **Branch** to **`main`** and **Folder** to **`/docs`**, then click **Save**.
4. Wait ~1–2 minutes and verify:
   - Live showcase loads at `https://daosi-dev.github.io/agent-eye/`.
   - The 60fps stereo MP4 plays inline without downloading (via jsDelivr `Content-Type: video/mp4`).
   - OpenGraph (`og:image` → `media/agent-eye-social.png`) and JSON-LD (`SoftwareApplication` + `VideoObject`) validate cleanly.

---

## 4. Optional (15-Second Upgrade): Native GitHub `<video>` Player with Sound in README

`README.md` and `README.vi.md` already embed [`media/agent-eye-preview.webp`](../media/agent-eye-preview.webp) (2.45 MB animated WebP that auto-plays smoothly inline with zero download prompts) and link to the full 60fps stereo player on GitHub Pages.

If you also want GitHub's native HTML5 `<video>` player with audio directly inside `README.md`, follow the 15-second `user-attachments` drag-and-drop instructions in [`docs/VIDEO_HOSTING.md`](VIDEO_HOSTING.md).

---

## 5. `v2.2.0` GitHub Release Checklist

When tagging `v2.2.0` on GitHub Releases:
- Tag: `v2.2.0` (matches `pyproject.toml`)
- Title: `Agent-Eye v2.2.0 — Pooled CDP Browser Toolkit, 30× Faster CUIAutomation8 UIA, Zero-Friction Installer & Native System Tray`
- Highlight real measured speedups:
  - Dense UIA snapshot: `15,621 ms (100% timeout)` → **`507 ms`** (~30× faster, zero timeouts)
  - Chrome DOM snapshot (`--mode dom`): **`10.5–17.9 ms`** (~30–50× faster than legacy UIA)
  - Pooled CDP click: `152.8 ms` → **`17–38 ms`** (4–9× faster)
  - 1080p Vision CPU: `291.1 ms` → **`67.9 ms`** (4.29× faster)
  - Zero-friction 1-line installer (`irm ... | iex`) with `WindowsApps` stub rejection & zero-Admin `uv` Python 3.12 bootstrap
  - Native Win32 System Tray companion (`agent-eye tray start`, ~0% idle CPU)
  - Progressive-disclosure `SKILL.md` + `references/` skill architecture
- Confirm CI workflow (`.github/workflows/ci.yml`) is green on `main`.
