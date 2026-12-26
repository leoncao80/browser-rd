# Changelog

All notable changes to browser-rd are documented here. The project follows semantic versioning from `0.1.0`.

## 0.5.0 — 2026-12-24

### Added

- Windows audio capture: `AudioWorker` now records the default render endpoint with WASAPI loopback through pure-ctypes COM (`IMMDeviceEnumerator`/`IAudioClient`/`IAudioCaptureClient`, no third-party dependency); mix format is parsed (float32/int16/int32, PCM or `WAVEFORMATEXTENSIBLE`), resampled/downmixed to the protocol `AUDIO_RATE`/`AUDIO_CHANNELS` s16le PCM, silent packets are skipped, and probe/init/device errors are reported to controllers as `audio` `on: 0` with `err` (subscription probes the endpoint first; runtime failures push `on: 0` and unsubscribe). `hello.audio` is now true on Windows.
- Tests: `tests/test_audio.py` (GUID/WAVEFORMATEX parsing, linear resampler, PCM converter, audio support flags, Windows subscribe/failure flows, Windows worker streaming with a fake capture) and README/CI/CONTRIBUTING test listings.
- Tests: `tests/test_display.py` extended with resolution-change monitor refresh, monitor selection fallback, Wayland size probing, and `StreamWorker` capture rebuild on resolution change and on `EOFError`.
- Floating wheel bar (touch/mobile UI): added ◀ / ▶ buttons vertically stacked below the ▼ scroll-down button that send keyboard `ArrowLeft` / `ArrowRight` (`kdown` with `code`, same as the key panel); tap sends one arrow, press-and-hold repeats every 110ms, works with touch and mouse, and the bar still drags/repositions with the updated size fallback.
- `--tls-selfsigned` (`RD_TLS_SELF_SIGNED`, config `tls_selfsigned`): auto-generates or reuses a self-signed certificate/key pair under `~/.config/rd-agent/tls/` using `openssl`, with SANs for `localhost`, hostname, `127.0.0.1`, `::1`, and detected LAN IPv4/IPv6 addresses; key mode 0600, dir 0700. `--print-url` prints `https://` links and cookies get `Secure`.
- Cross-platform CI hardening: unit tests now patch `WinInput` where needed, use OS-aware backend assertions (`win` on Windows), and make Wayland backend-detection tests independent of `IS_WIN`.
- Repository consistency test `tests/test_repo.py`: markdown relative links, version unification across `agent.py`/`pyproject.toml`/`CHANGELOG.md`/`docs/PROTOCOL.md`/`SECURITY.md`, CI/CONTRIBUTING/README test listings, `config/config.example.json` vs `docs/CONFIG.md`, shell script syntax (`bash -n`), deploy template presence, and no unfinished roadmap items.

### Changed

- Capture now auto-refreshes monitor geometry: `StreamWorker` re-enumerates displays every 0.5s (and immediately after a capture failure) and calls `Agent.refresh_monitors()`, which keeps the selected monitor by name (falling back to the primary monitor if it disappeared), updates `w/h`/`monitors`, broadcasts a new `screen` message, marks a full-frame resync, and rebuilds the capture backend (`XShmCapture`/`FfmpegCapture` on Linux X11, `WinCapture` on Windows, `PortalCapture` on Wayland when `wlr-randr` reports a size). Fixes black screen / frozen old-size frames after a resolution or monitor-layout change (e.g. NEC7 `XShmGetImage 失败` retry loop).
- Docs: roadmap reordered chronologically with v0.5 section, `SECURITY.md` supported version tracks the latest 0.5.x, `tests/test_security.py` docstring reference fixed, Wayland/HTTP limitation wording updated to mention embedded cursor and `--tls-selfsigned`.

## 0.4.0 — 2026-12-24

### Added

- Wayland polish:
  - Portal `restore_token` persistence (`~/.config/rd-agent/wayland-restore-token`, 0600, override `RD_WAYLAND_RESTORE_TOKEN`) so the screen-share dialog is only needed once per token; stale tokens are detected, cleared, and retried without one.
  - Relative pointer motion on Wayland now uses `dotool mousemove dx dy` / `ydotool mousemove dx dy` instead of an unanchored absolute position (fixes touchpad-mode pointer jumps).
