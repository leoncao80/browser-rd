# Configuration

The agent reads configuration from (highest priority first):

1. **Command-line flags**
2. **Environment variables**
3. **JSON config file** (`--config PATH`, `RD_CONFIG`, default `~/.config/rd-agent/config.json`)
4. **Built-in defaults**

A missing or invalid config file is ignored with a log warning (the agent still starts with defaults). The top-level JSON value must be an object.

Example (`config/config.example.json`):

```json
{
  "port": 8797,
  "bind": "127.0.0.1",
  "lan": false,
  "display": ":0",
  "name": "my-pc",
  "id": "my-pc",
  "token_file": "~/.config/rd-agent/token",
  "devices": "config/devices.json",
  "confirm": true,
  "files": false,
  "files_dirs": ["~/rd-files"],
  "files_max_mb": 256,
  "clipboard": true,
  "clipboard_read": true,
  "clipboard_write": true,
  "backend": "auto",
  "ipv6": false,
  "tls_cert": "",
  "tls_key": "",
  "tls_selfsigned": false,
  "device_tokens": {},
  "audit": false,
  "audit_log": "~/.cache/rd-agent/audit.log",
  "audit_max_mb": 10,
  "audit_keep": 5
}
```

Copy it to `~/.config/rd-agent/config.json` and edit as needed. Paths support `~` expansion.

## Keys, flags, and environment variables

| JSON key | CLI flag | Env var | Default | Notes |
|---|---|---|---|---|
| `port` | `--port` | `RD_PORT` | `8797` | Listen port |
| `bind` | `--bind` | `RD_BIND` | `127.0.0.1` | Bind address (`--lan` overrides to `0.0.0.0`) |
| `lan` | `--lan` / `--no-lan` | `RD_LAN` | `false` | Listen on `0.0.0.0` |
| `display` | `--display` | — | `$DISPLAY` / `:0` | X11 display |
| `name` | `--name` | `RD_NAME` | hostname | Display name |
| `id` | `--id` | `RD_ID` | hostname | Stable device id |
| `token_file` | `--token-file` | `RD_TOKEN_FILE` | `~/.config/rd-agent/token` | Token file (mode 0600) |
| `devices` | `--devices` | `RD_DEVICES` | `config/devices.json` | Device list for `/devices` |
| `confirm` | `--confirm` / `--no-confirm` | `RD_CONFIRM` | `true` | 6-digit on-screen connection confirmation |
| `files` | `--files` / `--no-files` | `RD_FILES` | `false` | File transfer opt-in |
| `files_dirs` | `--files-dir DIR` (repeatable) | `RD_FILES_DIRS` (path-separator separated) | `~/rd-files` when enabled | Allow-listed file roots |
| `files_max_mb` | `--files-max-mb` | `RD_FILES_MAX_MB` | `256` | Per-upload size limit in MiB |
| `clipboard` | `--clipboard` / `--no-clipboard` | `RD_CLIPBOARD` | `true` | Master clipboard linkage switch |
| `clipboard_read` | `--clipboard-read` / `--no-clipboard-read` | `RD_CLIPBOARD_READ` | `true` | Allow host → controller clipboard sync (`getclip`, polling) |
| `clipboard_write` | `--clipboard-write` / `--no-clipboard-write` | `RD_CLIPBOARD_WRITE` | `true` | Allow controller → host clipboard writes (`setclip`) |
| `backend` | `--backend auto\|x11\|wayland\|win` | `RD_BACKEND` | `auto` | Capture/input backend; `auto` selects Wayland portal in a Wayland session |
| `ipv6` | `--ipv6` / `--no-ipv6` | `RD_IPV6` | `false` | Bind `::` instead of `127.0.0.1`/`0.0.0.0` |
| `tls_cert` | `--tls-cert CERT` | `RD_TLS_CERT` | `""` | Native TLS certificate (PEM), requires `tls_key` |
| `tls_key` | `--tls-key KEY` | `RD_TLS_KEY` | `""` | Native TLS private key (PEM), requires `tls_cert` |
| `tls_selfsigned` | `--tls-selfsigned` / `--no-tls-selfsigned` | `RD_TLS_SELF_SIGNED` | `false` | Auto-generate/reuse a self-signed cert+key in `~/.config/rd-agent/tls/` (needs `openssl`) when `tls_cert`/`tls_key` are not set |
| `device_tokens` | `--device-token LABEL=TOKEN` (repeatable) | `RD_DEVICE_TOKENS` (`label=tok,label2=tok2`) | `{}` | Per-device tokens; each authenticates like the master token and is attributed by label in the audit log |
| `audit` | `--audit` / `--no-audit` | `RD_AUDIT` | `false` | Enable local JSONL audit logging |
| `audit_log` | `--audit-log PATH` | `RD_AUDIT_LOG` | `~/.cache/rd-agent/audit.log` | Audit log path (created mode 0600) |
| `audit_max_mb` | `--audit-max-mb` | `RD_AUDIT_MAX_MB` | `10` | Rotate the audit log when it would exceed this size (MiB); `0` disables rotation |
| `audit_keep` | `--audit-keep` | `RD_AUDIT_KEEP` | `5` | Number of rotated backups (`audit.log.1` … `.N`) to keep; `0` truncates |

