# Self-hosting browser-rd

The agent binds `127.0.0.1:8797` by default. Pick one of the access paths below. **Never expose plain HTTP on the public internet**; use HTTPS for public access and ideally for LAN/Tailscale too (browser clipboard auto-sync and `Secure` cookies require a secure context).

## 1. Controlled host installation

### Linux X11 (systemd --user)

```bash
cd browser-rd
./deploy/install.sh --help
./deploy/install.sh                     # safe defaults: 127.0.0.1 + confirmation code on
./deploy/install.sh --lan               # also bind 0.0.0.0 (trusted LAN/Tailscale only)
./deploy/install.sh --dry-run --lan     # print the generated unit without installing
./deploy/install.sh --files --files-dir ~/rd-files --audit   # optional file transfer + audit log
./deploy/install.sh --help              # all flags (--backend, --ipv6, --device-token, ...)
```

Dependencies: `python3 -m pip install -r requirements.txt` plus system tools `xclip`, `xdotool`, `ffmpeg` (and `python3-xlib` or pip `python-xlib`). Optional: `opencv-python-headless` for faster encoding, `pulseaudio-utils`/`pipewire-pulse` for audio capture (`parec`, `pactl`). On Windows no extra dependency is needed for audio: system output is captured with WASAPI loopback via ctypes.

The installer writes `~/.config/systemd/user/rd-agent.service` and starts it. View status/logs:

```bash
systemctl --user status rd-agent
journalctl --user -u rd-agent -f
```

The token lives in `~/.config/rd-agent/token` (mode 0600). Print tokenized URLs without writing them to logs:

```bash
python3 agent.py --print-url
```

### Windows 10/11

```powershell
.\deploy\windows\install.ps1
# optional: -Port 8797 -Lan -NoConfirm -Id my-pc -Name my-pc
```

The script checks Python 3.10+, installs `requirements.txt`, and registers a logon scheduled task named `browser-rd`.

## 2. LAN access

```bash
python3 agent.py --lan
```

Open `http://<lan-ip>:8797/?token=<token>`. Plain HTTP — only on a trusted network. Contributions/copying from the controller to the controlled host still works via the clipboard paste dialog, but automatic clipboard sync requires HTTPS (see §3/§4).

## 3. Tailscale (recommended for remote access)

### 3a. Direct HTTP over Tailscale

With `--lan` (or `RD_LAN=1`), the agent listens on all interfaces including the Tailscale address:

```
http://100.64.0.2:8797/?token=<token>
```

Traffic is encrypted and authenticated by Tailscale's WireGuard layer. `http://` is still not a browser secure context, so automatic clipboard sync is not available on this URL; use the clipboard paste dialog, or enable HTTPS below.

### 3b. HTTPS with Tailscale Serve (trusted cert, automatic clipboard sync)

Enable HTTPS certificates and Serve for your tailnet in the Tailscale admin console (DNS → HTTPS Certificates; open the Serve activation link printed by the first command if needed). On the controlled host:

```bash
sudo tailscale set --operator=$USER   # once; or keep using sudo below
tailscale serve --bg 8797             # proxies https://<host>.<tailnet>.ts.net -> http://127.0.0.1:8797
tailscale serve status
```

Then use `https://<host>.<tailnet>.ts.net/?token=<token>`. Tailscale terminates TLS with a publicly trusted certificate, so the browser treats it as a secure context.

## 4. Public HTTPS reverse proxy (nginx + frp + TLS)

Run the agent on `127.0.0.1:8797`, put nginx with TLS on a public VPS, and forward via frp (or any tunnel). See templates:

- `deploy/nginx.example.conf`
- `deploy/frpc.example.toml`

Flow:

```
browser -> https://rd.example.com (VPS nginx TLS) -> frps :8080 -> frpc -> controlled host 127.0.0.1:8797
```

Requirements:

- nginx must set `Host`, `X-Forwarded-Proto https`, `Upgrade`, and `Connection "upgrade"` (as in the example) so WebSocket upgrades and secure cookies work.
- Certificates can be issued by any ACME client (e.g. acme.sh or certbot) using DNS-01 or HTTP-01; point your domain at the VPS.
- Optionally append your public origin to `RD_ALLOWED_ORIGINS` (normally same-origin with `Host` is sufficient):

```bash
RD_ALLOWED_ORIGINS=https://rd.example.com python3 agent.py
```

## 5. Device list (`/devices`)

Copy `config/devices.example.json` to `config/devices.json` and edit it:

```json
{
  "devices": [
    {
      "id": "linux-host",
      "name": "linux-host",
      "lan": "192.0.2.10",
      "tailscale": "100.64.0.2",
      "public": "https://rd.example.com",
      "note": "Linux X11 host"
    }
  ]
}
```

Each endpoint value may be a bare host/IP (the agent port is appended, e.g. `192.0.2.10` -> `http://192.0.2.10:8797`) or a full `http(s)://` URL (for HTTPS endpoints, include the scheme so port 443 is used). The `/devices` page probes each endpoint's `/api/ping` and shows online/offline with one-click open. `config/devices.json` is git-ignored; do not commit real hostnames/IPs.

## 6. Configuration file and precedence

