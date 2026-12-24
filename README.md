# browser-rd

**Self-hosted remote desktop in your browser.** Run one Python agent on the controlled machine, open a web page on any phone/tablet/PC, and control it over LAN, Tailscale, or your own HTTPS reverse proxy. No accounts, no vendor relay, no telemetry.

- Browser client: desktop and mobile (touch gestures, pinch zoom, on-screen scroll wheel, soft keyboard)
- Controlled host: Linux X11 (Python + Xlib/XTEST), Linux Wayland (xdg-desktop-portal ScreenCast + PipeWire, dotool/ydotool), and Windows 10 (ctypes SendInput)
- Transport: WebSocket over HTTP(S); no third-party server or account required
- Self-host everything: token auth (master + per-device tokens), optional native TLS or reverse proxy, optional audit log, optional 6-digit confirmation code, adaptive JPEG/PNG delta encoding

[中文说明](README.zh-CN.md)

## Quick start (controlled host)

Requirements: Python 3.10+, Pillow, numpy; Linux also needs `python-xlib`, `xclip`, `xdotool`, `ffmpeg` (and optionally `opencv-python-headless` for faster encoding).

```bash
git clone https://github.com/<you>/browser-rd.git
cd browser-rd
cp config/devices.example.json config/devices.json   # optional device list for /devices
./deploy/install.sh                                   # Linux X11: systemd --user service
```

Or run the agent directly in the foreground:

```bash
./run.sh                         # same as: python3 agent.py, listens on 127.0.0.1:8797 (default, safe)
./run.sh --lan                   # also listen on 0.0.0.0 (trusted LAN / Tailscale only)
python3 agent.py --print-url     # print URLs including the token (not logged)
```

On first start the agent generates `~/.config/rd-agent/token` (mode 0600). Open `http://127.0.0.1:8797/` on the controlled host, or `http://<host-ip>:8797/` if you enabled `--lan`; enter the token once and a session cookie is stored. `--print-url` prints links containing the token when you need them; avoid pasting them into logs.

Windows 10/11:

```powershell
git clone https://github.com/<you>/browser-rd.git
cd browser-rd
.\deploy\windows\install.ps1          # checks Python, installs deps, registers logon task
```

See [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md) for LAN, Tailscale, and public HTTPS (nginx + frp) recipes.

### File transfer (opt-in)

File transfer is **off by default**. Enable it explicitly and restrict it to allow-listed directories:

```bash
python3 agent.py --files --files-dir ~/rd-files            # single root (default ~/rd-files)
python3 agent.py --files --files-dir ~/Downloads --files-dir ~/Documents --files-max-mb 512
# or: RD_FILES=1 RD_FILES_DIRS="$HOME/Downloads:$HOME/Documents" RD_FILES_MAX_MB=512 python3 agent.py
```

When enabled, a 「文件」/ Files button appears in the client toolbar for browsing the allowed roots, downloading files, and uploading files (with progress and overwrite confirmation). Size limit defaults to 256 MiB per upload; filenames are sanitized, directory traversal and symlink escapes are rejected, and uploads are written atomically.

## Security defaults

- Binds `127.0.0.1:8797` by default. Use `--lan` (`RD_LAN=1`) only on a trusted LAN/Tailscale network; HTTP is **not encrypted**.
- Connection confirmation code is **on by default** (`RD_CONFIRM=1`). Disable only on a trusted network with `--no-confirm`.
- File transfer is **off by default** (`--files` to enable) and limited to `--files-dir` allow-listed roots with a per-file size cap.
- Clipboard linkage can be disabled or restricted in each direction: `--no-clipboard`, `--no-clipboard-read`, `--no-clipboard-write` (or `clipboard`, `clipboard_read`, `clipboard_write` in config).
- Configuration precedence is **CLI > environment variables > `~/.config/rd-agent/config.json`**; see [docs/CONFIG.md](docs/CONFIG.md) and `config/config.example.json`.
- Tokens are compared in constant time; login failures are rate-limited per IP; WS messages are capped at 1 MiB.
- WebSocket handshakes require a same-origin `Origin` header (or one listed in `RD_ALLOWED_ORIGINS`). `?token=` is only accepted for the initial page request; WebSocket auth uses an HttpOnly derived session cookie or `Authorization: Bearer`.
- The session cookie is derived from a per-process secret, not the raw token, and gains `Secure` behind an HTTPS reverse proxy (`X-Forwarded-Proto: https`).
- `/api/ping` only returns `{"ok":true,"ver":"..."}`; device details require authentication.
- Startup output never prints the token; the token is also not written to logs.

See [SECURITY.md](SECURITY.md) for threat model and reporting.

## Your browser needs a secure context for clipboard sync

