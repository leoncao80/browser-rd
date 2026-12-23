# Security Policy

browser-rd is a remote-control agent: security reports are taken seriously. Please **do not** open a public issue with exploit details. Use GitHub's private vulnerability reporting ("Security" tab → "Report a vulnerability") or contact the maintainer privately, and allow time for a fix before disclosure.

Supported version: the latest release (currently `0.5.x`).

## Threat model

- **Authentication**: a long random token (0600 file, generated at first start) is required for pages and APIs. Optional per-device tokens (`--device-token LABEL=TOKEN` / `device_tokens`) authenticate the same way and are individually revocable; each credential has its own derived session cookie and audit label. `/ws` additionally requires a same-origin `Origin` header (or an origin in `RD_ALLOWED_ORIGINS`) to block cross-site WebSocket hijacking. `?token=` is only accepted for initial page requests; WebSocket auth uses an HttpOnly session cookie derived from a per-process secret, or `Authorization: Bearer`. Failed attempts are rate-limited per IP (429 after 30 failures within 10 minutes). A 6-digit one-time confirmation code (default on) is required when `RD_CONFIRM=1`.
- **Transport**: by default the agent serves plain HTTP, which is acceptable only on `127.0.0.1`, a trusted LAN, or inside Tailscale. For public exposure, terminate TLS in front of the agent (nginx/Caddy/frp) and ensure `X-Forwarded-Proto: https`, or enable native TLS with `--tls-cert`/`--tls-key` or `--tls-selfsigned` (TLS 1.2+, session cookie gets `Secure` automatically).
- **Clipboard and input**: clipboard text, keyboard, mouse, and scroll messages are treated purely as data. No text is executed as code. Logs do not contain screen frames or clipboard contents. Clipboard linkage can be disabled per direction (`--no-clipboard`, `--no-clipboard-read`, `--no-clipboard-write`); file transfer is opt-in and limited to allow-listed directories.
- **Audit logging**: `--audit` is opt-in and writes local JSON Lines (mode 0600, rotated by `--audit-max-mb`/`--audit-keep`) with metadata only (timestamp, event, token label, peer IP, file paths/sizes, clipboard character count) — never tokens, clipboard text, or file contents.
- **WebSocket limits**: messages and fragmented messages are capped at 1 MiB; oversized messages close the connection.
- **Static files**: only an explicit extension whitelist without path separators is served; paths containing `..`, `\`, or `%` are rejected.
- **Obvious boundaries**: a compromised browser or token grants full control of the controlled desktop; lock screens/UAC windows may restrict capture or input injection depending on the OS configuration.

## Hardening checklist for operators

- Keep the token file `0600`; rotate it if it may have leaked (restart invalidates all sessions).
- Prefer Tailscale/LAN access over exposing the port to the public internet; if public, put TLS in front and consider Tailscale Serve / an authenticated proxy.
- Turn confirmation code off (`--no-confirm`) only on trusted networks.
- Keep `config/devices.json` out of git; never commit tokens, certificates, or private keys.
- Use per-device tokens for automation/phones instead of sharing the master token; revoke by editing config/CLI and restarting.
- On Wayland, screen capture is granted through the desktop portal dialog; review the selected source and keep `config.json`/token files private to your user.