- Audit log rotation: `--audit-max-mb` (`RD_AUDIT_MAX_MB`, config `audit_max_mb`, default 10 MiB, `0` disables) and `--audit-keep` (`RD_AUDIT_KEEP`, config `audit_keep`, default 5 backups); rotated files are `audit.log.1` … `.N`, mode 0600.
- CLI `--version` prints `browser-rd agent <version>`.
- Installers: `deploy/install.sh` gains `--files`, `--files-dir DIR`, `--audit`, `--backend MODE`, `--ipv6`, `--device-token LABEL=TOKEN`; `deploy/windows/install.ps1` gains `-Files`, `-Audit`, `-Ipv6`, `-Backend`.
- Tests: `tests/test_ops.py` (audit rotation/keep/disabled, `--version`, rotation config precedence); `tests/test_wayland.py` extended with restore-token helpers and relative-motion command assertions.

## 0.3.0 — 2026-12-24

### Added

- Wayland support (v0.3 roadmap item 1):
  - `PortalCapture`: xdg-desktop-portal ScreenCast (CreateSession/SelectSources/Start/OpenPipeWireRemote over GDBus via PyGObject) + GStreamer `pipewiresrc` → BGRx → `fdsink`, reusing the existing diff/encode pipeline.
  - `WaylandInput`: `dotool` (preferred) / `ydotool` pointer + keyboard injection, `wtype` Unicode text, `wl-copy`/`wl-paste` clipboard, XWayland XTEST fallback when no Wayland input tool is installed.
  - `--backend auto|x11|wayland|win` (config `backend`, env `RD_BACKEND`) and Wayland monitor fallback (`wayland_screen_size`), `hello.input` reports `wayland`.
- Access control and audit (v0.3 roadmap item 2):
  - Per-device tokens: `--device-token LABEL=TOKEN` (repeatable), `RD_DEVICE_TOKENS=label=tok,...`, config `device_tokens` (dict/list); each token authenticates HTTP/WS with its own derived session cookie and is labelled in `hello.client` and audit entries.
  - Opt-in local JSONL audit log: `--audit` / `--no-audit`, `--audit-log PATH` (`RD_AUDIT`, `RD_AUDIT_LOG`, config `audit`/`audit_log`, default `~/.cache/rd-agent/audit.log`, mode 0600). Events: start, auth_fail, ws_connect, ws_close, confirm_ok, confirm_denied, file_upload, file_download, clipboard_write, clipboard_write_denied, clipboard_read_denied, screen_select; never logs tokens, clipboard text, or file content.
- Networking/packaging/integrations (v0.3 roadmap item 3):
  - IPv6: `--ipv6` / `RD_IPV6` binds `::`; startup prints IPv6 URLs; `/api/info` adds `lan6`.
  - Native TLS: `--tls-cert` / `--tls-key` (env `RD_TLS_CERT`/`RD_TLS_KEY`, config `tls_cert`/`tls_key`) with automatic `Secure` cookies and `https://` `--print-url`; `deploy/tls/gen-selfsigned.sh` helper.
  - Packaging: `pyproject.toml` (pip/editable install with `browser-rd-agent` entry point and share/browser-rd static assets), `deploy/docker/Dockerfile` + `docker-compose.yml`, `docs/PACKAGING.md`.
  - Third-party integrations: `deploy/Caddyfile.example`, documented Caddy/nginx/frp/Tailscale recipes, per-device tokens for automation, audit log JSONL for SIEM shipping, HTTP API notes.
  - Tests: `tests/test_wayland.py` (backend detection, portal stream parsing, GStreamer pipeline, dotool/wtype/wl-clipboard/fallback input) and `tests/test_access.py` (device tokens + cookies, WS client label, audit log events/privacy/permissions, IPv6 bind, TLS context and Secure cookie, new config precedence).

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