Automatic two-way clipboard sync uses `navigator.clipboard`, which browsers only expose in secure contexts (`https://` or `localhost`). Over plain `http://192.0.2.10:8797` you can still sync clipboard text via the **Clipboard** button / paste dialog (paste once and it is sent to the controlled host). Use HTTPS (e.g. Tailscale Serve or your own reverse proxy) for fully automatic sync.

## Highlights

- Fast adaptive streaming: changed 64x64 blocks, PNG for small text/UI regions, JPEG for motion, bandwidth budget + congestion control, idle low-fps mode
- Low-latency input: XTEST (X11) / SendInput (Windows), pointer coalescing, scroll wheel with accumulation, cursor shape sync (arrow/hand/text/resize)
- Mobile UX: touchpad and direct-touch modes, pinch zoom/pan, floating draggable scroll wheel strip, soft keyboard with IME composition, on-screen modifier keys
- Audio: Linux PulseAudio/PipeWire monitor (`parec`) or Windows WASAPI loopback (pure ctypes, no extra dependency), streamed as WebSocket binary type 3 (PCM s16le)
- Clipboard linkage: remote changes pushed to controllers; controlled host polling pushes changes back; clipboard fallbacks for HTTP contexts
- Optional file transfer (opt-in `--files`): allow-listed directories, browser upload/download with progress, size limits, filename sanitization, atomic writes, HTTP Range downloads
- Multi-display: enumerates monitors on Linux X11 (RandR) and Windows, toolbar display selector, per-monitor capture and input/cursor coordinate mapping
- Wayland (auto-detected): portal ScreenCast + PipeWire capture, dotool/ydotool/wtype/wl-clipboard input/clipboard with XWayland fallback
- Access & operations: per-device tokens (`--device-token LABEL=TOKEN`), opt-in rotating JSONL audit log (`--audit`, `--audit-max-mb`, `--audit-keep`), IPv6 (`--ipv6`), native TLS (`--tls-cert`/`--tls-key`, one-flag `--tls-selfsigned`), Caddy/Docker/pip packaging, `--version`
- Optional audio (Linux `parec` / Windows WASAPI loopback), TOTP-free 6-digit confirmation code shown as desktop notification

## Limitations (v0.5)

- **Wayland** is supported via xdg-desktop-portal ScreenCast + PipeWire (needs PyGObject, GStreamer pipewiresrc; input needs dotool/ydotool; the pointer is embedded in the captured frames, so remote cursor position/shape sync is unavailable; XWayland fallback only reaches X11 apps).
- Windows 10 is the tested Windows target; UAC-elevated windows may capture as black, and post-login/lock screen requires a dedicated interaction evaluation.
- No built-in public relay/account service, no auto-update.
- Plain HTTP is unencrypted: use it only on LAN/Tailscale, or enable native TLS (`--tls-selfsigned` or `--tls-cert`/`--tls-key`) or a TLS reverse proxy.

## Documentation

- [docs/PROTOCOL.md](docs/PROTOCOL.md) — HTTP endpoints, WebSocket auth, binary frame and JSON message formats
- [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md) — LAN, Tailscale, nginx + frp + TLS deployment templates
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — capture, encoding, bandwidth adaptation, input pipeline
- [docs/CONFIG.md](docs/CONFIG.md) — config file, precedence, privacy switches, per-device tokens, audit log
- [docs/PACKAGING.md](docs/PACKAGING.md) — pip/Docker/systemd packaging, native TLS, IPv6, third-party integrations
- [docs/ROADMAP.md](docs/ROADMAP.md) — next features (Wayland, per-device tokens, audit logging)
- [SECURITY.md](SECURITY.md) — threat model and reporting
- [CONTRIBUTING.md](CONTRIBUTING.md) — development and test commands
- [CHANGELOG.md](CHANGELOG.md) — release history

## Tests

```bash
python3 -m py_compile agent.py
python3 tests/test_security.py        # HTTP/WS auth, Origin, cookie, limits (no X11 needed)
python3 tests/test_files.py           # file transfer: allow-list, traversal, upload/download (no X11 needed)
python3 tests/test_display.py         # multi-display: enumeration, switching, coordinate mapping (no X11 needed)
python3 tests/test_config.py          # config precedence, clipboard privacy switches (no X11 needed)
python3 tests/test_wayland.py         # Wayland backend/portal/pipeline/input helpers (no Wayland needed)
python3 tests/test_access.py          # device tokens, audit log, IPv6/TLS config (no X11 needed)
python3 tests/test_ops.py             # audit rotation, --version, rotation config (no X11 needed)
python3 tests/test_audio.py           # Windows WASAPI format/resample/convert, audio subscribe + failure (no sound card needed)
python3 tests/test_repo.py            # docs links, version/CI/config consistency, shell syntax
python3 tests/ws_test.py http://127.0.0.1:8797   # live smoke test (needs a running agent + token)
```

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Inspired by NoMachine's local-cursor prediction and Other remote-desktop projects; no third-party code was copied.
