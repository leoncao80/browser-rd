# Architecture

browser-rd is a single-file Python agent (`agent.py`) plus a static browser client (`static/`). The agent uses only the Python standard library for networking (an asyncio HTTP + WebSocket implementation), with Pillow/numpy/python-xlib/opencv for capture, encoding, and input.

## Controlled host (`agent.py`)

1. **Capture**
   - Linux X11: MIT-SHM zero-copy grab of the root window via ctypes (`XShmGetImage`), with a fallback to `ffmpeg -f x11grab` when SHM is unavailable.
   - Windows: `PIL.ImageGrab` with monitor enumeration (`EnumDisplayMonitors`) and selectable monitors.
   - Wayland: xdg-desktop-portal ScreenCast (`CreateSession`/`SelectSources`/`Start`/`OpenPipeWireRemote` over GDBus via PyGObject) streamed through a GStreamer `pipewiresrc` → BGRx → `fdsink` pipeline; falls back to X11/XWayland if the portal is unavailable.
   - A grab worker runs ahead of the encoding loop so grab latency overlaps with encoding; input events wake the stream immediately for low click-to-pixel latency.
   - Monitor layout and resolution changes are detected by re-enumerating displays every 0.5s (and immediately after a grab failure): the agent keeps the selected monitor by name (or falls back to the primary), updates `w/h`/`monitors`, broadcasts a `screen` message, requests a full-frame resync, and rebuilds the capture backend so resizing never leaves a black or stale-size stream.

2. **Diff and encode**
   - Frames are compared against the previous frame in 64x64 blocks; changed blocks are merged into up to 32 rectangles (row-adjacent merge).
   - Small text/UI regions are encoded as lossless PNG; larger or motion regions as JPEG with adaptive quality. `opencv-python-headless` is used for fast JPEG/PNG when installed; Pillow otherwise.
   - A static scene drops to a low idle frame rate and periodically refines with lossless bands; motion raises frame rate briefly.

3. **Audio**
   - Linux: `parec` records the default PulseAudio/PipeWire sink monitor (`RD_AUDIO_SOURCE` overrides the source), converted to 20 ms PCM chunks.
   - Windows: pure-ctypes WASAPI loopback on the default render endpoint (`IMMDeviceEnumerator` → `IAudioClient` with `AUDCLNT_STREAMFLAGS_LOOPBACK` → `IAudioCaptureClient`), then linear resampling and downmix to the protocol format; silent packets are skipped and device changes/errors are reported back to subscribed clients (`audio` message with `on: 0, err`).
   - Both paths feed `AudioWorker`, which broadcasts binary type-3 packets to subscribed clients through the event loop.

4. **Bandwidth control**
   - Each client has a byte-per-second budget estimated by connection class (remote/proxied vs local/Tailscale). The sender monitors queue depth and kernel write buffer; backlog lowers quality/frame rate, and idle time recovers it gradually.
   - Audio packets are dropped before video when a client is congested and never trigger a video resync.

5. **Transport**
   - Custom asyncio WebSocket server (no third-party WS dependency). Binary messages carry frame bundles (`type=1/2`) or PCM audio (`type=3`); text messages carry JSON control events.
   - Per-client send queue; overflow requests a full-screen resync instead of accumulating stale frames.

6. **Input**
   - Linux X11: python-xlib XTEST injection (`MotionNotify`, button 4/5 for scroll, key presses with modifier tracking), falling back to `xdotool`; cursor shape is read via `libXfixes` (`XFixesGetCursorImage`) and mapped to CSS cursor keywords.
   - Linux Wayland: `dotool` (stdin script: `mouseto`, `click`, `key`, `type`, `wheel`) preferred, `ydotool` secondary, `wtype` for Unicode text, `wl-copy`/`wl-paste` for clipboard; falls back to XWayland XTEST when no Wayland input tool exists.
   - Windows: ctypes `SendInput` for absolute/relative mouse (normalized to the virtual desktop), buttons, wheel, and Unicode keyboard input.
   - Clipboard: polls the host clipboard (0.6s) and broadcasts changes; accepts controller clipboard pushes and excludes the sender to avoid echo loops.

7. **Cursor loop**
   - Polls pointer position and cursor serial/name independently from screen capture (≈33–80ms), sending `cur` messages immediately even when the screen is static.

## Controller (`static/index.html`, `static/devices.html`, `static/login.html`)

- Vanilla JS + canvas; no build tooling. Frames are decoded off-thread (`createImageBitmap`) and drawn to an unscaled back buffer, then scaled once to the screen canvas.
- Touch: single-finger move/click, long-press right-click or click-drag, two-finger pinch zoom/pan and scroll, draggable floating scroll wheel strip, hidden textarea for native IME composition.
- Desktop: local OS cursor follows remote cursor shape via CSS `cursor`, pointer moves are coalesced at ~4ms.
- Shared session cookie auth; login page for manual token entry; device list probes `/api/ping`.

## Security model

See `SECURITY.md` and `docs/PROTOCOL.md`. Key points: token authentication (master + optional per-device tokens) with per-token derived session cookies, optional native TLS, WebSocket `Origin` allow-listing, confirmation codes on by default, rate limiting, bounded message sizes, opt-in local JSONL audit logging, clipboard/files privacy switches, and path-traversal-safe static serving.
