# Changelog

All notable changes to browser-rd are documented here. The project follows semantic versioning from `0.1.0`.

## 0.2.0 — 2026-12-24

### Added

- Privacy controls and configuration precedence (v0.2 roadmap item 3):
  - Clipboard switches: `--no-clipboard` (master), `--no-clipboard-read` (host → controller), `--no-clipboard-write` (controller → host); env `RD_CLIPBOARD`, `RD_CLIPBOARD_READ`, `RD_CLIPBOARD_WRITE`; config keys `clipboard`, `clipboard_read`, `clipboard_write`. Rejected clipboard requests return `{"t":"clip","text":"","err":"..."}`; `hello` advertises `clipboard`, `clip_read`, `clip_write` and the browser UI/handlers respect them.
  - JSON config file (`--config`, `RD_CONFIG`, default `~/.config/rd-agent/config.json`) with precedence **CLI > environment variables > config.json > defaults**; malformed files are ignored with a log warning. Example at `config/config.example.json`, docs at `docs/CONFIG.md`.
  - Boolean flags now accept `--no-*` counterparts (`--no-files`, `--no-lan`, `--no-clipboard-*`) so CLI/env can override a config file.
  - Tests: `tests/test_config.py` covers precedence, invalid config handling, env/CLI overrides, and all clipboard privacy combinations.
- Multi-display support (v0.2 roadmap item 2):
  - Agent enumerates monitors on Linux X11 (RandR 1.5 `GetMonitors`, RandR 1.2 CRTC fallback, `xrandr --listmonitors` CLI) and Windows (`EnumDisplayMonitors`), reporting `disp` + `monitors` in `hello`.
  - Capture classes (`XShmCapture`, `FfmpegCapture`, `WinCapture`) capture only the selected monitor region; the stream worker rebuilds capture on display switch.
  - Input coordinates are translated from monitor-relative to virtual-desktop coordinates (XTEST on X11, normalized virtual-desktop `SendInput` on Windows); cursor `cur` messages are translated back to monitor-relative.
  - Protocol/UI: `{"t":"screen","i":N}` works on all platforms, server broadcasts `{"t":"screen","w","h","i","monitors"}` with a full-frame resync; toolbar display selector appears when more than one monitor exists.
  - Tests: `tests/test_display.py` covers enumeration fallback, monitor switch broadcast, input coordinate mapping and cursor translation.

- File transfer (v0.2 roadmap item 1), opt-in via `--files` / `RD_FILES=1`:
  - Agent: `--files-dir DIR` (repeatable) / `RD_FILES_DIRS` allow-listed roots (default `~/rd-files`), `--files-max-mb` / `RD_FILES_MAX_MB` size limit (default 256 MiB).
  - HTTP API: `GET /api/files` (roots + directory listing), `POST /api/files/upload` (raw body, atomic `.rd-part-*` temp file, `409` unless `overwrite=1`), `GET /api/files/download` (streaming with `Content-Disposition` and single `Range` support).
  - Path safety: absolute paths, `..`, symlink escapes, and drive prefixes rejected via `realpath` + allow-list containment; upload filenames sanitized to a bare basename.
  - Browser client: 「文件」panel with root selector, directory navigation, download links, multi-file upload with progress bar and overwrite confirmation; button only shown when the agent advertises `files` in `hello`.
  - Tests: `tests/test_files.py` covers auth, opt-in 403, listing/download/range, traversal and symlink escape, upload round-trip/sanitization, size limit and overwrite.
- Docs: file transfer endpoints and rules in `docs/PROTOCOL.md`; roadmap and README updates.

## 0.1.0 — 2026-12-24

First public release.

### Added

- Browser client (`static/index.html`) with canvas streaming over WebSocket, desktop mouse/keyboard support, touch modes (touchpad / direct), pinch zoom & pan, draggable floating scroll wheel strip, soft keyboard/IME input, modifier/function key panel, fullscreen mode.
- Controlled-host agent (`agent.py`):
  - Linux X11 capture (MIT-SHM zero-copy, ffmpeg x11grab fallback) and XTEST input injection, cursor shape sync via XFixes/libXfixes.
  - Windows 10 capture via PIL.ImageGrab and input via ctypes SendInput, monitor enumeration.
  - Adaptive delta-block encoding (64x64 blocks, PNG for small text regions, JPEG for motion), per-client bandwidth budget and congestion control, idle low frame rate, still-frame refinement.
  - Bidirectional clipboard linkage (remote polling + controller push, echo prevention, multi-controller sync).
  - Optional Linux audio streaming (PulseAudio/PipeWire monitor, WebSocket binary type 3 PCM).
  - Device list page (`/devices`), login page, 6-digit confirmation code with desktop notification, session cookie auth.
- Security hardening before release:
  - `Origin` validation for `/ws` (same-origin or `RD_ALLOWED_ORIGINS`), 403 on missing/foreign origin.
  - WebSocket accepts only HttpOnly session cookie or Bearer token; `?token=` limited to initial page access.
  - Session cookie derived from per-process secret; `Secure` behind HTTPS reverse proxy.
  - Constant-time token comparison, per-IP failure rate limiting, 1 MiB message limit including fragments.
  - `/api/ping` reduced to `{"ok":true,"ver":"0.1.0"}`; startup logs omit tokens; `--print-url` prints token URLs on demand.
  - Static path traversal rejection.
  - Safe defaults: listens on `127.0.0.1` by default; confirmation code on by default (`--no-confirm` to disable).
- Installer `deploy/install.sh` with flag parsing, `--dry-run`, `--help`, and safe defaults; Windows helper `deploy/windows/install.ps1`.
- Deployment templates: `deploy/systemd/rd-agent.service`, `deploy/nginx.example.conf`, `deploy/frpc.example.toml`, `config/devices.example.json`.
- Tests: `tests/test_security.py` (HTTP/WS auth, Origin, cookie, limits, rate limit) and `tests/ws_test.py` smoke test; GitHub Actions CI.
- Documentation: English and Chinese README, `docs/PROTOCOL.md`, `docs/SELF_HOSTING.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `SECURITY.md`, `CONTRIBUTING.md`.

### Known limitations

- Linux capture requires X11 (Xorg); Wayland is not supported in this release.
- No file transfer yet.
- No multi-display selection UI yet (Windows capture supports selecting a screen internally).