Booleans accept `1/0`, `true/false`, `yes/no`, `on/off` in environment variables and strings in JSON.

`token` is intentionally not read from the config file; use `--token`, `RD_TOKEN`, or a mode-0600 token file. Per-device tokens (`device_tokens`) are accepted in addition to the master token and can be revoked individually; they are not returned by `/api/info` or `/api/devices`.

## Clipboard privacy controls

- `--no-clipboard` (or `"clipboard": false`) disables clipboard linkage completely: the controller's clipboard button is hidden, `setclip`/`getclip` are rejected with `{"t":"clip","text":"","err":"..."}`, and the host clipboard is never polled.
- `--no-clipboard-read`: the agent never reads the controlled host's clipboard (`getclip` returns an error, host polling stops); controllers may still push text to the host if write is enabled.
- `--no-clipboard-write`: the agent ignores `setclip` from controllers; the host clipboard is never modified by controllers. Host → controller sync still works if read is enabled.
- These switches are advertised to the browser in the WebSocket `hello` message (`clipboard`, `clip_read`, `clip_write`) so the UI disables the affected behaviour instead of retrying.

## Per-device tokens and audit logging

```json
{
  "device_tokens": {"phone": "long-random-token-1", "tablet": "long-random-token-2"},
  "audit": true,
  "audit_log": "~/.cache/rd-agent/audit.log"
}
```

- Any configured device token authenticates HTTP and WebSocket requests (Bearer header, `?token=` for the first page load, and its own derived `rd_token` session cookie).
- Each client is labelled (`master` or the device label) in logs/audit and in the `hello` message (`client`).
- With `audit` enabled, JSON Lines are appended with `ts`, `event`, `actor`, `ip`, and event fields. Tokens, clipboard contents, and file contents are never written. Events: `start`, `auth_fail`, `ws_connect`, `ws_close`, `confirm_ok`, `confirm_denied`, `file_upload`, `file_download`, `clipboard_write`, `clipboard_write_denied`, `clipboard_read_denied`, `screen_select`.
- The audit log rotates when appending a line would exceed `audit_max_mb` (default 10 MiB), keeping `audit_keep` backups (default 5: `audit.log.1` … `audit.log.5`). Set `audit_max_mb: 0` to disable rotation.

## Wayland and native TLS

- `backend: "auto"` uses X11 on Xorg and xdg-desktop-portal ScreenCast + PipeWire on Wayland (see `docs/PACKAGING.md` for required packages). Force with `--backend x11|wayland`. The portal `restore_token` is saved to `~/.config/rd-agent/wayland-restore-token` (mode 0600, override with `RD_WAYLAND_RESTORE_TOKEN`) so subsequent starts skip the permission dialog while the token remains valid.
- `tls_cert` + `tls_key` make the agent serve HTTPS/WSS directly; session cookies gain `Secure` automatically. `--tls-selfsigned` (or `"tls_selfsigned": true`) generates/reuses a self-signed pair in `~/.config/rd-agent/tls/` with SANs for localhost, the hostname, and detected LAN IPv4/IPv6 addresses. See `docs/PACKAGING.md` and `deploy/tls/gen-selfsigned.sh`.

## File transfer privacy

File transfer is opt-in (`"files": true` / `--files`) and restricted to `files_dirs`. Since a config file can enable it, use `--no-files` or `RD_FILES=0` to force it off for a single run regardless of config.
