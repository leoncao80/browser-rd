# Roadmap

Priorities agreed for the releases below. All planned items are implemented; see `CHANGELOG.md` for details.

## v0.2

1. ~~**File transfer**~~ — implemented (`--files`, `--files-dir`, `--files-max-mb`; `GET /api/files`, `POST /api/files/upload`, `GET /api/files/download`; 「文件」panel in the client)
   - ~~Browser upload/download with explicit allow-listed directories on the agent.~~
   - ~~Size limits, filename sanitization, progress display, opt-in enable flag.~~
2. ~~**Multi-display**~~ — implemented
   - ~~Enumerate monitors on Linux X11 (RandR 1.5/1.2/xrandr) and Windows (EnumDisplayMonitors).~~
   - ~~Protocol + UI display selector (toolbar `select` shown when >1 monitor); correct per-display input/cursor coordinate mapping.~~
3. ~~Clipboard/file privacy controls (optional disable flags) and configuration file precedence (CLI > env > config.json).~~ — implemented (`--no-clipboard`, `--no-clipboard-read`, `--no-clipboard-write`, `--no-files`; `docs/CONFIG.md`)

## v0.3

- ~~Wayland support via xdg-desktop-portal ScreenCast + PipeWire~~ — `PortalCapture` (portal + GStreamer `pipewiresrc`), `WaylandInput` (dotool/ydotool/wtype/wl-clipboard, XWayland fallback), `--backend auto|x11|wayland`.
- ~~Configurable per-device tokens, audit logging (local, opt-in)~~ — `--device-token LABEL=TOKEN` / `device_tokens`, derived per-token cookies, `--audit` JSONL log.
- ~~Optional IPv6/TLS helpers and packagings; third-party integrations~~ — `--ipv6`, native TLS (`--tls-cert`/`--tls-key`), `deploy/tls/gen-selfsigned.sh`, `pyproject.toml`, `deploy/docker/`, `deploy/Caddyfile.example`, `docs/PACKAGING.md`.

## v0.4

- ~~Wayland portal `restore_token` persistence (approve the screen-share dialog once; stale tokens auto-retried) and correct relative pointer motion (`mousemove dx dy`).~~
- ~~Audit log rotation (`--audit-max-mb`, `--audit-keep`), CLI `--version`, installer flags for the v0.2/v0.3 features (`deploy/install.sh`, `deploy/windows/install.ps1`).~~

## v0.5

- ~~One-flag self-signed TLS (`--tls-selfsigned`): auto-generate/reuse `~/.config/rd-agent/tls/{cert,key}.pem` with SANs for localhost/hostname/LAN IPv4+IPv6; `Secure` cookies and `https://` in `--print-url`.~~
- ~~Cross-platform CI hardening: Windows-safe unit tests (patched WinInput, OS-aware backend assertions, IS_WIN-independent Wayland tests).~~
- ~~Windows system audio (WASAPI loopback via ctypes, no extra dependency), with probe/error reporting and resampling to the protocol PCM format (`tests/test_audio.py`).~~
- ~~Automated repository consistency checks (`tests/test_repo.py`): markdown links, version unification (agent/pyproject/CHANGELOG/PROTOCOL/SECURITY), CI/CONTRIBUTING/README test listings, config example vs docs, shell syntax, deploy templates; roadmap items all completed.~~

Not planned: built-in public relay/account cloud, telemetry, auto-update service.
