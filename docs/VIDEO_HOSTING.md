# GitHub README Inline Video & Showcase Hosting Guide

This note explains why raw `.mp4` links inside a GitHub repository force a file download, how `Agent-Eye` (`antigravity-human-control`) solves both **inline README preview** and **60fps stereo playback**, and the optional 15-second step to enable GitHub's native `<video>` player with audio directly inside `README.md`.

---

## 1. Why `github.com/.../raw/main/*.mp4` Forces a Download

When a README links to or embeds a repository `.mp4` via GitHub's raw URL:

```text
https://github.com/Daosi-dev/agent-eye/raw/main/media/agent-eye-launch-v3-60fps.mp4
  -> 302 redirect to raw.githubusercontent.com
  -> Content-Type: application/octet-stream
  -> X-Content-Type-Options: nosniff
```

Two GitHub restrictions apply simultaneously:
1. **Direct click forces download:** Because `raw.githubusercontent.com` serves `.mp4` as `application/octet-stream` with `nosniff`, browsers download the file to disk instead of playing it in-tab.
2. **Markdown sanitizes custom `<video>` tags:** GitHub Flavored Markdown (GFM) strips raw `<video src="...">` HTML tags pointing to repository paths or external CDNs. GitHub only renders native inline video players for URLs hosted on `github.com/user-attachments/assets/...` (GitHub's drag-and-drop CDN).

---

## 2. How `Agent-Eye` Solves Both Preview & 60fps Stereo Playback

We ship a two-layer media setup that works out of the box with zero external SaaS dependencies:

| Layer | File / URL | Role | Behavior |
| :--- | :--- | :--- | :--- |
| **Inline Autoplay Preview** | [`media/agent-eye-preview.webp`](../media/agent-eye-preview.webp) | Embedded directly in `README.md` (`![...](media/agent-eye-preview.webp)`) | Auto-plays smoothly inline (`960×540`, `20fps`, `32.0s`, `2.45 MB`, infinite loop) inside GitHub Markdown on every page load—zero clicks, zero download prompt, safely under GitHub Camo's 5 MB proxy limit. |
| **Full 60fps Stereo Player** | [`docs/index.html`](index.html) → `https://daosi-dev.github.io/agent-eye/` | Click-through destination from the README preview | Instant HTML5 `<video controls playsinline>` player streaming the full 1080p 60fps 48kHz stereo MP4 (6.22 MB) via jsDelivr (`Content-Type: video/mp4`, `Accept-Ranges: bytes`) with local `../media/` fallback. |
| **Fast Poster Image** | [`media/agent-eye-poster-opt.jpg`](../media/agent-eye-poster-opt.jpg) | HTML5 `<video poster="...">` thumbnail | Lightweight 1920×1080 4:4:4 JPEG (133 KB vs. 1.62 MB lossless PNG) for instant first-paint before playback starts. |

### Enabling GitHub Pages (`docs/`)

To activate `https://daosi-dev.github.io/agent-eye/` once merged to `main`:
1. Open **Repository Settings → Pages**.
2. Under **Build and deployment → Source**, choose **Deploy from a branch**.
3. Select branch **`main`** and folder **`/docs`**, then click **Save**.

---

## 3. Optional (15-Second Step): Native GitHub `<video>` Player with Audio in `README.md`

If the repository owner also wants GitHub's built-in inline `<video>` player (with play/pause, scrubber, fullscreen, and 48kHz stereo audio) directly inside `README.md`:

1. Open any new **Issue** or **Pull Request** draft box (or edit `README.md` in GitHub's web editor) on `https://github.com/Daosi-dev/agent-eye`.
2. **Drag and drop** `media/agent-eye-launch-v3-60fps.mp4` (6.2 MB) into the text area.
3. Wait ~3 seconds for GitHub to upload it and generate a native attachment URL:
   ```markdown
   https://github.com/user-attachments/assets/<generated-uuid>
   ```
4. Copy that URL (you do **not** need to submit the draft issue) and paste it on its own line in `README.md` (and `README.vi.md`). GitHub automatically expands bare `https://github.com/user-attachments/assets/...` video URLs into a native HTML5 `<video>` player with sound.

> **Tip:** Keep `media/agent-eye-preview.webp` and `docs/index.html` even if you add a `user-attachments` URL—external Markdown renderers, local IDE previews, and npm/PyPI/GitHub Pages viewers still render the animated WebP and HTML5 player cleanly.

---

## 4. Re-generating the Animated WebP Preview

If you update `media/agent-eye-launch-v3-60fps.mp4` via `motion_studio/render_launch_film.py`, re-generate the inline WebP preview with `ffmpeg` (`libwebp_anim`):

```powershell
ffmpeg -y -i media/agent-eye-launch-v3-60fps.mp4 `
  -vf "fps=20,scale=960:540:flags=lanczos" `
  -c:v libwebp_anim -lossless 0 -compression_level 5 -quality 82 -loop 0 -an `
  media/agent-eye-preview.webp
```

Ensure the output stays **strictly ≤ 4.5 MB** so GitHub's Camo image proxy never rejects or times out on the animation.
