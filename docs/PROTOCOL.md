# browser-rd Protocol (v0.5)

All client/agent communication uses HTTP for pages and APIs and a single WebSocket (`/ws`) for streamed frames, input, clipboard, and control messages. Binary WebSocket messages carry screen frames and audio; text messages are UTF-8 JSON.

## 1. HTTP endpoints

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/` or `/index.html` | token/cookie/Bearer | Controller page. A `?token=<token>` on this request sets the session cookie. |
| GET | `/devices` or `/devices.html` | same | Device list page (reads `config/devices.json`) |
| GET | `/api/ping` | none | Minimal liveness: `{"ok": true, "ver": "0.5.0"}` |
| GET | `/api/info` | required | Host details: name, id, resolution, lan, lan6, port, token, confirm, backend, version |
| GET | `/api/devices` | required | Enriched device list with per-endpoint online probe |
| GET | `/api/files` | required | List allowed file roots and a directory (`root`, `path`); 403 unless `--files` is enabled |
| POST | `/api/files/upload` | required | Upload raw request body as a file (`root`, `dir`, `name`, optional `overwrite=1`) |
| GET | `/api/files/download` | required | Download a file (`root`, `path`); supports a single `Range: bytes=` request |
| GET | `/ws` (Upgrade: websocket) | required | Control stream (see §3) |
| GET | `/<name>.(js\|css\|png\|svg\|ico)` | required | Static whitelist files from `static/` |

Authentication order/behavior:

- Page/API requests accept `?token=<token>`, `Cookie: rd_token=<session>`, or `Authorization: Bearer <token>`.
- `--device-token LABEL=TOKEN` / `device_tokens` adds per-device tokens that authenticate identically to the master token. Each credential gets its own derived session cookie; the matched label (`master` or device label) is used for audit logging and the `hello.client` field.
- WebSocket requests **reject** `?token=`; only cookie or Bearer is accepted.
- The session cookie value is derived from the matched token and a per-process secret (never the raw token). It is `HttpOnly; SameSite=Lax; Max-Age=31536000; Path=/`, plus `Secure` when native TLS is enabled or the request carries `X-Forwarded-Proto: https`.
- Failed authentication increments a per-IP counter; more than 30 failures in 10 minutes yields HTTP 429.
- Missing token or failed auth returns HTTP 401 with the login page; wrong/foreign WebSocket `Origin` returns 403.

### WebSocket handshake

Required headers:

```
GET /ws HTTP/1.1
Host: <host[:port]>
Upgrade: websocket
Connection: Upgrade
Sec-WebSocket-Key: <key>
Sec-WebSocket-Version: 13
Origin: http(s)://<host[:port]>
Cookie: rd_token=<session>            # or Authorization: Bearer <token>
```

`Origin` must be same-origin with the `Host` header or exactly match an entry in `RD_ALLOWED_ORIGINS` (comma-separated list of full origins). Messages larger than `1 MiB` (`MAX_WS_MSG`), including fragmented messages, close the connection.

### Confirmation flow (when `RD_CONFIRM=1`)

1. Agent shows a 6-digit code in a desktop notification and sends `{"t":"need_confirm"}`.
2. Client sends `{"t":"confirm","code":"123456"}`.
3. On failure agent sends `{"t":"confirm_fail","tries":N}` (up to 3 tries) then `{"t":"confirm_denied"}` and disconnects.
4. On success agent sends `hello` (below).

## 2. Server → client JSON messages

| Type | Fields | Meaning |
|---|---|---|
| `hello` | `name, w, h, fps, ver, input, client, confirm, cursor, audio, files, clipboard, clip_read, clip_write, disp, monitors` | Authenticated; `input` is `x11`, `win`, or `wayland`; `client` is the auth label (`master` or device label); `audio`/`files` indicate support (`audio` is true when Linux `parec` is available or on Windows where WASAPI loopback is built in); `clipboard`/`clip_read`/`clip_write` advertise clipboard privacy switches; `disp` is the active monitor index and `monitors` the enumerated list |
| `screen` | `w, h, i, monitors` | Active monitor or remote resolution changed; `i` is the new monitor index and `monitors` the full list |
| `cur` | `x, y, vis, cs` | Cursor position and CSS cursor kind (`default`, `pointer`, `text`, `move`, `ew-resize`, ...) |
| `clip` | `text, src, err?` | Clipboard text changed (`src` is `"remote"`); `err` is set (with empty `text`) when clipboard read/write is disabled on the agent |
| `audio` | `on, rate, ch, err` | Audio stream state; on Windows the agent probes the default render endpoint (WASAPI loopback) before answering `on: 1`, and if capture fails later it pushes `on: 0` with `err` and unsubscribes the client |
| `pong` | `ts` | Reply to `ping` (echoes `ts`) |
| `reset` | — | Hint to reset display buffers (full-frame binary follows) |

## 3. Server → client binary frames

All multi-byte integers are big-endian.

### Frame header (6 bytes)

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | Type: `1` incremental frame, `2` reset/full frame, `3` audio packet |
| 1 | 1 | Rectangle count (only for type 1/2) |
| 2 | 4 | `seq` (uint32, monotonic per agent) |

### Rectangles (type 1/2, count entries)

Each rectangle is a 13-byte header followed by `len` bytes of image data:

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | `x` (uint16) |
| 2 | 2 | `y` (uint16) |
| 4 | 2 | `w` (uint16) |
| 6 | 2 | `h` (uint16) |
| 8 | 1 | `fmt`: `1` = JPEG, `2` = PNG |
| 9 | 4 | `len` (uint32) |

The client draws rectangles in order onto its unscaled back buffer, then scales the view to the canvas. A type `2` frame carries the full screen.

### Audio packet (type 3)

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | `3` |
| 1 | 1 | Channels (`1` or `2`) |
| 2 | 2 | Sample rate (uint16, default 24000) |
| 4 | N | s16le PCM samples |

## 4. Client → server JSON messages

| Type | Fields | Meaning |
|---|---|---|
| `m` | `x, y` | Move pointer to absolute remote coordinates |
| `mm` | `dx, dy` | Move pointer relatively |
| `b` | `btn, down, x?, y?` | Mouse button down/up (1 left, 2 middle, 3 right) |
| `c` | `btn, x?, y?` | Click (down+up) |
| `s` | `dy, x?, y?` | Scroll steps (positive = up / X11 buttons 4, negative = down / 5); clamped ±15 |
| `kdown` | `code, key, mods?` | Key press or modifier press (`ControlLeft` etc. emit real key down) |
| `kup` | `code, key, mods?` | Release modifier key |
| `key` | `key, code?, mods?` | Legacy one-shot key combo |
| `text` | `text` | Type text; ASCII is typed key-by-key, non-ASCII uses clipboard + Ctrl+V |
| `setclip` | `text` | Set remote clipboard and sync to other controllers (sender excluded); if `clipboard_write` is disabled the agent does not modify the host clipboard and replies `clip` with `err` |
| `getclip` | — | Request current remote clipboard (`clip` reply); if `clipboard_read` is disabled the reply has empty `text` and `err` |
| `audio` | `on` (0/1) | Subscribe/unsubscribe from audio packets |
| `resync` | — | Request full-screen resend |
| `screen` | `i` | Select monitor index (all platforms); answered/broadcast as a server `screen` message |
| `ping` | `ts` | Liveness; answered with `pong` |
| `confirm` | `code` | Answer a pending confirmation prompt |

Cursor kinds follow CSS `cursor` keywords; `cs` is one of `default`, `pointer`, `text`, `crosshair`, `wait`, `progress`, `move`, `grab`, `grabbing`, `not-allowed`, `help`, `zoom-in`, `zoom-out`, `context-menu`, `copy`, `alias`, `cell`, `vertical-text`, `all-scroll`, and resize variants (`n-resize`, `sw-resize`, `ew-resize`, `ns-resize`, `nwse-resize`, etc.).

## 5. Multi-display

At `hello` and after every `screen` message the agent includes `monitors`, a list of objects:

```json
{"i": 0, "name": "HDMI-1", "x": 0, "y": 0, "w": 1920, "h": 1080, "primary": true}
```

- `x`, `y` are virtual-desktop coordinates; `w`, `h` are the monitor's pixel size; exactly one entry has `primary: true`.
- Linux X11 enumerates via RandR 1.5 `GetMonitors`, RandR 1.2 CRTCs, then the `xrandr --listmonitors` CLI, falling back to a single screen.
- Windows enumerates via `EnumDisplayMonitors`.
- The agent captures only the selected monitor and maps all client input coordinates (`m`, `b`, `c`, `s`) from monitor-relative to virtual-desktop coordinates before injecting them (`XTEST` on X11, normalized virtual-desktop `SendInput` on Windows). `mm` relative motion is unchanged.
- Cursor `cur` messages (`x`, `y`) are monitor-relative. Frame rectangles are relative to the selected monitor's top-left corner.
- Switching is server-wide: `{"t":"screen","i":N}` switches the active monitor and broadcasts `screen` + a full-frame resync to all controllers.

## 6. File transfer API

Disabled by default. The agent must be started with `--files`; only directories passed via `--files-dir` (repeatable) or `RD_FILES_DIRS` (path-separator separated) are accessible. The default root when enabled is `~/rd-files`. All endpoints require normal auth (cookie/Bearer, rate-limited); `POST /api/files/upload` also rejects a foreign or mismatched `Origin` when the header is present.

### Path rules

- `root` is the zero-based index of an allowed root (default `0`). `path`/`dir` are relative to that root, using `/`.
- Absolute paths, `..` segments, NUL bytes, and Windows drive prefixes are rejected with `400`.
- Symlinks are resolved with `realpath` and rejected if they escape the allowed root.
- Upload filenames are sanitized to a bare basename (directory parts stripped, control characters removed, leading dots removed, max 200 chars).
- Uploads are written to a `.rd-part-*` temporary file in the target directory and atomically renamed on completion; partial files are removed on error.

### `GET /api/files?root=<i>&path=<rel>`

Returns:

```json
{
  "ok": true, "enabled": true, "max_bytes": 268435456,
  "roots": [{"i": 0, "name": "rd-files", "path": "/home/user/rd-files"}],
  "root": 0, "path": "sub/dir",
  "entries": [
    {"name": "sub", "dir": true, "size": 0, "mtime": 1735000000},
    {"name": "note.txt", "dir": false, "size": 1234, "mtime": 1735000000}
  ]
}
```

Entries are sorted with directories first. `mtime` is Unix seconds. `root` defaults to `0` and can be omitted when using the first allowed directory.

### `POST /api/files/upload?root=<i>&dir=<rel>&name=<filename>[&overwrite=1]`

- Request body is the raw file bytes; `Content-Length` is required (`411` if missing).
- Default limit is 256 MiB (`--files-max-mb N` or `RD_FILES_MAX_MB`); a larger `Content-Length` returns `413` and the body is not written.
- Existing target without `overwrite=1` returns `409`; the client may retry with `overwrite=1`.
- Success: `{"ok": true, "name": "...", "size": N, "path": "..."}`.
- Non-`POST` requests return `405`.

### `GET /api/files/download?root=<i>&path=<rel>`

- Response is `application/octet-stream` with `Content-Disposition: attachment` (ASCII fallback plus `filename*=UTF-8''...`) and `Accept-Ranges: bytes`.
- A single `Range: bytes=start-end` / `bytes=-suffix` yields `206 Partial Content` with `Content-Range`; unsatisfiable ranges yield `416`.
- If `--files` is disabled the endpoint returns `403` JSON; with auth missing it returns the normal `401` login page.
