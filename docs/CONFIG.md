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
  "clipboard_write": true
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

Booleans accept `1/0`, `true/false`, `yes/no`, `on/off` in environment variables and strings in JSON.

`token` is intentionally not read from the config file; use `--token`, `RD_TOKEN`, or a mode-0600 token file.

## Clipboard privacy controls

- `--no-clipboard` (or `"clipboard": false`) disables clipboard linkage completely: the controller's clipboard button is hidden, `setclip`/`getclip` are rejected with `{"t":"clip","text":"","err":"..."}`, and the host clipboard is never polled.
- `--no-clipboard-read`: the agent never reads the controlled host's clipboard (`getclip` returns an error, host polling stops); controllers may still push text to the host if write is enabled.
- `--no-clipboard-write`: the agent ignores `setclip` from controllers; the host clipboard is never modified by controllers. Host → controller sync still works if read is enabled.
- These switches are advertised to the browser in the WebSocket `hello` message (`clipboard`, `clip_read`, `clip_write`) so the UI disables the affected behaviour instead of retrying.

## File transfer privacy

File transfer is opt-in (`"files": true` / `--files`) and restricted to `files_dirs`. Since a config file can enable it, use `--no-files` or `RD_FILES=0` to force it off for a single run regardless of config.