Settings come from (highest priority first): **CLI flags > environment variables > JSON config file > built-in defaults**. The config file is `--config PATH`, `$RD_CONFIG`, or `~/.config/rd-agent/config.json` by default; an unreadable or invalid file is ignored with a log warning. See [docs/CONFIG.md](CONFIG.md) for the full key/flag/env table and an example (`config/config.example.json`).

```bash
mkdir -p ~/.config/rd-agent
cp config/config.example.json ~/.config/rd-agent/config.json
# edit to taste; CLI/env still override it
```

## 7. Native TLS and IPv6

### Native TLS (no reverse proxy)

```bash
./deploy/tls/gen-selfsigned.sh ~/.config/rd-agent/tls 192.168.1.20 myhost.local
python3 agent.py --lan --tls-cert ~/.config/rd-agent/tls/cert.pem \
                            --tls-key ~/.config/rd-agent/tls/key.pem
```

Or set `tls_cert`/`tls_key` in `config.json` (`RD_TLS_CERT`/`RD_TLS_KEY`). For a zero-config self-signed certificate (SANs for localhost, hostname, and detected LAN IPv4/IPv6), use `--tls-selfsigned` (`RD_TLS_SELF_SIGNED=1`, config `tls_selfsigned`), which generates/reuses `~/.config/rd-agent/tls/{cert,key}.pem` with `openssl`. The agent then serves HTTPS/WSS directly and session cookies get `Secure`. The generated certificate is self-signed (browsers warn until trusted); for public access use Tailscale Serve, `deploy/Caddyfile.example`, or the nginx + frp template.

### IPv6

`--ipv6` (`RD_IPV6=1`) binds `::` (dual-stack on Linux). Startup prints `http://[addr]:8797/` links for global IPv6 addresses and `/api/info` includes `lan6`. See `docs/PACKAGING.md` for packaging and third-party integrations.

## 8. Wayland

On Wayland sessions the agent auto-detects the portal backend (`--backend wayland` to force). Requirements: `xdg-desktop-portal` + desktop backend, `gst-launch-1.0` with `gstreamer1.0-pipewire`, `python3-gi` (PyGObject), and `dotool` (recommended) or `ydotool` for input plus `wtype` / `wl-clipboard`. On first capture a portal permission dialog appears on the controlled desktop; the resulting `restore_token` is saved to `~/.config/rd-agent/wayland-restore-token` (0600) to avoid re-approval on later starts. See `docs/PACKAGING.md` for a systemd example.

## 9. Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `RD_PORT` | `8797` | Listen port |
| `RD_BIND` | `127.0.0.1` | Bind address |
| `RD_LAN` | `0` | `1`/`true`/`yes` == `--lan` (bind 0.0.0.0) |
| `RD_CONFIRM` | `1` | Confirmation code on/off (`0` disables; `--no-confirm`) |
| `RD_TOKEN` / `--token` | file | Override token directly |
| `RD_TOKEN_FILE` | `~/.config/rd-agent/token` | Token file path |
| `RD_NAME` / `--name` | hostname | Display name |
| `RD_ID` / `--id` | — | Stable device id |
| `RD_DEVICES` / `--devices` | `config/devices.json` | Device list file |
| `RD_ALLOWED_ORIGINS` | empty | Extra comma-separated WebSocket origins |
| `RD_LOG` | `~/.cache/rd-agent/agent.log` | Log file path |
| `RD_AUDIO_RATE` / `RD_AUDIO_CHANNELS` | `24000` / `1` | Audio capture format |
| `RD_BPS` | auto | Force per-client downstream byte budget |
| `RD_MOTION_SCALE` | `1.0` | Optional motion downscale (e.g. `0.65` for very narrow links) |
| `RD_CONFIG` | `~/.config/rd-agent/config.json` | Config file path |
| `RD_FILES` | `0` | `1` enables file transfer (`--files`) |
| `RD_FILES_DIRS` | `~/rd-files` | Path-separator separated allow-listed file roots |
| `RD_FILES_MAX_MB` | `256` | Per-upload size limit (MiB) |
| `RD_CLIPBOARD` | `1` | `0` disables all clipboard linkage (`--no-clipboard`) |
| `RD_CLIPBOARD_READ` | `1` | `0` forbids reading the host clipboard (`--no-clipboard-read`) |
| `RD_CLIPBOARD_WRITE` | `1` | `0` forbids controllers writing the host clipboard (`--no-clipboard-write`) |
| `RD_BACKEND` | `auto` | `auto`/`x11`/`wayland`/`win` capture+input backend |
| `RD_IPV6` | `0` | `1` binds `::` (`--ipv6`) |
| `RD_TLS_CERT` / `RD_TLS_KEY` | empty | Native TLS certificate/key paths |
| `RD_TLS_SELF_SIGNED` | `0` | `1` auto-generates/reuses a self-signed cert+key (`--tls-selfsigned`) |
| `RD_DEVICE_TOKENS` | empty | Per-device tokens `label=tok,label2=tok2` |
| `RD_AUDIT` / `RD_AUDIT_LOG` | `0` / `~/.cache/rd-agent/audit.log` | Opt-in JSONL audit log |
| `RD_AUDIT_MAX_MB` / `RD_AUDIT_KEEP` | `10` / `5` | Audit log rotation threshold (MiB) and backup count (`0` disables rotation) |
