# Roadmap

Priorities agreed for the next releases (Wayland is intentionally later):

## v0.2

1. ~~**File transfer**~~ — implemented (`--files`, `--files-dir`, `--files-max-mb`; `GET /api/files`, `POST /api/files/upload`, `GET /api/files/download`; 「文件」panel in the client)
   - ~~Browser upload/download with explicit allow-listed directories on the agent.~~
   - ~~Size limits, filename sanitization, progress display, opt-in enable flag.~~
2. ~~**Multi-display**~~ — implemented
   - ~~Enumerate monitors on Linux X11 (RandR 1.5/1.2/xrandr) and Windows (EnumDisplayMonitors).~~
   - ~~Protocol + UI display selector (toolbar `select` shown when >1 monitor); correct per-display input/cursor coordinate mapping.~~
3. ~~Clipboard/file privacy controls (optional disable flags) and configuration file precedence (CLI > env > config.json).~~ — implemented (`--no-clipboard`, `--no-clipboard-read`, `--no-clipboard-write`, `--no-files`; `docs/CONFIG.md`)

## v0.3+

- Wayland support via xdg-desktop-portal ScreenCast + PipeWire (and remote input strategy).
- Configurable per-device tokens, audit logging (local, opt-in).
- Optional IPv6/TLS helpers and packagings; third-party integrations.

Not planned: built-in public relay/account cloud, telemetry, auto-update service.
