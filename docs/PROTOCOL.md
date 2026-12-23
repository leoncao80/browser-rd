# browser-rd Protocol (v0.1)

All client/agent communication uses HTTP for pages and APIs and a single WebSocket (`/ws`) for streamed frames, input, clipboard, and control messages. Binary WebSocket messages carry screen frames and audio; text messages are UTF-8 JSON.

## 1. HTTP endpoints

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/` or `/index.html` | token/cookie/Bearer | Controller page. A `?token=<token>` on this request sets the session cookie. |
| GET | `/devices` or `/devices.html` | same | Device list page (reads `config/devices.json`) |
| GET | `/api/ping` | none | Minimal liveness: `{"ok": true, "ver": "0.1.0"}` |
| GET | `/api/info` | required | Host details: name, id, resolution, lan, port, token, confirm, version |
| GET | `/api/devices` | required | Enriched device list with per-endpoint online probe |
| GET | `/ws` (Upgrade: websocket) | required | Control stream (see §3) |
| GET | `/<name>.(js\|css\|png\|svg\|ico)` | required | Static whitelist files from `static/` |

Authentication order/behavior:

- Page/API requests accept `?token=<token>`, `Cookie: rd_token=<session>`, or `Authorization: Bearer <token>`.
- WebSocket requests **reject** `?token=`; only cookie or Bearer is accepted.
- The session cookie value is derived from the token and a per-process secret (never the raw token). It is `HttpOnly; SameSite=Lax; Max-Age=31536000; Path=/`, plus `Secure` when the request carries `X-Forwarded-Proto: https`.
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
| `hello` | `name, w, h, fps, ver, input, confirm, cursor, audio` | Authenticated; `input` is `x11` or `win`; `audio` indicates support |
| `screen` | `w, h` | Remote resolution changed |
| `cur` | `x, y, vis, cs` | Cursor position and CSS cursor kind (`default`, `pointer`, `text`, `move`, `ew-resize`, ...) |
| `clip` | `text, src` | Clipboard text changed (`src` is `"remote"`) |
| `audio` | `on, rate, ch, err` | Audio stream state |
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
| `setclip` | `text` | Set remote clipboard and sync to other controllers (sender excluded) |
| `getclip` | — | Request current remote clipboard (`clip` reply) |
| `audio` | `on` (0/1) | Subscribe/unsubscribe from audio packets |
| `resync` | — | Request full-screen resend |
| `screen` | `i` | Windows only: select monitor index |
| `ping` | `ts` | Liveness; answered with `pong` |
| `confirm` | `code` | Answer a pending confirmation prompt |

Cursor kinds follow CSS `cursor` keywords; `cs` is one of `default`, `pointer`, `text`, `crosshair`, `wait`, `progress`, `move`, `grab`, `grabbing`, `not-allowed`, `help`, `zoom-in`, `zoom-out`, `context-menu`, `copy`, `alias`, `cell`, `vertical-text`, `all-scroll`, and resize variants (`n-resize`, `sw-resize`, `ew-resize`, `ns-resize`, `nwse-resize`, etc.).
