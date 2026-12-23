# Third-party notices

browser-rd is licensed under AGPL-3.0-or-later. Runtime dependencies are not bundled with the source and remain under their own licenses:

| Component | Purpose | License (upstream) |
|---|---|---|
| Python | Runtime (3.10+) | PSF License |
| Pillow | Image capture/encoding (Windows GDI, JPEG/PNG) | HPND |
| numpy | Frame diffing / pixel buffers | BSD-3-Clause |
| opencv-python-headless (optional) | Faster JPEG/PNG encoding | Apache-2.0 (OpenCV) |
| python-xlib (Linux) | X11 capture/input/cursor helpers | LGPL-2.1+ |
| Xlib / XTest / XFixes (system libraries) | X11 display, input injection, cursor shape | MIT/X11 |
| xclip, xdotool, ffmpeg (system CLI tools, optional/fallback) | Clipboard and X11 capture fallbacks | GPL/LGPL (system tools, invoked as separate processes) |

No third-party code was copied into this repository. Design ideas such as local cursor prediction and adaptive streaming were inspired by publicly documented remote-desktop behavior (e.g. NoMachine, VNC/NoVNC, RustDesk) without copying code.
