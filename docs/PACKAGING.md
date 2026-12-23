# Packaging, TLS, IPv6, and third-party integrations

browser-rd stays a single-file Python agent (`agent.py`) with a static browser client. The templates below are optional wrappers.

## systemd --user (Linux X11 / Wayland)

`deploy/systemd/rd-agent.service` is the reference unit; `./deploy/install.sh` writes it to `~/.config/systemd/user/rd-agent.service`.

For Wayland sessions the agent must run inside the graphical session (same user, `WAYLAND_DISPLAY`, and D-Bus session bus available) so the xdg-desktop-portal permission dialog can appear:

```ini
[Service]
Environment=XDG_SESSION_TYPE=wayland
Environment=WAYLAND_DISPLAY=wayland-0
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus
ExecStart=/usr/bin/python3 /path/to/browser-rd/agent.py --backend wayland
```

Requirements for Wayland: `xdg-desktop-portal` + a backend (`xdg-desktop-portal-gnome` / `-kde` / `-wlr`), `gst-launch-1.0` + `gstreamer1.0-pipewire` (`gstreamer1.0-plugins-base`), and for input injection `dotool` (recommended) or `ydotool`; text input uses `wtype` when present; clipboard uses `wl-clipboard` (`wl-copy`/`wl-paste`). Without `dotool`/`ydotool`, input falls back to XWayland and only reaches X11 apps. The portal `restore_token` is persisted in `~/.config/rd-agent/wayland-restore-token` (0600) so you only approve the screen-share dialog once per token; delete the file to force re-approval.

## pip / pyproject

`pyproject.toml` exposes a `browser-rd-agent` console script:

```bash
python3 -m pip install --user -e .          # editable install from the repo (recommended)
browser-rd-agent --help
python3 -m pip install --user .             # wheel install; static assets go to <prefix>/share/browser-rd
browser-rd-agent --port 8797
```

Editable installs keep `static/` next to `agent.py`. For non-editable installs the agent looks for `share/browser-rd/static` under `sys.prefix`.

## Docker (Linux X11 host)

`deploy/docker/Dockerfile` and `deploy/docker/docker-compose.yml` run the agent in a container against the host X11 socket:

```bash
docker compose -f deploy/docker/docker-compose.yml up -d --build
```

The compose file uses `network_mode: host` so the agent still binds `127.0.0.1:8797`, mounts `/tmp/.X11-unix`, `~/.Xauthority`, and persists `~/.config/rd-agent` (token/config) and `~/.cache/rd-agent` (logs/audit). X11 only — Wayland portal/DBus is not passed through.

## Windows

`deploy/windows/install.ps1` checks Python, installs dependencies, creates the token, and registers a logon scheduled task (`-Lan`, `-NoConfirm`, `-Files`, `-Audit`, `-Ipv6`, `-Backend`). All config/env flags from `docs/CONFIG.md` work the same way.

On Linux, `deploy/install.sh --help` shows the matching flags (`--files`, `--files-dir DIR`, `--audit`, `--ipv6`, `--backend`, `--device-token LABEL=TOKEN`).

## Native TLS (`--tls-cert` / `--tls-key`)

The agent can terminate TLS itself with Python's `ssl` module:

```bash
./deploy/tls/gen-selfsigned.sh ~/.config/rd-agent/tls 192.168.1.20 myhost.local
python3 agent.py --tls-cert ~/.config/rd-agent/tls/cert.pem \
                 --tls-key  ~/.config/rd-agent/tls/key.pem --lan
```

- `--tls-selfsigned` (`RD_TLS_SELF_SIGNED=1`, config `tls_selfsigned`) generates or reuses a self-signed pair in `~/.config/rd-agent/tls/` when `--tls-cert`/`--tls-key` are not set, including SANs for localhost, hostname, and detected LAN IPv4/IPv6 addresses.
- `make_cookie` adds `Secure` automatically when TLS is enabled (also when `X-Forwarded-Proto: https` is present).
- `--print-url` prints `https://` links when TLS cert/key are configured.
- The self-signed script is for LAN/Tailscale convenience (browsers warn until the cert is trusted). For a publicly trusted certificate prefer Tailscale Serve (`docs/SELF_HOSTING.md` §3b), `deploy/Caddyfile.example`, or the nginx + frp template.

## IPv6

- `--ipv6` / `RD_IPV6=1` / `"ipv6": true` binds `::` (when bind was `127.0.0.1` or `0.0.0.0`), on Linux typically dual-stack.
- Startup prints global IPv6 URLs (`http://[addr]:8797/`); `/api/info` exposes `lan6`.
- Reverse proxies (nginx `listen [::]:443;`, Caddy) handle IPv6 termination independently of the agent bind.

## Third-party integrations

- **Reverse proxies / tunnels**: `deploy/nginx.example.conf`, `deploy/frpc.example.toml`, `deploy/Caddyfile.example`, Tailscale Serve (docs/SELF_HOSTING.md).
- **Per-device tokens for automation**: `--device-token phone=<token>` (or `device_tokens` in config / `RD_DEVICE_TOKENS`) lets scripts and devices use distinct credentials; requests are attributed by label in the audit log. Use `Authorization: Bearer <device-token>` for API/automation; per-device tokens are never printed by `/api/info` or `/api/devices`.
- **Audit log shipping**: `--audit` writes JSON Lines to `~/.cache/rd-agent/audit.log` (mode 0600, rotated at `--audit-max-mb` with `--audit-keep` backups) with events `start`, `auth_fail`, `ws_connect`, `ws_close`, `confirm_ok`, `confirm_denied`, `file_upload`, `file_download`, `clipboard_write`, `clipboard_write_denied`, `clipboard_read_denied`, `screen_select`. Each line has `ts`, `event`, `actor` (token label), `ip`, and event-specific fields (never tokens, clipboard text, or file contents). Ingest with Filebeat/Vector/Promtail, or add a systemd `ExecStartPost` / cron `cp` to your SIEM.
- **HTTP API**: `/api/ping`, `/api/info`, `/api/devices`, `/api/files*` with Bearer tokens (see `docs/PROTOCOL.md`) — easy to script from Home Assistant, n8n, monitoring checks, etc.
