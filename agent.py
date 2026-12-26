#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""browser-rd · 被控端 agent

    python3 agent.py                 # 只监听 127.0.0.1:8797（默认，安全）
    python3 agent.py --lan           # 额外开放局域网（监听 0.0.0.0，打印局域网地址）

- 抓屏：Linux X11 用 ffmpeg x11grab（失败/缺 ffmpeg 回退 xwd）；Windows 用 PIL.ImageGrab
- 编码：64×64 差分块 + 行合并，JPEG 质量/帧率自适应（静止几乎 0 流量、CPU 自动降帧）
- 输入：Linux X11 用 XTEST（python-xlib，缺则回退 xdotool）；Windows 用 ctypes SendInput
- 声音：Linux `parec` 抓 PulseAudio/PipeWire monitor；Windows 用 ctypes 调 WASAPI loopback（无第三方依赖）
- 传输：手写 WebSocket（stdlib asyncio，无第三方依赖），二进制块帧 + JSON 控制消息
- 鉴权：token（?token= / cookie / Authorization）+ 可选一次性 6 位确认码（屏幕右上角提示）
- 页面：/ 控制端单页；/devices 设备列表（每台含 局域网 / Tailscale / 公网 三个入口）；/api/ping 探活
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import hashlib
from collections import deque
import io
import json
import os
import platform
import re
import secrets
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlsplit

HERE = Path(__file__).resolve().parent
if not (HERE / "static").exists():
    _pkg_share = Path(sys.prefix) / "share" / "browser-rd"
    if (_pkg_share / "static").exists():
        HERE = _pkg_share
STATIC = HERE / "static"
VERSION = "0.5.0"
IS_WIN = sys.platform == "win32"

try:
    from PIL import Image, ImageGrab
except Exception:  # pragma: no cover
    Image = None  # type: ignore

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None  # type: ignore

# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
DEFAULT_PORT = int(os.environ.get("RD_PORT", "8797"))
DEFAULT_BIND_BASE = os.environ.get("RD_BIND", "127.0.0.1")
DEFAULT_TOKEN_FILE = Path(
    os.environ.get("RD_TOKEN_FILE") or (Path.home() / ".config" / "rd-agent" / "token")
)
DEFAULT_DEVICES_FILE = Path(os.environ.get("RD_DEVICES") or (HERE / "config" / "devices.json"))
BLOCK = 64
ACTIVE_FPS = int(os.environ.get("RD_FPS", "45"))     # 画面持续运动目标帧率（直连 45fps）
BOOST_FPS = 60               # 收到键鼠输入后短时冲刺帧率（抓屏立即触发，降低点击→出图延迟）
BOOST_HOLD = 0.28            # 冲刺保持秒数
MONITOR_CHECK_INTERVAL = 0.5  # 显示器/分辨率变化轮询间隔（秒）
IDLE_FPS = int(os.environ.get("RD_IDLE_FPS", "6"))   # 静止/低活动帧率（首响 ≤170ms，切帧零开销）
ACTIVE_HOLD = 1.6            # 检测到变化后保持 ACTIVE_FPS 的秒数
MAX_RECTS = 32               # 单帧最多发送的合并矩形数
LARGE_AREA_RATIO = 0.52      # 变化块占比超过此值 → 整屏重绘（避免视频区域触发全屏）
FRAME_BYTES_SOFT = 75_000    # 单帧字节软上限（质量自适应目标；30fps 时约 2.2MB/s 上限）
PNG_MAX_AREA = 24576         # 小块（UI/文字）面积 ≤ 此值优先无损 PNG
PNG_MAX_BYTES = 20000        # PNG 超过此大小则回退 JPEG
QUALITY_MIN, QUALITY_MAX, QUALITY_DEFAULT = 40, 90, 78
MOTION_SCALE = max(0.35, min(1.0, float(os.environ.get("RD_MOTION_SCALE", "1.0"))))  # 默认 1.0=不降采样（滚动/视频保持全分辨率清晰）；链路极窄可手动设 0.65
MOTION_MIN_AREA = int(os.environ.get("RD_MOTION_MIN_AREA", "360000"))  # 大块运动才降采样快编码
REFINE_BAND_H = 200          # 静止补清晰横带高度
REFINE_INTERVAL = 0.04       # 补清晰带间隔（秒）
REFINE_AFTER = 0.25          # 静止多久后开始补清晰
# 声音：被控端 PulseAudio/PipeWire monitor → PCM s16le → WebSocket 二进制 type=3 → 浏览器 WebAudio
AUDIO_RATE = int(os.environ.get("RD_AUDIO_RATE", "24000"))
AUDIO_CHANNELS = 2 if os.environ.get("RD_AUDIO_CHANNELS", "1") == "2" else 1
AUDIO_CHUNK_MS = 20          # 音频分包时长（ms）
AUDIO_WS_TYPE = 3
# 每客户端下行带宽目标（字节/秒）：自适应限速，避免把小水管（如 3–4Mbps 阿里云 VPS）打满导致延迟爆炸
BPS_LOOPBACK_START = 260_000     # 公网（经 frpc，看不出来源 IP）初始预算
BPS_DIRECT_START = 2_200_000     # 局域网 / Tailscale 直连初始预算
BPS_MIN, BPS_MAX_LOCAL, BPS_MAX_WAN = 70_000, 4_000_000, 420_000
BPS_ENV = int(os.environ.get("RD_BPS", "0") or 0)   # 手动指定（0=自动）
LOG_FILE = Path(
    os.environ.get("RD_LOG") or (Path.home() / ".cache" / "rd-agent" / "agent.log")
)
MAX_WS_MSG = 1 << 20
FILES_MAX_BYTES_DEFAULT = int(float(os.environ.get("RD_FILES_MAX_MB", "256")) * 1024 * 1024)
FILES_CHUNK = 64 * 1024
FILES_UPLOAD_PREFIX = ".rd-part-"


def make_ssl_context(cert_file: str, key_file: str):
    """原生 TLS：加载证书/私钥，返回 asyncio.start_server 可用的 SSLContext。"""
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return ctx


def ensure_selfsigned_cert(tls_dir: Path, cn: Optional[str] = None,
                           extra_names: Optional[List[str]] = None) -> Tuple[str, str]:
    """生成或复用自签 TLS 证书（openssl），返回 (cert_path, key_path)。

    证书/私钥已存在时直接复用；SAN 自动包含 localhost、主机名、127.0.0.1、::1
    以及传入的局域网 IPv4/IPv6 地址。私钥权限 0600，目录 0700。
    """
    d = Path(tls_dir).expanduser()
    cert = d / "cert.pem"
    key = d / "key.pem"
    if cert.exists() and key.exists() and cert.stat().st_size > 0 and key.stat().st_size > 0:
        return str(cert), str(key)
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("自签 TLS 需要 openssl（apt install openssl），或改用 --tls-cert/--tls-key")
    host = (cn or socket.gethostname() or "browser-rd").strip()
    names = ["DNS:localhost", f"DNS:{host}", "IP:127.0.0.1", "IP:::1"]
    seen = set(names)
    for n in list(extra_names or []) + [host]:
        s = str(n).strip()
        if not s:
            continue
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", s):
            item = f"IP:{s}"
        elif ":" in s and re.match(r"^[0-9a-fA-F:]+$", s):
            item = f"IP:{s}"
        else:
            item = f"DNS:{s}"
        if item not in seen:
            seen.add(item)
            names.append(item)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except Exception:
        pass
    tmp_cert = d / f".cert.tmp{os.getpid()}.pem"
    tmp_key = d / f".key.tmp{os.getpid()}.pem"
    cmd = [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
           "-days", "825", "-keyout", str(tmp_key), "-out", str(tmp_cert),
           "-subj", f"/CN={host}",
           "-addext", "subjectAltName=" + ",".join(names),
           "-addext", "keyUsage=digitalSignature,keyEncipherment",
           "-addext", "extendedKeyUsage=serverAuth"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError("openssl 生成自签证书失败：" + (r.stderr or "").strip()[:300])
        try:
            os.chmod(tmp_key, 0o600)
        except Exception:
            pass
        try:
            os.chmod(tmp_cert, 0o644)
        except Exception:
            pass
        os.replace(tmp_key, key)
        os.replace(tmp_cert, cert)
    finally:
        for tmp in (tmp_cert, tmp_key):
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
    return str(cert), str(key)


def log(*a):
    msg = time.strftime("%F %T ") + " ".join(str(x) for x in a)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass
    if sys.stderr is not None and os.environ.get("RD_QUIET") != "1":
        try:
            print(msg, file=sys.stderr, flush=True)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 抓屏（X11 优先 MIT-SHM 零拷贝；兜底 ffmpeg x11grab；Windows 用 PIL.ImageGrab）
# --------------------------------------------------------------------------- #
def x11_geometry(display: str) -> Tuple[int, int]:
    """当前 X11 屏幕尺寸（Xlib → xdotool → 1920x1080）。"""
    try:
        from Xlib import display as xdisplay  # type: ignore

        d = xdisplay.Display(display)
        scr = d.screen()
        w, h = scr.width_in_pixels, scr.height_in_pixels
        d.close()
        if w > 0 and h > 0:
            return int(w), int(h)
    except Exception:
        pass
    try:
        out = subprocess.run(
            [shutil.which("xdotool") or "xdotool", "getdisplaygeometry"],
            capture_output=True, text=True, timeout=3,
            env={**os.environ, "DISPLAY": display},
        ).stdout.split()
        if len(out) == 2:
            return int(out[0]), int(out[1])
    except Exception:
        pass
    return 1920, 1080


def x11_monitors(display: str) -> List[dict]:
    """Linux X11 显示器枚举：RandR 1.5 GetMonitors → RandR 1.2 CRTC → xrandr CLI。

    返回 [{"i", "name", "x", "y", "w", "h", "primary"}]，x/y 为虚拟桌面坐标。
    """
    try:
        from Xlib import display as xdisplay  # type: ignore
        from Xlib.ext import randr  # type: ignore

        d = xdisplay.Display(display)
        try:
            if not (d.has_extension("RANDR") or d.has_extension("RandR")):
                raise RuntimeError("no RandR")
            root = d.screen().root
            # RandR 1.5: xrandr_get_monitors
            if hasattr(root, "xrandr_get_monitors"):
                try:
                    rep = root.xrandr_get_monitors(True)
                    out = []
                    for m in getattr(rep, "monitors", []) or []:
                        if not m.width_in_pixels or not m.height_in_pixels:
                            continue
                        try:
                            nm = d.get_atom_name(m.name)
                        except Exception:
                            nm = ""
                        out.append({
                            "i": len(out), "name": nm or f"mon-{len(out) + 1}",
                            "x": int(m.x), "y": int(m.y),
                            "w": int(m.width_in_pixels), "h": int(m.height_in_pixels),
                            "primary": bool(getattr(m, "primary", False)),
                        })
                    if out:
                        return out
                except Exception:
                    pass
            # RandR 1.2 fallback: screen resources + CRTC info
            res = root.xrandr_get_screen_resources()
            names = {}
            try:
                for o in getattr(res, "outputs", []) or []:
                    oi = d.xrandr_get_output_info(o, res.config_timestamp)
                    if getattr(oi, "crtc", 0):
                        names[int(oi.crtc)] = d.get_atom_name(oi.name)
            except Exception:
                pass
            out = []
            for crtc in getattr(res, "crtcs", []) or []:
                try:
                    ci = d.xrandr_get_crtc_info(crtc, res.config_timestamp)
                except Exception:
                    continue
                if not ci.width or not ci.height:
                    continue
                out.append({
                    "i": len(out), "name": names.get(int(crtc)) or f"CRTC-{len(out)}",
                    "x": int(ci.x), "y": int(ci.y),
                    "w": int(ci.width), "h": int(ci.height), "primary": False,
                })
            if out:
                return out
        finally:
            try:
                d.close()
            except Exception:
                pass
    except Exception:
        pass
    # xrandr CLI fallback
    try:
        xrandr = shutil.which("xrandr")
        if xrandr:
            out = subprocess.run([xrandr, "--listmonitors"], capture_output=True,
                                 text=True, timeout=3,
                                 env={**os.environ, "DISPLAY": display}).stdout or ""
            mons: List[dict] = []
            for ln in out.splitlines():
                m = re.match(r"\s*\d+:\s+([+*]*)(\S+)\s+(\d+)/\d+x(\d+)/\d+\+(\d+)\+(\d+)", ln)
                if not m:
                    continue
                mons.append({
                    "i": len(mons), "name": m.group(2),
                    "w": int(m.group(3)), "h": int(m.group(4)),
                    "x": int(m.group(5)), "y": int(m.group(6)),
                    "primary": "*" in m.group(1),
                })
            if mons:
                return mons
    except Exception:
        pass
    return []


def win_monitors() -> List[dict]:
    """Windows 显示器枚举（EnumDisplayMonitors），返回虚拟桌面坐标。"""
    try:
        import ctypes
        from ctypes import wintypes
        rects: List[Tuple[int, int, int, int, bool]] = []

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        PROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)

        def cb(hmon, hdc, lprc, data):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                rects.append((int(r.left), int(r.top), int(r.right - r.left),
                              int(r.bottom - r.top), bool(mi.dwFlags & 1)))
            return 1

        ctypes.windll.user32.EnumDisplayMonitors(0, None, PROC(cb), 0)
        out = []
        for i, (x, y, w, h, pri) in enumerate(rects):
            if w > 0 and h > 0:
                out.append({"i": i, "name": f"Display-{i + 1}", "x": x, "y": y,
                            "w": w, "h": h, "primary": pri})
        if out:
            return out
    except Exception:
        pass
    return []


def enumerate_monitors(display: str) -> List[dict]:
    """枚举显示器；拿不到时回退单屏（当前 X 尺寸 / 1920x1080）。"""
    mons = win_monitors() if IS_WIN else x11_monitors(display)
    if not mons:
        w, h = (1920, 1080) if IS_WIN else x11_geometry(display)
        mons = [{"i": 0, "name": "screen", "x": 0, "y": 0,
                 "w": int(w), "h": int(h), "primary": True}]
    # 重编号并保证恰好一个 primary（默认第一块）
    has_primary = False
    for i, m in enumerate(mons):
        m["i"] = i
        p = bool(m.get("primary")) and not has_primary
        if p:
            has_primary = True
        m["primary"] = p
    if not has_primary and mons:
        mons[0]["primary"] = True
    out: List[dict] = []
    for i, m in enumerate(mons):
        out.append({"i": i, "name": str(m.get("name") or f"screen-{i + 1}"),
                    "x": int(m.get("x", 0)), "y": int(m.get("y", 0)),
                    "w": int(m.get("w") or 1), "h": int(m.get("h") or 1),
                    "primary": bool(m.get("primary"))})
    return out


def encode_jpeg(bgra, quality: int, s444: bool) -> bytes:
    """BGRA (h,w,4) uint8 → JPEG 字节。优先 cv2（libjpeg-turbo），兜底 PIL。"""
    if cv2 is not None:
        params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)]
        if s444 and hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR"):
            params += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                       cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
        ok, buf = cv2.imencode(".jpg", bgra, params)
        if ok:
            return buf.tobytes()
    b = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(bgra[:, :, [2, 1, 0]])).save(
        b, format="JPEG", quality=int(quality), subsampling=0 if s444 else 2)
    return b.getvalue()


def encode_png(img, keep_alpha: bool = False) -> bytes:
    """BGR/BGRA uint8 → PNG 字节（无损，压缩级别 1 速度优先）。

    注意：X11 抓屏的 BGRA 第 4 字节是填充位（恒为 0，不是 alpha），
    默认必须丢弃 alpha 只编码 BGR，否则 PNG 全透明画不出来！光标图 keep_alpha=True。
    """
    arr = img
    if arr.ndim == 3 and arr.shape[2] == 4 and not keep_alpha:
        arr = np.ascontiguousarray(arr[:, :, :3])
    if cv2 is not None:
        ok, buf = cv2.imencode(".png", arr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if ok:
            return buf.tobytes()
    rgb = arr[:, :, :3][:, :, ::-1]
    b = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(rgb)).save(b, format="PNG", compress_level=1)
    return b.getvalue()


def encode_jpeg_motion(bgra, quality: int, s444: bool = False) -> bytes:
    """大块运动帧快编码：先降采样到 MOTION_SCALE 再 JPEG（编码快约 2 倍、字节少约 60%），
    协议矩形仍填原尺寸，客户端 drawImage 自动拉伸；静止后由 refine 补回全分辨率无损/高清。"""
    h, w = bgra.shape[:2]
    if MOTION_SCALE >= 0.99 or w * h < MOTION_MIN_AREA or w < 64 or h < 64:
        return encode_jpeg(bgra, quality, s444)
    sw = max(32, int(round(w * MOTION_SCALE / 2)) * 2)
    sh = max(32, int(round(h * MOTION_SCALE / 2)) * 2)
    if cv2 is not None:
        small = cv2.resize(bgra, (sw, sh), interpolation=cv2.INTER_LINEAR)
        return encode_jpeg(small, quality, s444)
    if Image is not None:
        im = Image.fromarray(np.ascontiguousarray(bgra[:, :, :3]))
        im = im.resize((sw, sh), Image.BILINEAR)
        return encode_jpeg(np.ascontiguousarray(im), quality, s444)
    return encode_jpeg(bgra, quality, s444)


class CaptureBase:
    w = 0
    h = 0

    def grab(self):  # -> np.uint32 (h,w)，每像素 0xXXRRGGBB（BGRX）
        raise NotImplementedError

    def close(self):
        pass


class XShmCapture(CaptureBase):
    """X11 MIT-SHM 抓屏：XShmGetImage 直接写共享内存，numpy 零拷贝 view（1080p ~5ms/帧）。

    monitor 非空时只抓该显示器区域（x/y/w/h 为虚拟桌面坐标）。
    """

    def __init__(self, display: str, monitor: Optional[dict] = None):
        import ctypes
        import ctypes.util
        from ctypes import (CDLL, POINTER, Structure, byref, c_char_p, c_int, c_long,
                            c_uint, c_uint32, c_ulong, c_ushort, cast)
        self.ctypes = ctypes
        x11_name = ctypes.util.find_library("X11") or "libX11.so.6"
        xext_name = ctypes.util.find_library("Xext") or "libXext.so.6"
        X11 = CDLL(x11_name)
        Xext = CDLL(xext_name)
        try:
            X11.XInitThreads()
        except Exception:
            pass

        class SI(Structure):
            _fields_ = [("shmseg", c_ulong), ("shmid", c_int),
                        ("shmaddr", ctypes.c_void_p), ("readOnly", c_int)]

        class XImage(Structure):
            _fields_ = [("width", c_int), ("height", c_int), ("xoffset", c_int),
                        ("format", c_int), ("data", ctypes.c_void_p),
                        ("byte_order", c_int), ("bitmap_unit", c_int),
                        ("bitmap_bit_order", c_int), ("bitmap_pad", c_int),
                        ("depth", c_int), ("bytes_per_line", c_int),
                        ("bits_per_pixel", c_int), ("red_mask", c_ulong),
                        ("green_mask", c_ulong), ("blue_mask", c_ulong),
                        ("obdata", ctypes.c_void_p), ("f", ctypes.c_void_p * 6)]

        class WA(Structure):
            _fields_ = [("x", c_int), ("y", c_int), ("width", c_int), ("height", c_int),
                        ("border_width", c_int), ("depth", c_int),
                        ("visual", ctypes.c_void_p), ("root", c_ulong),
                        ("c_class", c_int), ("bit_gravity", c_int),
                        ("win_gravity", c_int), ("backing_store", c_int),
                        ("backing_planes", c_ulong), ("backing_pixel", c_ulong),
                        ("save_under", c_int), ("colormap", c_ulong),
                        ("map_installed", c_int), ("map_state", c_int),
                        ("all_event_masks", c_long), ("your_event_mask", c_long),
                        ("do_not_propagate_mask", c_long), ("override_redirect", c_int),
                        ("screen", ctypes.c_void_p)]

        X11.XOpenDisplay.restype = ctypes.c_void_p
        X11.XOpenDisplay.argtypes = [c_char_p]
        X11.XDefaultRootWindow.restype = c_ulong
        X11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        X11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, c_ulong, POINTER(WA)]
        X11.XSync.argtypes = [ctypes.c_void_p, c_int]
        X11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        X11.XFree.argtypes = [ctypes.c_void_p]
        Xext.XShmQueryExtension.argtypes = [ctypes.c_void_p]
        Xext.XShmQueryExtension.restype = c_int
        Xext.XShmCreateImage.restype = POINTER(XImage)
        Xext.XShmCreateImage.argtypes = [ctypes.c_void_p, ctypes.c_void_p, c_uint, c_int,
                                         ctypes.c_void_p, POINTER(SI), c_uint, c_uint]
        Xext.XShmAttach.argtypes = [ctypes.c_void_p, POINTER(SI)]
        Xext.XShmAttach.restype = c_int
        Xext.XShmDetach.argtypes = [ctypes.c_void_p, POINTER(SI)]
        Xext.XShmDetach.restype = c_int
        Xext.XShmGetImage.argtypes = [ctypes.c_void_p, c_ulong, POINTER(XImage),
                                      c_int, c_int, c_ulong]
        Xext.XShmGetImage.restype = c_int

        libc = CDLL(ctypes.util.find_library("c") or "libc.so.6")
        libc.shmget.restype = c_int
        libc.shmget.argtypes = [c_int, c_uint, c_int]
        libc.shmat.restype = ctypes.c_void_p
        libc.shmat.argtypes = [c_int, ctypes.c_void_p, c_int]
        libc.shmdt.argtypes = [ctypes.c_void_p]
        libc.shmctl.argtypes = [c_int, c_int, ctypes.c_void_p]

        # X 错误处理：避免 Xlib 默认 handler 直接退出进程
        CB = ctypes.CFUNCTYPE(c_int, ctypes.c_void_p, ctypes.c_void_p)
        self._err_cb = CB(lambda d, e: 0)
        X11.XSetErrorHandler.restype = ctypes.c_void_p
        X11.XSetErrorHandler(self._err_cb)

        d = X11.XOpenDisplay(display.encode())
        if not d:
            raise RuntimeError("XOpenDisplay 失败")
        self.X11, self.Xext, self.d = X11, Xext, d
        self.root = X11.XDefaultRootWindow(d)
        if not Xext.XShmQueryExtension(d):
            raise RuntimeError("X 服务器无 MIT-SHM")
        wa = WA()
        X11.XGetWindowAttributes(d, self.root, byref(wa))
        root_w, root_h, self.depth = int(wa.width), int(wa.height), int(wa.depth)
        if monitor:
            self.mx, self.my = int(monitor["x"]), int(monitor["y"])
            self.w, self.h = int(monitor["w"]), int(monitor["h"])
        else:
            self.mx, self.my = 0, 0
            self.w, self.h = root_w, root_h
        self.libc = libc
        self.bufs = []          # 双缓冲：[(SI, XImage*, view), ...]，抓屏线程与编码并行
        for _ in range(2):
            si = SI()
            img = Xext.XShmCreateImage(d, ctypes.c_void_p(wa.visual), wa.depth, 2, None,
                                       byref(si), self.w, self.h)
            if not img:
                raise RuntimeError("XShmCreateImage 失败")
            bpl = int(img.contents.bytes_per_line)
            si.shmseg = 0
            si.shmid = libc.shmget(0, bpl * self.h, 0o1000 | 0o600)
            if si.shmid < 0:
                raise RuntimeError("shmget 失败")
            si.shmaddr = libc.shmat(si.shmid, None, 0)
            if not si.shmaddr:
                raise RuntimeError("shmat 失败")
            si.readOnly = 0
            img.contents.data = si.shmaddr
            if not Xext.XShmAttach(d, byref(si)):
                raise RuntimeError("XShmAttach 失败")
            view = np.ctypeslib.as_array(
                cast(si.shmaddr, POINTER(c_uint32)),
                shape=(self.h, bpl // 4))[:, :self.w]
            self.bufs.append((si, img, view))
        X11.XSync(d, 0)
        self.stride32 = int(self.bufs[0][1].contents.bytes_per_line) // 4
        self.si, self.img, self.view = self.bufs[0]

    def grab(self, slot: int = 0):
        si, img, view = self.bufs[slot]
        ok = self.Xext.XShmGetImage(self.d, self.root, img, self.mx, self.my, 0xFFFFFFFF)
        if not ok:
            raise EOFError("XShmGetImage 失败")
        return view

    def close(self):
        try:
            for si, img, _ in getattr(self, "bufs", []):
                self.Xext.XShmDetach(self.d, self.ctypes.byref(si))
                self.X11.XFree(img)
            self.X11.XSync(self.d, 0)
            for si, _, _ in getattr(self, "bufs", []):
                self.libc.shmdt(si.shmaddr)
                self.libc.shmctl(si.shmid, 0, None)  # IPC_RMID
            self.bufs = []
            self.X11.XCloseDisplay(self.d)
        except Exception:
            pass


class GrabThread(threading.Thread):
    """异步抓屏线程：XShm 双缓冲零拷贝，抓屏与差分/编码并行（抓屏耗时被帧间隔隐藏）。

    工作线程每轮：acquire 取最新帧 → 处理/发送/释放槽位 → 临近下一节拍前 8ms 才 request 抓下一帧，
    保证帧新鲜且不空抓；任何键鼠输入 wake 会立刻重新抓屏（最低点击延迟）。
    """

    def __init__(self, capture, stop_ev: threading.Event, use_shm: bool = False):
        super().__init__(daemon=True, name="rd-grab")
        self.cap = capture
        self.stop_ev = stop_ev
        self.use_shm = use_shm
        self.cond = threading.Condition()
        self.latest = None      # (frame, slot, grab_ms)
        self.free = [0, 1]
        self.want = False
        self.closed = False
        self.err = None

    def run(self):
        while not self.stop_ev.is_set():
            with self.cond:
                while not self.closed and not self.want and not self.stop_ev.is_set():
                    self.cond.wait(0.2)
                if self.closed or self.stop_ev.is_set():
                    break
                if not self.free:
                    self.cond.wait(0.05)
                    continue
                slot = self.free.pop()
                self.want = False
            try:
                t0 = time.monotonic()
                if self.use_shm:
                    frame = self.cap.grab(slot)
                else:
                    frame = np.array(self.cap.grab(), copy=True)
                dt = (time.monotonic() - t0) * 1000.0
                with self.cond:
                    if self.latest is not None:
                        self.free.append(self.latest[1])
                    self.latest = (frame, slot, dt)
                    self.cond.notify_all()
            except BaseException as e:
                with self.cond:
                    self.free.append(slot)
                    self.err = e
                    self.cond.notify_all()
                break

    def request(self):
        with self.cond:
            if self.err is not None or self.closed:
                return
            self.want = True
            self.cond.notify_all()

    def acquire(self, timeout: Optional[float] = None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while self.latest is None and self.err is None and not self.closed:
                rem = None if deadline is None else deadline - time.monotonic()
                if rem is not None and rem <= 0:
                    return None
                self.cond.wait(0.05 if rem is None else min(0.05, rem))
            if self.err is not None:
                raise self.err
            if self.latest is None:
                return None
            item = self.latest
            self.latest = None
            return item

    def release(self, slot):
        with self.cond:
            self.free.append(slot)
            self.cond.notify_all()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        try:
            self.join(timeout=1.0)
        except Exception:
            pass


class FfmpegCapture(CaptureBase):
    """兜底：ffmpeg x11grab → rawvideo bgr0（阻塞读管道，只在抓屏线程调用）。"""

    def __init__(self, display: str, monitor: Optional[dict] = None):
        self.display = display
        if monitor:
            self.mx, self.my = int(monitor["x"]), int(monitor["y"])
            self.w, self.h = int(monitor["w"]), int(monitor["h"])
        else:
            self.mx, self.my = 0, 0
            self.w, self.h = x11_geometry(display)
        self.proc = None
        self.buf = None
        self.mv = None

    def _start(self):
        ff = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        self.proc = subprocess.Popen(
            [ff, "-loglevel", "error", "-nostdin", "-f", "x11grab",
             "-framerate", str(max(ACTIVE_FPS, 25)), "-video_size", f"{self.w}x{self.h}",
             "-i", f"{self.display}+{self.mx},{self.my}", "-f", "rawvideo", "-pix_fmt", "bgr0", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, "DISPLAY": self.display}, bufsize=self.w * self.h * 4,
        )
        self.buf = bytearray(self.w * self.h * 4)
        self.mv = memoryview(self.buf)

    def grab(self):
        if self.proc is None:
            self._start()
        n = self.w * self.h * 4
        got = 0
        out = self.proc.stdout
        while got < n:
            r = out.readinto(self.mv[got:]) if hasattr(out, "readinto") else None
            if not r:
                chunk = out.read(n - got)
                if not chunk:
                    raise EOFError("ffmpeg 管道断开")
                self.mv[got:got + len(chunk)] = chunk
                got += len(chunk)
                continue
            got += r
        return np.frombuffer(self.mv, dtype=np.uint8).view(np.uint32).reshape(self.h, self.w)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
            except Exception:
                pass
            self.proc = None


class WinCapture(CaptureBase):
    """Windows：PIL.ImageGrab（GDI）。monitor 指定抓取区域（虚拟桌面坐标）。"""

    def __init__(self, monitor: Optional[dict] = None):
        if monitor:
            self.x0, self.y0 = int(monitor["x"]), int(monitor["y"])
            self.w, self.h = int(monitor["w"]), int(monitor["h"])
        else:
            self.x0, self.y0 = 0, 0
            self.w, self.h = 1920, 1080

    def grab(self):
        x0, y0, w, h = self.x0, self.y0, self.w, self.h
        img = ImageGrab.grab(bbox=(x0, y0, x0 + w, y0 + h), all_screens=True).convert("RGB")
        rgb = np.asarray(img)
        self.w, self.h = img.size
        bgra = np.empty((self.h, self.w, 4), np.uint8)
        bgra[..., 0] = rgb[..., 2]
        bgra[..., 1] = rgb[..., 1]
        bgra[..., 2] = rgb[..., 0]
        bgra[..., 3] = 0
        return bgra.view(np.uint32).reshape(self.h, self.w)


def merge_close_rects(rects, target_count: int = 16, max_waste: float = 0.28):
    """把相邻/小块矩形合并成更大的块（只在数量超过 target_count 时做，低开销）。

    排序后每轮只看邻近 12 个候选，O(n) 每轮，避免 O(n²) 拖慢 30fps。
    """
    rects = list(rects)
    if len(rects) <= 1:
        return rects
    passes = 0
    while len(rects) > target_count and passes < 4:
        passes += 1
        rects.sort(key=lambda r: (r[1], r[0]))
        n = len(rects)
        used = [False] * n
        out = []
        changed = False
        for i in range(n):
            if used[i]:
                continue
            ax, ay, aw, ah = rects[i]
            best = None
            for j in range(i + 1, min(n, i + 13)):
                if used[j]:
                    continue
                bx, by, bw, bh = rects[j]
                # 快速距离剪枝：y 差超过高度和就不看
                if by > ay + ah:
                    break
                x0 = ax if ax < bx else bx
                y0 = ay if ay < by else by
                x1 = ax + aw if ax + aw > bx + bw else bx + bw
                y1 = ay + ah if ay + ah > by + bh else by + bh
                sa = aw * ah + bw * bh
                waste = (x1 - x0) * (y1 - y0) - sa
                if waste <= sa * max_waste and (best is None or waste < best[0]):
                    best = (waste, j, (x0, y0, x1 - x0, y1 - y0))
            if best is not None:
                _, j, merged = best
                used[j] = True
                out.append(merged)
                changed = True
            else:
                out.append(rects[i])
        rects = out
        if not changed:
            break
    return rects


def pulse_monitor_source() -> Optional[str]:
    """找 PulseAudio/PipeWire 的默认输出监听源（sink.monitor）；支持 RD_AUDIO_SOURCE 覆盖。"""
    env = (os.environ.get("RD_AUDIO_SOURCE") or "").strip()
    if env:
        return env
    pactl = shutil.which("pactl")
    if not pactl:
        return None
    try:
        r = subprocess.run([pactl, "get-default-sink"], capture_output=True, text=True, timeout=2)
        sink = (r.stdout or "").strip()
        if r.returncode == 0 and sink:
            return sink + ".monitor"
    except Exception:
        pass
    try:
        out = subprocess.run([pactl, "list", "short", "sources"], capture_output=True,
                             text=True, timeout=2).stdout or ""
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) > 1 and parts[1].endswith(".monitor"):
                return parts[1]
    except Exception:
        pass
    return None


PORTAL_DEST = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"


def detect_backend(forced: str = "") -> str:
    """选择抓屏/输入后端：win / x11 / wayland（wayland 仅当会话确为 Wayland）。"""
    f = (forced or "").strip().lower()
    if IS_WIN:
        return "win"
    if f in ("x11", "xorg"):
        return "x11"
    if f in ("wayland", "portal"):
        return "wayland"
    if f in ("", "auto"):
        if os.environ.get("WAYLAND_DISPLAY") and (
                os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
                or not os.environ.get("DISPLAY")):
            return "wayland"
    return "x11"


def wayland_screen_size_opt() -> Optional[Tuple[int, int]]:
    """Wayland 下尝试获取屏幕尺寸（wlr-randr）；拿不到返回 None。"""
    try:
        wlr = shutil.which("wlr-randr")
        if wlr:
            out = subprocess.run([wlr], capture_output=True, text=True, timeout=2).stdout or ""
            m = re.search(r"(\d+)x(\d+)\s+px", out)
            if m:
                return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None


def wayland_screen_size() -> Tuple[int, int]:
    """Wayland 下尽力获取屏幕尺寸（wlr-randr；拿不到回退 1920x1080，抓到首帧后自动修正）。"""
    return wayland_screen_size_opt() or (1920, 1080)


def parse_portal_streams(streams) -> Tuple[int, int, int]:
    """解析 ScreenCast.Start 返回的 streams 结果 → (node_id, width, height)。"""
    try:
        node = None
        props = {}
        for item in streams or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                node, props = item[0], (item[1] or {})
                break
        if node is None:
            return 0, 0, 0
        size = props.get("size") if isinstance(props, dict) else None
        if isinstance(size, (list, tuple)) and len(size) == 2:
            return int(node), int(size[0]), int(size[1])
        return int(node), 0, 0
    except Exception:
        return 0, 0, 0


def build_pipewire_pipeline(node_id: int, fd: Optional[int], fps: int,
                            width: int = 0, height: int = 0) -> List[str]:
    """GStreamer 管道：pipewiresrc → BGRx 原始帧 → stdout（fdsink）。"""
    src = f"pipewiresrc path={int(node_id)}"
    if fd is not None:
        src += f" fd={int(fd)}"
    caps = "video/x-raw,format=BGRx"
    if width > 0 and height > 0:
        caps += f",width={int(width)},height={int(height)}"
    caps += f",framerate={max(1, int(fps))}/1"
    gst = shutil.which("gst-launch-1.0") or shutil.which("gst-launch") or "gst-launch-1.0"
    return [gst, "-q", src, "!", "videoconvert", "!", "videorate", "!", caps,
            "!", "fdsink", "fd=1"]


def wayland_restore_token_path() -> Path:
    return Path(os.environ.get("RD_WAYLAND_RESTORE_TOKEN") or
                (Path.home() / ".config" / "rd-agent" / "wayland-restore-token")).expanduser()


def load_wayland_restore_token(path: Optional[Path] = None) -> str:
    p = path or wayland_restore_token_path()
    try:
        if p.exists():
            return p.read_text(encoding="utf-8").strip()[:4096]
    except Exception:
        pass
    return ""


def save_wayland_restore_token(token: str, path: Optional[Path] = None) -> bool:
    if not token:
        return False
    p = path or wayland_restore_token_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".tmp{os.getpid()}")
        tmp.write_text(str(token)[:4096] + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, p)
        return True
    except Exception:
        return False


class PortalCapture(CaptureBase):
    """Wayland 抓屏：xdg-desktop-portal ScreenCast + PipeWire（GStreamer pipewiresrc）。

    首次抓屏会在桌面弹出 portal 权限选择框，用户授权后持续复用同一会话。
    依赖：python3-gi（PyGObject）或 dbus-python，以及 gst-launch-1.0 + gstreamer1.0-pipewire。
    """

    def __init__(self, monitor: Optional[dict] = None):
        self.proc = None
        self.buf = None
        self.mv = None
        self.fd = None
        self.node_id = 0
        self.session_handle = ""
        self.w = int(monitor.get("w") or 1920) if monitor else 1920
        self.h = int(monitor.get("h") or 1080) if monitor else 1080
        self.fps = max(ACTIVE_FPS, 25)
        self._open_portal()
        if self.w <= 0 or self.h <= 0:
            self.w, self.h = 1920, 1080

    def _open_portal(self):
        if not (shutil.which("gst-launch-1.0") or shutil.which("gst-launch")):
            raise RuntimeError("Wayland 抓屏需要 GStreamer（gst-launch-1.0 + gstreamer1.0-pipewire）")
        try:
            import gi  # type: ignore
            from gi.repository import Gio, GLib  # type: ignore
        except Exception:
            raise RuntimeError("Wayland 抓屏需要 PyGObject（python3-gi）或 dbus-python")
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception as e:
            raise RuntimeError(f"无法连接 D-Bus 会话总线：{e}")
        unique = (bus.get_unique_name() or "").lstrip(":").replace(".", "_")
        stoken = "rd" + secrets.token_hex(10)

        def request(method: str, make_args, timeout: int = 120) -> dict:
            token = "rd" + secrets.token_hex(8)
            path = f"/org/freedesktop/portal/desktop/request/{unique}/{token}"
            result: dict = {}
            loop = GLib.MainLoop()
            timed_out = {"v": False}

            def on_signal(conn, sender, obj_path, iface, signal, params):
                if obj_path != path:
                    return
                try:
                    code, res = params.unpack()
                    result["code"] = int(code)
                    result["results"] = res or {}
                except Exception as e:
                    result["err"] = str(e)
                loop.quit()

            sub = bus.signal_subscribe(None, REQUEST_IFACE, "Response", path, None,
                                       Gio.DBusSignalFlags.NONE, on_signal)

            def on_timeout():
                timed_out["v"] = True
                loop.quit()
                return False

            try:
                params = GLib.Variant(make_args[0], make_args[1](token))
                bus.call_sync(PORTAL_DEST, PORTAL_PATH, method, params, None,
                              Gio.DBusCallFlags.NONE, 30000, None)
                to_id = GLib.timeout_add_seconds(timeout, on_timeout)
                loop.run()
                try:
                    GLib.source_remove(to_id)
                except Exception:
                    pass
            finally:
                bus.signal_unsubscribe(sub)
            if timed_out["v"]:
                raise RuntimeError(f"portal {method} 超时（未授权或桌面未响应）")
            if result.get("err"):
                raise RuntimeError(f"portal {method} 响应解析失败：{result['err']}")
            if result.get("code") != 0:
                raise RuntimeError(f"portal {method} 被拒绝/取消（code={result.get('code')}）")
            return result.get("results") or {}

        res = request(f"{SCREENCAST_IFACE}.CreateSession", (
            "(a{sv})",
            lambda tok: ({"handle_token": GLib.Variant("s", tok),
                          "session_handle_token": GLib.Variant("s", stoken)},),
        ))
        session = res.get("session_handle")
        if isinstance(session, tuple):
            session = session[0]
        session = str(session or "")
        if not session:
            raise RuntimeError("ScreenCast 未返回 session_handle")
        self.session_handle = session

        restore = load_wayland_restore_token()

        def select_sources(rt: str):
            opts = {
                "handle_token": GLib.Variant("s", ""),
                "types": GLib.Variant("u", 1),        # 1 = MONITOR
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", 2),  # 2 = embedded
            }
            if rt:
                opts["restore_token"] = GLib.Variant("s", rt)
            return request(f"{SCREENCAST_IFACE}.SelectSources", (
                "(oa{sv})",
                lambda tok: (session, {**opts,
                                      "handle_token": GLib.Variant("s", tok)}),
            ), timeout=60)

        try:
            select_sources(restore)
        except Exception as e:
            if not restore:
                raise
            log("Wayland restore_token 已失效，重新请求屏幕授权：", e)
            try:
                wayland_restore_token_path().unlink(missing_ok=True)
            except Exception:
                pass
            select_sources("")

        res = request(f"{SCREENCAST_IFACE}.Start", (
            "(osa{sv})",
            lambda tok: (session, "", {"handle_token": GLib.Variant("s", tok)}),
        ), timeout=120)
        rt = res.get("restore_token")
        if isinstance(rt, str) and rt:
            if save_wayland_restore_token(rt):
                log("已保存 Wayland restore token（下次启动免重复授权）")
        node, sw, sh = parse_portal_streams(res.get("streams"))
        if not node:
            raise RuntimeError("ScreenCast 未返回屏幕流（用户取消或 portal 不可用）")
        self.node_id = int(node)
        if sw > 0 and sh > 0:
            self.w, self.h = sw, sh

        # OpenPipeWireRemote：拿受限 PipeWire 连接 fd（失败时退回 path 连接）
        try:
            params = GLib.Variant("(a{sv})", ({},))
            reply, fdlist = bus.call_with_unix_fd_list_sync(
                PORTAL_DEST, PORTAL_PATH, SCREENCAST_IFACE, "OpenPipeWireRemote",
                params, GLib.VariantType.new("(h)"), Gio.DBusCallFlags.NONE,
                30000, None, None)
            idx = reply.unpack()[0]
            if idx >= 0:
                self.fd = int(fdlist.get(idx))
        except Exception as e:
            log("OpenPipeWireRemote 失败，尝试仅用 node path：", repr(e))
            self.fd = None

    def _spawn(self):
        argv = build_pipewire_pipeline(self.node_id, self.fd, self.fps, self.w, self.h)
        pass_fds = (self.fd,) if self.fd is not None else ()
        self.proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            pass_fds=pass_fds, bufsize=self.w * self.h * 4)
        if self.fd is not None:
            try:
                os.close(self.fd)
            except Exception:
                pass
            self.fd = None
        self.buf = bytearray(self.w * self.h * 4)
        self.mv = memoryview(self.buf)

    def grab(self):
        if self.proc is None:
            self._spawn()
        n = self.w * self.h * 4
        got = 0
        out = self.proc.stdout
        while got < n:
            r = out.readinto(self.mv[got:]) if hasattr(out, "readinto") else None
            if not r:
                chunk = out.read(n - got)
                if not chunk:
                    raise EOFError("pipewiresrc/gst-launch 管道断开")
                self.mv[got:got + len(chunk)] = chunk
                got += len(chunk)
                continue
            got += r
        return np.frombuffer(self.mv, dtype=np.uint8).view(np.uint32).reshape(self.h, self.w)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
            except Exception:
                pass
            self.proc = None
        try:
            import gi  # type: ignore
            from gi.repository import Gio, GLib  # type: ignore
            if self.session_handle:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call_sync(PORTAL_DEST, self.session_handle,
                              "org.freedesktop.portal.Session", "Close",
                              None, None, Gio.DBusCallFlags.NONE, 2000, None)
        except Exception:
            pass
        try:
            if self.fd is not None:
                os.close(self.fd)
        except Exception:
            pass
        self.fd = None


def make_capture(display: str, monitor: Optional[dict] = None,
                 backend: Optional[str] = None) -> CaptureBase:
    backend = backend or ("win" if IS_WIN else "x11")
    if backend == "win":
        return WinCapture(monitor)
    if backend == "wayland":
        try:
            return PortalCapture(monitor)
        except Exception as e:
            log("Wayland portal 抓屏不可用，尝试 X11/XWayland 回退：", e)
    try:
        return XShmCapture(display, monitor)
    except Exception as e:
        log("XShm 抓屏不可用，回退 ffmpeg x11grab：", e)
        return FfmpegCapture(display, monitor)


def dirty_grid(frame, prev, B: int = BLOCK):
    """整像素比较（BGRA 打包成 uint32），返回 64×64 块网格 bool（1080p ~4ms）。"""
    h, w = frame.shape
    if prev is None or prev.shape != frame.shape:
        return None
    neq = frame != prev
    ph, pw = (-h) % B, (-w) % B
    if ph or pw:
        neq = np.pad(neq, ((0, ph), (0, pw)))
    bh, bw = (h + B - 1) // B, (w + B - 1) // B
    return neq.reshape(bh, B, bw, B).any(axis=(1, 3))


def merge_rects(grid, w: int, h: int, B: int = BLOCK):
    """脏块网格 → 2D 合并矩形（横向 run + 纵向连续同 run 合并）。"""
    bh, bw = grid.shape
    rects = []  # (bx0, bx1, by0, by1)
    active = {}  # (x0,x1) -> rect index
    for by in range(bh):
        row = grid[by]
        cur = {}
        bx = 0
        while bx < bw:
            if not row[bx]:
                bx += 1
                continue
            x0 = bx
            while bx < bw and row[bx]:
                bx += 1
            key = (x0, bx)
            idx = active.get(key)
            if idx is not None and rects[idx][3] == by:
                r = rects[idx]
                rects[idx] = (r[0], r[1], r[2], by + 1)
                cur[key] = idx
            else:
                rects.append((x0, bx, by, by + 1))
                cur[key] = len(rects) - 1
        active = cur
    out = []
    for bx0, bx1, by0, by1 in rects:
        x, y = bx0 * B, by0 * B
        x2, y2 = min(bx1 * B, w), min(by1 * B, h)
        if x2 > x and y2 > y:
            out.append((x, y, x2 - x, y2 - y))
    return out


# --------------------------------------------------------------------------- #
# 输入注入
# --------------------------------------------------------------------------- #
CODE_KEYSYM = {
    "Minus": "minus", "Equal": "equal", "BracketLeft": "bracketleft",
    "BracketRight": "bracketright", "Backslash": "backslash", "Semicolon": "semicolon",
    "Quote": "apostrophe", "Backquote": "grave", "Comma": "comma", "Period": "period",
    "Slash": "slash", "Space": "space", "Enter": "Return", "NumpadEnter": "KP_Enter",
    "Escape": "Escape", "Backspace": "BackSpace", "Tab": "Tab", "CapsLock": "Caps_Lock",
    "Delete": "Delete", "Insert": "Insert", "Home": "Home", "End": "End",
    "PageUp": "Prior", "PageDown": "Next", "ArrowUp": "Up", "ArrowDown": "Down",
    "ArrowLeft": "Left", "ArrowRight": "Right", "ContextMenu": "Menu",
    "PrintScreen": "Print", "ScrollLock": "Scroll_Lock", "Pause": "Pause",
    "NumpadAdd": "KP_Add", "NumpadSubtract": "KP_Subtract", "NumpadMultiply": "KP_Multiply",
    "NumpadDivide": "KP_Divide", "NumpadDecimal": "KP_Decimal", "NumpadEqual": "KP_Equal",
    "ControlLeft": "Control_L", "ControlRight": "Control_R",
    "ShiftLeft": "Shift_L", "ShiftRight": "Shift_R",
    "AltLeft": "Alt_L", "AltRight": "Alt_R",
    "MetaLeft": "Super_L", "MetaRight": "Super_R",
}
for _i in range(1, 13):
    CODE_KEYSYM[f"F{_i}"] = f"F{_i}"
for _i in range(10):
    CODE_KEYSYM[f"Numpad{_i}"] = f"KP_{_i}"

MOD_CODES = {
    "ControlLeft", "ControlRight", "ShiftLeft", "ShiftRight",
    "AltLeft", "AltRight", "MetaLeft", "MetaRight",
}


def cursor_kind_from_name(name: str) -> str:
    """把 X11 光标名（Adwaita/XCursor 主题，如 hand2/xterm/fleur）映射成浏览器 CSS cursor 关键字。"""
    n = (name or "").strip().lower()
    if not n:
        return "default"

    def has(*ws):
        return any(w in n for w in ws)

    if has("zoom-in", "zoom_in"):
        return "zoom-in"
    if has("zoom-out", "zoom_out"):
        return "zoom-out"
    if has("context-menu", "context_menu"):
        return "context-menu"
    if has("not-allowed", "no-drop", "forbidden", "crossed_circle", "prohibited", "notallowed"):
        return "not-allowed"
    if has("wait", "watch", "busy"):
        return "progress" if has("half", "left_ptr_watch", "progress") else "wait"
    # 手型：hand2 / pointing_hand / pointer / link
    if has("hand", "pointer", "pointing", "link"):
        return "pointer"
    if has("xterm", "ibeam", "vertical_text", "text"):
        return "text"
    if has("crosshair", "cross"):
        return "crosshair"
    if has("grab", "fleur", "move", "all-scroll", "dnd-move", "openhand", "closedhand"):
        return "move"
    if has("col-resize", "sb_h_double_arrow", "size_hor", "ew-resize", "h_double",
           "left_side", "right_side"):
        return "ew-resize"
    if has("row-resize", "sb_v_double_arrow", "size_ver", "ns-resize", "v_double",
           "top_side", "bottom_side"):
        return "ns-resize"
    if has("fdiag", "nwse"):
        return "nwse-resize"
    if has("bdiag", "nesw"):
        return "nesw-resize"
    if has("top_left", "nw-resize"):
        return "nw-resize"
    if has("top_right", "ne-resize"):
        return "ne-resize"
    if has("bottom_left", "sw-resize"):
        return "sw-resize"
    if has("bottom_right", "se-resize"):
        return "se-resize"
    if has("n-resize"):
        return "n-resize"
    if has("s-resize"):
        return "s-resize"
    if has("e-resize"):
        return "e-resize"
    if has("w-resize"):
        return "w-resize"
    if has("copy", "dnd-copy"):
        return "copy"
    if has("alias"):
        return "alias"
    if has("help", "question_arrow"):
        return "help"
    return "default"


class _X11CursorShape:
    """用 libXfixes 的 XFixesGetCursorImage 读取当前光标名/序列（如 left_ptr / hand2 / xterm）。"""

    def __init__(self, display_name: str):
        self.ok = False
        self.dpy = None
        self.ct = None
        try:
            import ctypes
            self.ct = ctypes
            x11 = ctypes.CDLL("libX11.so.6")
            xf = ctypes.CDLL("libXfixes.so.3")
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XFree.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            xf.XFixesGetCursorImage.restype = ctypes.c_void_p
            xf.XFixesGetCursorImage.argtypes = [ctypes.c_void_p]

            class XFixesCursorImage(ctypes.Structure):
                _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                            ("width", ctypes.c_ushort), ("height", ctypes.c_ushort),
                            ("xhot", ctypes.c_ushort), ("yhot", ctypes.c_ushort),
                            ("cursor_serial", ctypes.c_ulong),
                            ("pixels", ctypes.c_void_p),
                            ("atom", ctypes.c_ulong),
                            ("name", ctypes.c_char_p)]

            self.x11, self.xf, self.Image = x11, xf, XFixesCursorImage
            dpy = x11.XOpenDisplay(display_name.encode() if display_name else None)
            if dpy:
                self.dpy = dpy
                self.ok = True
        except Exception:
            self.ok = False

    def get(self):
        """返回 (cursor_serial, raw_name) 或 None。"""
        if not self.ok or not self.dpy:
            return None
        ptr = self.xf.XFixesGetCursorImage(self.dpy)
        if not ptr:
            return None
        try:
            img = self.ct.cast(ptr, self.ct.POINTER(self.Image)).contents
            name = (img.name or b"").decode("utf-8", "ignore")
            return int(img.cursor_serial), name
        finally:
            try:
                self.x11.XFree(ptr)
            except Exception:
                pass

    def close(self):
        try:
            if self.dpy:
                self.x11.XCloseDisplay(self.dpy)
        except Exception:
            pass
        self.dpy = None
        self.ok = False
MOD_KEYSYM = {
    "ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "meta": "Super_L",
}


def code_to_keysym(code: str, key: str = "") -> Optional[str]:
    if not code:
        return None
    if code in CODE_KEYSYM:
        return CODE_KEYSYM[code]
    if code.startswith("Key") and len(code) == 4:
        return code[3].lower()
    if code.startswith("Digit") and len(code) == 6:
        return code[5]
    if code.startswith("Numpad") and len(code) == 7 and code[6].isdigit():
        return "KP_" + code[6]
    if len(key) == 1:
        return key.lower() if key.isalpha() else key
    return None


class X11Input:
    """X11 XTEST 注入（python-xlib）；没有 Xlib 时回退 xdotool。"""

    def __init__(self, display: str):
        self.display = display
        self.lock = threading.Lock()
        self.d = None
        self.xtest = None
        self.xk = None
        self.X = None
        self.x = 0
        self.y = 0
        self.mods: set = set()
        self._xf = None
        self._shape = None
        self._cur_serial = -1
        self._cur_info = None
        self._last_connect_try = 0.0
        self.x11_ready = False
        self._connect(initial=True)

    def _connect(self, initial: bool = False):
        """连接 X display（开机时服务可能早于 Xorg 就绪，失败后按需自动重试）。"""
        now = time.time()
        if not initial and now - self._last_connect_try < 1.0:
            return self.d is not None
        self._last_connect_try = now
        try:
            from Xlib import X, XK, display as xdisplay  # type: ignore
            from Xlib.ext import xtest  # type: ignore
            d = xdisplay.Display(self.display)
            self.d, self.xk, self.xtest, self.X = d, XK, xtest, X
            self.x11_ready = True
            self._xf = None
            try:
                q = d.screen().root.query_pointer()
                self.x, self.y = q.root_x, q.root_y
            except Exception:
                pass
            self._init_xfixes()
            log("X11 输入/光标已连接", self.display)
            return True
        except Exception as e:
            if initial or now - getattr(self, "_last_warn", 0) > 30:
                self._last_warn = now
                log("Xlib 不可用（稍后自动重试 / 暂回退 xdotool）：", e)
            self.d = None
            self.x11_ready = False
            if initial:
                out = subprocess.run(
                    [shutil.which("xdotool") or "xdotool", "getmouselocation", "--shell"],
                    capture_output=True, text=True,
                    env={**os.environ, "DISPLAY": self.display},
                ).stdout
                m = re.search(r"X=(\d+)", out)
                n = re.search(r"Y=(\d+)", out)
                self.x = int(m.group(1)) if m else self.x
                self.y = int(n.group(1)) if n else self.y
            return False

    def _ensure(self):
        if self.d is None:
            self._connect(initial=False)
        return self.d is not None

    def _init_xfixes(self):
        """初始化 XFixes 光标形状查询（读光标名称映射手型/文本等）。"""
        try:
            if self._shape is not None:
                self._shape.close()
        except Exception:
            pass
        self._shape = _X11CursorShape(self.display)

    def poll_cursor(self):
        """轮询真实指针：返回 (x, y, (serial, css_kind, raw_name) | None)。"""
        with self.lock:
            if self.d is None and not self._ensure():
                return None
            try:
                q = self.d.screen().root.query_pointer()
                x, y = int(q.root_x), int(q.root_y)
            except Exception:
                return None
            shape = None
            try:
                sh = self._shape
                if sh is not None:
                    g = sh.get()
                    if g is not None:
                        serial, name = g
                        shape = (serial, cursor_kind_from_name(name), name)
            except Exception:
                shape = None
            return x, y, shape

    def _sync(self):
        if self.d is not None:
            self.d.sync()

    def move_to(self, x: int, y: int):
        with self.lock:
            self._ensure()
            self.x, self.y = int(x), int(y)
            if self.d is not None:
                try:
                    self.xtest.fake_input(self.d, self.X.MotionNotify, x=self.x, y=self.y)
                    self._sync()
                    return
                except Exception as e:
                    log("xtest move 失败：", e)
            subprocess.run(
                [shutil.which("xdotool") or "xdotool", "mousemove", str(self.x), str(self.y)],
                env={**os.environ, "DISPLAY": self.display}, timeout=2,
            )

    def move_rel(self, dx: int, dy: int):
        self.move_to(self.x + int(dx), self.y + int(dy))

    def button(self, btn: int, down: bool):
        # 严格保留 4/5（滚轮上/下）与 6/7（横向），千万别 fallback 成 1（左键）！
        try:
            btn = int(btn)
        except Exception:
            btn = 1
        if btn not in (1, 2, 3, 4, 5, 6, 7):
            btn = 1
        with self.lock:
            self._ensure()
            if self.d is not None:
                try:
                    ev = self.X.ButtonPress if down else self.X.ButtonRelease
                    self.xtest.fake_input(self.d, ev, btn)
                    self._sync()
                    return
                except Exception as e:
                    log("xtest button 失败：", e)
            subprocess.run(
                [shutil.which("xdotool") or "xdotool", "mousedown" if down else "mouseup", str(btn)],
                env={**os.environ, "DISPLAY": self.display}, timeout=2,
            )

    def scroll(self, dy: int):
        steps = max(-15, min(15, int(dy)))
        btn = 4 if steps > 0 else 5
        for _ in range(abs(steps)):
            self.button(btn, True)
            self.button(btn, False)

    def _keysym_to_keycode(self, name: str) -> int:
        if self.d is None:
            return 0
        ks = self.xk.string_to_keysym(name)
        if ks == 0:
            return 0
        try:
            return self.d.keysym_to_keycode(ks)
        except Exception:
            return 0

    def key_down(self, name: str):
        with self.lock:
            self._ensure()
            if self.d is not None:
                kc = self._keysym_to_keycode(name)
                if kc:
                    self.xtest.fake_input(self.d, self.X.KeyPress, kc)
                    self._sync()
                    return
            subprocess.run(
                [shutil.which("xdotool") or "xdotool", "keydown", name],
                env={**os.environ, "DISPLAY": self.display}, timeout=2,
            )

    def key_up(self, name: str):
        with self.lock:
            self._ensure()
            if self.d is not None:
                kc = self._keysym_to_keycode(name)
                if kc:
                    self.xtest.fake_input(self.d, self.X.KeyRelease, kc)
                    self._sync()
                    return
            subprocess.run(
                [shutil.which("xdotool") or "xdotool", "keyup", name],
                env={**os.environ, "DISPLAY": self.display}, timeout=2,
            )

    def tap(self, name: str):
        """单键按下+弹起（带当前按住的修饰键）。"""
        self.key_down(name)
        self.key_up(name)

    def combo(self, mods: List[str], name: str):
        names = [MOD_KEYSYM.get(m, m) for m in mods or []]
        for n in names:
            self.key_down(n)
        self.tap(name)
        for n in reversed(names):
            self.key_up(n)

    def release_all(self):
        for m in list(self.mods):
            self.key_up(MOD_KEYSYM.get(m, m))
        self.mods.clear()

    # ---- 剪贴板 ----
    def get_clip(self) -> str:
        try:
            out = subprocess.run(
                [shutil.which("xclip") or "xclip", "-o", "-selection", "clipboard"],
                capture_output=True, timeout=1.5,
                env={**os.environ, "DISPLAY": self.display},
            )
            return out.stdout.decode("utf-8", "ignore") if out.returncode == 0 else ""
        except Exception:
            return ""

    def set_clip(self, text: str) -> bool:
        try:
            p = subprocess.run(
                [shutil.which("xclip") or "xclip", "-i", "-selection", "clipboard"],
                input=text.encode("utf-8"), timeout=2,
                env={**os.environ, "DISPLAY": self.display},
            )
            return p.returncode == 0
        except Exception:
            return False

    def type_text(self, text: str):
        """ASCII 直接逐字符键入；含非 ASCII 走剪贴板 + Ctrl+V（中文输入绕过输入法）。"""
        if not text:
            return
        if all(32 <= ord(c) < 127 or c in "\r\n\t" for c in text):
            xd = shutil.which("xdotool")
            if xd:
                subprocess.run(
                    [xd, "type", "--delay", "6", "--clearmodifiers", "--", text],
                    env={**os.environ, "DISPLAY": self.display},
                    capture_output=True, timeout=30,
                )
                return
            for ch in text:
                self.tap(self._char_keysym(ch))
            return
        self.set_clip(text)
        self.combo(["ctrl"], "v")

    @staticmethod
    def _char_keysym(ch: str) -> str:
        if ch == "\n":
            return "Return"
        if ch == "\t":
            return "Tab"
        if ch == " ":
            return "space"
        return ch


class WinInput:
    """Windows 输入：ctypes SendInput（鼠标绝对坐标 + Unicode 键盘）。"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.u = ctypes.windll.user32
        self.w = self.u.GetSystemMetrics(0), self.u.GetSystemMetrics(1)
        self.mods: set = set()
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class _INPUTunion(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTunion)]

        self.INPUT = INPUT
        self.MOUSEINPUT = MOUSEINPUT
        self.KEYBDINPUT = KEYBDINPUT
        # 光标形状（GetCursorInfo + 系统标准光标句柄比对）→ CSS 光标类型
        self._CURSORINFO = None
        self._cur_handles = {}
        try:
            class CURSORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                            ("hCursor", ctypes.c_void_p), ("ptScreenPos", wintypes.POINT)]
            self._CURSORINFO = CURSORINFO
            self.u.LoadCursorW.restype = ctypes.c_void_p
            self.u.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self.u.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
            for cid, kind in ((32649, "pointer"), (32513, "text"), (32515, "crosshair"),
                              (32514, "wait"), (32646, "move"), (32644, "ew-resize"),
                              (32645, "ns-resize"), (32642, "nwse-resize"),
                              (32643, "nesw-resize"), (32648, "not-allowed"),
                              (32651, "help")):
                try:
                    self._cur_handles[cid] = self.u.LoadCursorW(None, ctypes.c_void_p(cid)) or 0
                except Exception:
                    pass
        except Exception:
            self._CURSORINFO = None

    def _send(self, *inputs):
        n = len(inputs)
        arr = (self.INPUT * n)(*inputs)
        self.u.SendInput(n, arr, self.ctypes.sizeof(self.INPUT))

    def _mouse(self, dx, dy, data, flags):
        inp = self.INPUT(type=0)
        inp.u.mi = self.MOUSEINPUT(dx, dy, data, flags, 0, None)
        self._send(inp)

    def move_to(self, x, y):
        # SendInput 绝对坐标归一化到整个虚拟桌面（含多显示器负坐标/偏移）
        vx = self.u.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        vy = self.u.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
        vw = self.u.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
        vh = self.u.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
        if vw <= 0 or vh <= 0:
            vx = vy = 0
            vw, vh = self.u.GetSystemMetrics(0), self.u.GetSystemMetrics(1)
        ax = max(0, min(vw - 1, int(x) - vx))
        ay = max(0, min(vh - 1, int(y) - vy))
        self._mouse(int(ax * 65535 / max(1, vw - 1)), int(ay * 65535 / max(1, vh - 1)), 0,
                    0x0001 | 0x8000)

    def move_rel(self, dx, dy):
        self._mouse(int(dx), int(dy), 0, 0x0001)

    def button(self, btn, down):
        flags = {1: (0x0002, 0x0004), 2: (0x0020, 0x0040), 3: (0x0008, 0x0010)}
        fl = flags.get(btn, flags[1])[0 if down else 1]
        self._mouse(0, 0, 0, fl)

    def scroll(self, dy):
        self._mouse(0, 0, int(dy * 120), 0x0800)

    _VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "meta": 0x5B}

    def _vk(self, name: str) -> int:
        if len(name) == 1 and name.isalpha():
            return ord(name.upper())
        special = {
            "Return": 0x0D, "Escape": 0x1B, "BackSpace": 0x08, "Tab": 0x09, "space": 0x20,
            "Delete": 0x2E, "Insert": 0x2D, "Home": 0x24, "End": 0x23, "Prior": 0x21,
            "Next": 0x22, "Up": 0x26, "Down": 0x28, "Left": 0x25, "Right": 0x27,
            "Control_L": 0x11, "Control_R": 0xA2, "Shift_L": 0x10, "Shift_R": 0xA1,
            "Alt_L": 0x12, "Alt_R": 0xA5, "Super_L": 0x5B,
        }
        if name in special:
            return special[name]
        if name.startswith("F") and name[1:].isdigit():
            return 0x6F + int(name[1:])
        if len(name) == 1:
            return ord(name.upper())
        return 0

    def _key(self, vk: int, down: bool):
        inp = self.INPUT(type=1)
        inp.u.ki = self.KEYBDINPUT(vk, 0, 0 if down else 0x0002, 0, None)
        self._send(inp)

    def key_down(self, name: str):
        vk = self._vk(name)
        if vk:
            self._key(vk, True)

    def key_up(self, name: str):
        vk = self._vk(name)
        if vk:
            self._key(vk, False)

    def tap(self, name: str):
        self.key_down(name)
        self.key_up(name)

    def combo(self, mods, name):
        for m in mods:
            self.key_down(MOD_KEYSYM.get(m, m))
        self.tap(name)
        for m in reversed(mods):
            self.key_up(MOD_KEYSYM.get(m, m))

    def release_all(self):
        self.mods.clear()

    def get_clip(self) -> str:
        try:
            import ctypes
            u = self.ctypes.windll.user32
            k = self.ctypes.windll.kernel32
            u.OpenClipboard(None)
            try:
                h = u.GetClipboardData(13)  # CF_UNICODETEXT
                if not h:
                    return ""
                k.GlobalLock.restype = ctypes.c_void_p
                ptr = k.GlobalLock(h)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    k.GlobalUnlock(h)
            finally:
                u.CloseClipboard()
        except Exception:
            return ""

    def set_clip(self, text: str) -> bool:
        try:
            import ctypes
            from ctypes import wintypes
            u = self.ctypes.windll.user32
            k = self.ctypes.windll.kernel32
            data = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(data)
            k.GlobalAlloc.restype = ctypes.c_void_p
            k.GlobalLock.restype = ctypes.c_void_p
            k.GlobalLock.argtypes = [ctypes.c_void_p]
            k.GlobalUnlock.argtypes = [ctypes.c_void_p]
            u.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
            h = k.GlobalAlloc(0x0002, size)
            ptr = k.GlobalLock(h)
            ctypes.memmove(ptr, data, size)
            k.GlobalUnlock(h)
            u.OpenClipboard(None)
            try:
                u.EmptyClipboard()
                u.SetClipboardData(13, h)
            finally:
                u.CloseClipboard()
            return True
        except Exception:
            return False

    def cursor_pos(self):
        try:
            import ctypes
            from ctypes import wintypes
            pt = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        except Exception:
            pass
        return 0, 0

    def poll_cursor(self):
        try:
            import ctypes
            from ctypes import wintypes
            pt = wintypes.POINT()
            x, y = 0, 0
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                x, y = int(pt.x), int(pt.y)
            shape = None
            if self._CURSORINFO is not None:
                ci = self._CURSORINFO()
                ci.cbSize = ctypes.sizeof(self._CURSORINFO)
                if self.u.GetCursorInfo(ctypes.byref(ci)) and ci.hCursor:
                    h = int(ci.hCursor)
                    kind = "default"
                    for cid, k in self._cur_handles.items():
                        if h and self._cur_handles.get(cid) == h:
                            kind = k
                            break
                    shape = (h, kind, str(h))
            return x, y, shape
        except Exception:
            return 0, 0, None

    def type_text(self, text: str):
        """SendInput KEYEVENTF_UNICODE：中文/emoji 直接进（多数应用支持，不依赖输入法）。"""
        if not text:
            return
        for ch in text:
            code = ord(ch)
            if ch == "\n":
                self.tap("Return")
                continue
            if ch == "\t":
                self.tap("Tab")
                continue
            for down in (True, False):
                inp = self.INPUT(type=1)
                inp.u.ki = self.KEYBDINPUT(0, code, 0x0004 | (0 if down else 0x0002), 0, None)
                self._send(inp)
            time.sleep(0.002)


# --------------------------------------------------------------------------- #
# WebSocket 工具
# --------------------------------------------------------------------------- #
# ---- Wayland 远程输入（dotool 优先，ydotool / wtype / wl-clipboard 辅助；否则回退 XWayland） ----
WAYLAND_KEYSYM_MAP = {
    "Control_L": "ctrl", "Control_R": "ctrl", "Shift_L": "shift", "Shift_R": "shift",
    "Alt_L": "alt", "Alt_R": "alt", "Super_L": "super", "Super_R": "super",
    "Return": "enter", "KP_Enter": "enter", "BackSpace": "backspace",
    "Escape": "esc", "Tab": "tab", "space": "space", "Delete": "delete",
    "Insert": "insert", "Home": "home", "End": "end", "Prior": "pageup",
    "Next": "pagedown", "Up": "up", "Down": "down", "Left": "left",
    "Right": "right", "Print": "print", "Menu": "menu", "Pause": "pause",
    "minus": "minus", "equal": "equal", "comma": "comma", "period": "period",
    "slash": "slash", "backslash": "backslash", "semicolon": "semicolon",
    "apostrophe": "apostrophe", "grave": "grave", "bracketleft": "bracketleft",
    "bracketright": "bracketright", "KP_Add": "kpadd", "KP_Subtract": "kpsubtract",
    "KP_Multiply": "kpmultiply", "KP_Divide": "kpdivide", "KP_Decimal": "kpdot",
    "KP_Equal": "kpequal",
}
for _i in range(1, 13):
    WAYLAND_KEYSYM_MAP[f"F{_i}"] = f"f{_i}"
_WAYLAND_BTN = {1: "left", 2: "middle", 3: "right"}
_YDOTOOL_BTN = {1: ("0x40", "0x80"), 2: ("0x42", "0x82"), 3: ("0x41", "0x81")}


def wayland_key_name(ks: str) -> str:
    if not ks:
        return ""
    if ks in WAYLAND_KEYSYM_MAP:
        return WAYLAND_KEYSYM_MAP[ks]
    low = ks.lower()
    if low in ("return", "enter"):
        return "enter"
    if low in ("esc", "escape"):
        return "esc"
    if len(low) == 1:
        return low
    return low


class WaylandInput:
    """Wayland 输入注入：dotool（推荐，uinput 脚本）、ydotool、wtype、wl-clipboard。

    dotool 命令通过 stdin 传入：mouseto/click/key/keydown/keyup/type/wheel。
    若两者都未安装，则尝试回退到 XWayland 的 X11Input（只能控制 X11 应用）。
    """

    def __init__(self, display: str = ""):
        self.display = display
        self.lock = threading.Lock()
        self.mods: set = set()
        self.x = 0
        self.y = 0
        self.dotool = shutil.which("dotool")
        self.ydotool = shutil.which("ydotool")
        self.wtype = shutil.which("wtype")
        self.wl_copy = shutil.which("wl-copy")
        self.wl_paste = shutil.which("wl-paste")
        self.fallback = None
        if not (self.dotool or self.ydotool):
            log("Wayland 输入工具缺失（建议安装 dotool 或 ydotool），尝试 XWayland 回退")
            try:
                self.fallback = X11Input(display)
            except Exception:
                self.fallback = None

    def _run(self, argv: List[str], data: Optional[bytes] = None) -> bool:
        try:
            r = subprocess.run(argv, input=data, timeout=3,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0
        except Exception:
            return False

    def _dotool(self, *lines: str) -> bool:
        if not self.dotool or not lines:
            return False
        return self._run([self.dotool], ("\n".join(lines) + "\n").encode())

    def _move(self, x: int, y: int):
        self.x, self.y = int(x), int(y)
        if self.dotool:
            self._dotool(f"mouseto {self.x} {self.y}")
        elif self.ydotool:
            self._run([self.ydotool, "mousemove", "-a", "-x", str(self.x), "-y", str(self.y)])

    def move_to(self, x: int, y: int):
        with self.lock:
            if self.fallback is not None:
                return self.fallback.move_to(x, y)
            self._move(x, y)

    def move_rel(self, dx: int, dy: int):
        dx, dy = int(dx), int(dy)
        with self.lock:
            if self.fallback is not None:
                return self.fallback.move_rel(dx, dy)
            self.x += dx
            self.y += dy
            if self.dotool:
                self._dotool(f"mousemove {dx} {dy}")
            elif self.ydotool:
                self._run([self.ydotool, "mousemove", str(dx), str(dy)])

    def button(self, btn: int, down: bool):
        try:
            btn = int(btn)
        except Exception:
            btn = 1
        if btn not in (1, 2, 3):
            btn = 1
        with self.lock:
            if self.fallback is not None:
                return self.fallback.button(btn, down)
            if self.dotool:
                nm = _WAYLAND_BTN[btn]
                self._dotool(f"{'buttondown' if down else 'buttonup'} {nm}")
            elif self.ydotool:
                code = _YDOTOOL_BTN[btn][0 if down else 1]
                self._run([self.ydotool, "click", code])

    def scroll(self, dy: int):
        steps = max(-15, min(15, int(dy)))
        with self.lock:
            if self.fallback is not None:
                return self.fallback.scroll(steps)
            if not steps:
                return
            if self.dotool:
                self._dotool(f"wheel {steps}")
            elif self.ydotool:
                self._run([self.ydotool, "click", "0x04" if steps > 0 else "0x08"])

    def key_down(self, name: str):
        with self.lock:
            if self.fallback is not None:
                return self.fallback.key_down(name)
            k = wayland_key_name(name)
            if not k:
                return
            if self.dotool:
                self._dotool(f"keydown {k}")
            elif self.ydotool:
                self._run([self.ydotool, "key", k + ":1"])

    def key_up(self, name: str):
        with self.lock:
            if self.fallback is not None:
                return self.fallback.key_up(name)
            k = wayland_key_name(name)
            if not k:
                return
            if self.dotool:
                self._dotool(f"keyup {k}")
            elif self.ydotool:
                self._run([self.ydotool, "key", k + ":0"])

    def tap(self, name: str):
        with self.lock:
            if self.fallback is not None:
                return self.fallback.tap(name)
            k = wayland_key_name(name)
            if not k:
                return
            if self.dotool:
                self._dotool(f"key {k}")
            elif self.ydotool:
                self._run([self.ydotool, "key", k])

    def combo(self, mods, name: str):
        with self.lock:
            if self.fallback is not None:
                return self.fallback.combo(mods, name)
            k = wayland_key_name(name)
            if not k:
                return
            parts = []
            for m in mods or []:
                parts.append(wayland_key_name(MOD_KEYSYM.get(m, str(m))))
            parts.append(k)
            combo = "+".join(p for p in parts if p)
            if self.dotool:
                self._dotool(f"key {combo}")

    def type_text(self, text: str):
        if not text:
            return
        with self.lock:
            if self.fallback is not None:
                return self.fallback.type_text(text)
            if self.wtype:
                for i, chunk in enumerate(text.split("\n")):
                    if i > 0:
                        self._run([self.wtype, "-k", "Return"])
                    if chunk:
                        self._run([self.wtype, "--", chunk])
                return
            if self.dotool:
                for i, chunk in enumerate(text.split("\n")):
                    if i > 0:
                        self._dotool("key enter")
                    if chunk:
                        self._dotool(f"type {chunk}")

    def poll_cursor(self):
        if self.fallback is not None:
            return self.fallback.poll_cursor()
        return None

    def get_clip(self) -> str:
        if self.fallback is not None:
            return self.fallback.get_clip()
        if not self.wl_paste:
            return ""
        try:
            r = subprocess.run([self.wl_paste, "--no-newline"], capture_output=True, timeout=2)
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
        except Exception:
            pass
        return ""

    def set_clip(self, text: str) -> bool:
        if self.fallback is not None:
            return self.fallback.set_clip(text)
        if not self.wl_copy:
            return False
        try:
            r = subprocess.run([self.wl_copy], input=str(text).encode(), timeout=2,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0
        except Exception:
            return False

    def release_all(self):
        if self.fallback is not None:
            try:
                return self.fallback.release_all()
            except Exception:
                pass
        for m in list(self.mods):
            self.mods.discard(m)
        try:
            for k in ("Control_L", "Shift_L", "Alt_L", "Super_L"):
                self.key_up(k)
        except Exception:
            pass


WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def ws_frame(opcode: int, payload: bytes) -> bytes:
    hdr = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        hdr += bytes([n])
    elif n < 65536:
        hdr += bytes([126]) + struct.pack(">H", n)
    else:
        hdr += bytes([127]) + struct.pack(">Q", n)
    return hdr + payload


async def ws_read(reader: asyncio.StreamReader) -> Tuple[int, bytes]:
    """读一条完整消息（处理分片）；返回 (opcode, payload)。EOF 抛 EOFError。"""
    frag = bytearray()
    first_opcode = None
    while True:
        try:
            b1, b2 = await reader.readexactly(2)
        except (asyncio.IncompleteReadError, ConnectionError):
            raise EOFError()
        fin = b1 & 0x80
        opcode = b1 & 0x0F
        masked = b2 & 0x80
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", await reader.readexactly(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", await reader.readexactly(8))[0]
        if ln > MAX_WS_MSG:
            raise EOFError("message too big")
        mask = await reader.readexactly(4) if masked else b""
        payload = await reader.readexactly(ln) if ln else b""
        if masked and payload:
            payload = bytes(c ^ mask[i & 3] for i, c in enumerate(payload))
        if len(frag) + len(payload) > MAX_WS_MSG:
            raise EOFError("message too big")
        if opcode in (0x8, 0x9, 0xA):  # close / ping / pong
            if opcode == 0x8:
                raise EOFError("close")
            return opcode, payload
        if opcode != 0:
            first_opcode = opcode
        frag.extend(payload)
        if fin:
            return first_opcode or 0x1, bytes(frag)


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class Client:
    def __init__(self, cid: int, writer: asyncio.StreamWriter, peer: str):
        self.cid = cid
        self.writer = writer
        self.peer = peer
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=16)
        self.queued_bytes = 0
        self.authed = False
        self.audio = False
        self.need_resync = True
        self.closed = False
        self.dropped = 0
        self.agent = None
        self.token_label = ""

    def offer(self, data: bytes) -> bool:
        if self.closed:
            return False
        try:
            self.queue.put_nowait(data)
            self.queued_bytes += len(data)
            return True
        except asyncio.QueueFull:
            self.dropped += 1
            # 队列堵住：丢弃积压并请求全屏重传（丢帧会让画面残缺）
            self.need_resync = True
            if self.agent is not None:
                try:
                    self.agent.request_resync(self.cid)
                except Exception:
                    pass
            while not self.queue.empty():
                try:
                    self.queue.get_nowait()
                except Exception:
                    break
            self.queued_bytes = 0
            return False

    def offer_text(self, obj: dict) -> bool:
        return self.offer(ws_frame(0x1, json.dumps(obj, ensure_ascii=False).encode()))

    def offer_audio(self, data: bytes) -> bool:
        """音频小包：队列有积压（视频帧排队）时直接丢弃，绝不触发视频 resync 或排队增延迟。"""
        if self.closed:
            return False
        if self.queue.qsize() >= 4:
            return False
        try:
            self.queue.put_nowait(data)
            self.queued_bytes += len(data)
            return True
        except asyncio.QueueFull:
            return False

    async def sender(self):
        try:
            while not self.closed:
                data = await self.queue.get()
                if data is None:
                    break
                self.queued_bytes = max(0, self.queued_bytes - len(data))
                self.writer.write(data)
                await self.writer.drain()
        except Exception:
            self.closed = True


# --------------------------------------------------------------------------- #
# 抓屏/编码工作线程
# --------------------------------------------------------------------------- #
class StreamWorker(threading.Thread):
    """独立线程：XShm 抓帧 → 差分 → 编码（PNG 小块 / JPEG 大块）→ 事件循环广播。

    延迟优先策略：
    - 每客户端带宽预算 budget（字节/秒）由拥塞控制维护：net_monitor 采样发送队列+内核写缓冲，
      积压上来就快速下调（少发/降质/降帧），空闲再缓慢恢复；公网来源（经 frpc）预算保守。
    - 有效帧率随预算变化（24 → 14 → 9 → 6）：链路紧张时宁愿少帧也不要排队积压。
    - 每帧字节数用 EMA 对比「预算/帧率」动态调 JPEG 质量；
    - 小块（PNG 无损，文字锐利）仅在预算充足时启用，链路紧张时退回小 JPEG 4:2:0；
    - 新连入/重连整屏重传一律 JPEG（快、小，避免 1MB PNG 把首次画面/重连拖死）。
    """

    def __init__(self, agent):
        super().__init__(daemon=True, name="rd-stream")
        self.a = agent
        self.wake = threading.Event()
        self.stop_ev = threading.Event()
        self.capture = None
        self.grabber = None
        self.grab_pending = False
        self.prev = None
        self.active_until = 0.0
        self.q = QUALITY_DEFAULT
        self.seq = 0
        self.ema = 30000.0
        self.cap_monitor = None
        self.cap_key = None
        self.last_mon_check = 0.0
        self.budget = float(BPS_LOOPBACK_START)
        self.next_t = 0.0
        self.boost_until = 0.0
        self.refine = None       # 待无损/高质补帧区域 (x0,y0,x1,y1)
        self.refine_y = 0
        self.refine_next_t = 0.0
        self.last_change = 0.0
        self.debug = os.environ.get("RD_DEBUG") == "1"
        self.dbg_t0 = time.time()
        self.dbg_frames = 0
        self.dbg_cap = 0.0
        self.dbg_enc = 0.0
        self.dbg_sent = 0

    def eff_fps(self, active: bool) -> int:
        b = self.budget
        now = time.monotonic()
        if now < self.boost_until:
            if b >= 700_000:
                return BOOST_FPS
            if b >= 350_000:
                return 30
            if b >= 200_000:
                return 20
            return 12
        if not active:
            if self.refine is not None and now - self.last_change > REFINE_AFTER:
                if b >= 600_000:
                    return 24
                if b >= 300_000:
                    return 15
            return IDLE_FPS
        if b >= 1_200_000:
            return ACTIVE_FPS
        if b >= 700_000:
            return 30
        if b >= 450_000:
            return 20
        if b >= 250_000:
            return 12
        if b >= 150_000:
            return 8
        return 6

    def boost(self):
        """键鼠输入到达：短时升到 60fps；仅在进入冲刺时唤醒一次（避免每个 mousemove 打断节拍）。"""
        now = time.monotonic()
        first = now >= self.boost_until
        self.boost_until = max(self.boost_until, now + BOOST_HOLD)
        if first:
            self.wake.set()

    def adapt_budget(self):
        """按发送积压做拥塞控制。"""
        cap = self.a.bps_cap()
        bl = self.a.backlog
        b = self.budget
        if bl > 260_000:
            b *= 0.55
        elif bl > 90_000:
            b *= 0.82
        elif bl < 6_000:
            b = b * 1.012 + 800
        else:
            b *= 1.003
        b = max(BPS_MIN, min(cap, b))
        if self.debug and abs(b - self.budget) > self.budget * 0.25 and time.time() - self.dbg_t0 > 2:
            log(f"[net] budget {int(self.budget / 1024)}→{int(b / 1024)}KB/s backlog={int(bl / 1024)}KB")
        self.budget = b

    def _adapt_q(self, total: int):
        self.ema = 0.75 * self.ema + 0.25 * total
        budget_frame = min(self.budget / max(1, self.eff_fps(True)), FRAME_BYTES_SOFT)
        ratio = self.ema / max(1.0, budget_frame)
        if ratio > 2.0:
            self.q = max(QUALITY_MIN, self.q - 6)
        elif ratio > 1.1:
            self.q = max(QUALITY_MIN, self.q - 3)
        elif ratio < 0.5:
            self.q = min(QUALITY_MAX, self.q + 2)

    def run(self):
        a = self.a
        while not self.stop_ev.is_set():
            try:
                if not a.clients:
                    if self.grabber is not None:
                        try:
                            self.grabber.close()
                        except Exception:
                            pass
                        self.grabber = None
                        self.grab_pending = False
                    if self.capture is not None:
                        try:
                            self.capture.close()
                        except Exception:
                            pass
                        self.capture = None
                    self.prev = None
                    self.active_until = 0.0
                    self.wake.wait(0.08)
                    self.wake.clear()
                    continue
                # 分辨率/显示器布局变化检测（节流）：枚举在工作线程，状态/广播交事件循环
                now_m = time.monotonic()
                if now_m - self.last_mon_check >= MONITOR_CHECK_INTERVAL:
                    self.last_mon_check = now_m
                    try:
                        mons = a.enumerate_monitors_now()
                    except Exception:
                        mons = None
                    if mons and mons != a.monitors:
                        a.refresh_monitors(mons)
                # 切换显示器或分辨率变化：释放旧抓屏重建（区域/尺寸不同）
                cur_mon = a.cur_monitor()
                cur_key = (a.monitor_i, int(cur_mon["x"]), int(cur_mon["y"]),
                           int(cur_mon["w"]), int(cur_mon["h"]))
                if self.capture is not None and self.cap_key != cur_key:
                    try:
                        self.grabber.close()
                    except Exception:
                        pass
                    try:
                        self.capture.close()
                    except Exception:
                        pass
                    self.capture = None
                    self.grabber = None
                    self.grab_pending = False
                    self.prev = None
                if self.capture is None:
                    mon = a.cur_monitor()
                    self.capture = make_capture(a.display, mon, getattr(a, "backend", None))
                    self.cap_monitor = a.monitor_i
                    self.cap_key = cur_key
                    self.grabber = GrabThread(self.capture, self.stop_ev,
                                              use_shm=isinstance(self.capture, XShmCapture))
                    self.grabber.start()
                    self.grab_pending = False
                    self.prev = None
                    self.q = QUALITY_DEFAULT
                    self.ema = 30000.0
                    self.budget = a.budget_start()
                    self.active_until = time.monotonic() + ACTIVE_HOLD

                now = time.monotonic()
                active = now < self.active_until
                if not self.grab_pending:
                    self.grabber.request()
                    self.grab_pending = True
                item = self.grabber.acquire(1.0)
                if item is None:
                    continue
                frame, slot, grab_ms = item
                self.grab_pending = False
                t0 = time.monotonic()
                h, w = frame.shape
                if (w, h) != (a.w, a.h) and self.cap_key == cur_key:
                    # 仅在抓屏本身与当前显示器一致时以帧尺寸修正（避免旧抓屏帧覆盖刚刷新的分辨率）
                    a.call_soon(a.set_screen, w, h)

                resync_ids = a.pop_resync()
                if resync_ids:
                    data = self.encode_reset(frame)
                    self.prev = frame.copy()
                    a.call_soon(a.deliver, data, resync_ids, False)
                    self.active_until = time.monotonic() + ACTIVE_HOLD
                    self.last_change = time.monotonic()
                elif self.prev is None or self.prev.shape != frame.shape:
                    self.prev = frame.copy()
                else:
                    grid = dirty_grid(frame, self.prev, BLOCK)
                    if grid is not None and grid.any():
                        self.active_until = time.monotonic() + ACTIVE_HOLD
                        self.last_change = time.monotonic()
                        if grid.mean() > LARGE_AREA_RATIO:
                            data = self.encode_big(frame)
                            self.prev = frame.copy()
                            self.mark_refine(0, 0, w, h)
                            a.call_soon(a.deliver, data, None, False)
                        else:
                            rects = merge_rects(grid, w, h, BLOCK)
                            if len(rects) > MAX_RECTS:
                                rects.sort(key=lambda r: r[2] * r[3], reverse=True)
                                rects = rects[:MAX_RECTS]
                            dirty_px = int(grid.sum()) * BLOCK * BLOCK
                            used_bbox = False
                            if len(rects) >= 7:
                                bx0 = min(r[0] for r in rects)
                                by0 = min(r[1] for r in rects)
                                bx1 = max(r[0] + r[2] for r in rects)
                                by1 = max(r[1] + r[3] for r in rects)
                                barea = (bx1 - bx0) * (by1 - by0)
                                # 多块分散运动 → 脏区外接框单张 JPEG（1 次编码 1 次解码，稳 30fps）
                                if barea <= 0.85 * w * h and dirty_px >= 0.03 * barea:
                                    data = self.encode_region(frame, bx0, by0, bx1 - bx0, by1 - by0)
                                    self.prev[by0:by1, bx0:bx1] = frame[by0:by1, bx0:bx1]
                                    self.mark_refine(bx0, by0, bx1, by1)
                                    a.call_soon(a.deliver, data, None, False)
                                    used_bbox = True
                            if not used_bbox:
                                fast = self.budget >= 500_000
                                rects = merge_close_rects(
                                    rects, target_count=8 if fast else 16,
                                    max_waste=0.35 if fast else 0.20)
                                data, jbbox = self.encode_rects(frame, rects)
                                if jbbox is not None:
                                    self.mark_refine(*jbbox)
                                for (x, y, ww, hh) in rects:
                                    self.prev[y:y + hh, x:x + ww] = frame[y:y + hh, x:x + ww]
                                a.call_soon(a.deliver, data, None, False)
                    else:
                        # 静止：画面没有变化 → 若之前运动/压缩留下不清晰区域，空闲时自动补清晰
                        if (self.refine is not None and
                                time.monotonic() - self.last_change > REFINE_AFTER):
                            nowm = time.monotonic()
                            if (nowm >= self.refine_next_t and self.budget >= 180_000
                                    and a.backlog < 60_000):
                                rdata = self.refine_step(frame)
                                if rdata is not None:
                                    self.refine_next_t = nowm + REFINE_INTERVAL
                                    a.call_soon(a.deliver, rdata, None, False)

                self.grabber.release(slot)
                self.adapt_budget()

                elapsed = time.monotonic() - t0
                if self.debug:
                    self.dbg_frames += 1
                    self.dbg_cap += grab_ms
                    self.dbg_enc += time.monotonic() - t0
                    self.dbg_sent += len(data) if 'data' in locals() else 0
                    nowd = time.time()
                    if nowd - self.dbg_t0 >= 3.0:
                        n = max(1, self.dbg_frames)
                        log(f"[dbg] {n / (nowd - self.dbg_t0):.1f}轮/s "
                            f"cap={self.dbg_cap / n:.1f}ms "
                            f"enc={self.dbg_enc / n * 1000:.1f}ms q={self.q} "
                            f"budget={int(self.budget / 1024)}KB/s "
                            f"backlog={int(a.backlog / 1024)}KB "
                            f"sent={int(self.dbg_sent / 3 / 1024)}KB/s "
                            f"eff_fps={self.eff_fps(time.monotonic() < self.active_until)}")
                        self.dbg_t0 = nowd
                        self.dbg_frames = 0
                        self.dbg_cap = 0.0
                        self.dbg_enc = 0.0
                        self.dbg_sent = 0
                # deadline 节拍：目标 30fps，单帧慢了下一轮自动缩短等待抵消抖动
                now_end = time.monotonic()
                period = 1.0 / max(1, self.eff_fps(now_end < self.active_until))
                if self.next_t == 0.0 or now_end - self.next_t > 3 * period or now_end < self.next_t - 3 * period:
                    self.next_t = now_end
                self.next_t += period
                delay = self.next_t - time.monotonic()
                grab_lead = 0.008
                if delay > grab_lead + 0.004:
                    # 长间隔（静止/慢帧率）：先睡到临近下一节拍再抓屏，避免抓到的帧在睡眠里变旧
                    self.wake.wait(delay - grab_lead)
                    if self.wake.is_set():
                        self.wake.clear()
                        self.next_t = 0.0
                        continue
                    if not self.stop_ev.is_set():
                        self.grabber.request()
                        self.grab_pending = True
                    d2 = self.next_t - time.monotonic()
                    if d2 > 0.0005:
                        self.wake.wait(d2)
                        if self.wake.is_set():
                            self.wake.clear()
                            self.next_t = 0.0
                elif delay > 0.0005:
                    self.wake.wait(delay)
                    if self.wake.is_set():
                        self.wake.clear()
                        self.next_t = 0.0
                else:
                    self.next_t = now_end   # 落后：下一轮立刻继续，不累积欠账
            except EOFError as e:
                log("抓屏失败，重启：", e)
                if self.grabber is not None:
                    try:
                        self.grabber.close()
                    except Exception:
                        pass
                    self.grabber = None
                if self.capture is not None:
                    try:
                        self.capture.close()
                    except Exception:
                        pass
                    self.capture = None
                self.grab_pending = False
                self.prev = None
                self.last_mon_check = 0.0   # 立即重查显示器/分辨率，避免旧尺寸死循环
                a.call_soon(a.mark_all_resync)
                self.stop_ev.wait(0.25)
            except Exception as e:
                log("stream worker err:", repr(e))
                if self.grabber is not None:
                    try:
                        self.grabber.close()
                    except Exception:
                        pass
                    self.grabber = None
                    if self.capture is not None:
                        try:
                            self.capture.close()
                        except Exception:
                            pass
                        self.capture = None
                    self.grab_pending = False
                    self.prev = None
                self.stop_ev.wait(0.25)

    def mark_refine(self, x0: int, y0: int, x1: int, y1: int):
        """记录一段用 JPEG 发送/可能不够清晰的区域，等画面静止后自动补清晰（PNG 或 q88 444）。"""
        if self.refine is None:
            self.refine = [x0, y0, x1, y1]
            self.refine_y = y0
        else:
            r = self.refine
            r[0] = min(r[0], x0); r[1] = min(r[1], y0)
            r[2] = max(r[2], x1); r[3] = max(r[3], y1)
            if self.refine_y < r[1]:
                self.refine_y = r[1]

    def refine_step(self, frame):
        """静止补帧：每次处理一条横带，链路充裕用 PNG 无损，窄带用 JPEG q88 4:4:4。"""
        if self.refine is None:
            return None
        h, w = frame.shape
        x0, y0, x1, y1 = self.refine
        x0 = max(0, min(w, x0)); x1 = max(0, min(w, x1))
        y0 = max(0, min(h, y0)); y1 = max(0, min(h, y1))
        if x1 <= x0 or y1 <= y0 or self.refine_y >= y1:
            self.refine = None
            return None
        by = max(y0, self.refine_y)
        band_h = min(REFINE_BAND_H, y1 - by)
        bx2, by2 = x1, by + band_h
        bgra = frame.view(np.uint8).reshape(h, w, 4)[by:by2, x0:bx2]
        if not bgra.flags["C_CONTIGUOUS"]:
            bgra = np.ascontiguousarray(bgra)
        bw, bh = bx2 - x0, by2 - by
        fast = self.budget >= 650_000
        fmt = 1
        payload = None
        if fast:
            p = encode_png(bgra)
            if len(p) <= 450_000:
                payload, fmt = p, 2
        if payload is None:
            q = 90 if self.budget >= 400_000 else 86
            payload = encode_jpeg(bgra, q, True)
            fmt = 1
        self.prev[by:by2, x0:bx2] = frame[by:by2, x0:bx2]
        self.refine_y = by2
        if self.refine_y >= y1:
            self.refine = None
        return self._pack(1, [(x0, by, bw, bh, fmt, payload)])

    def _pack(self, ftype: int, parts) -> bytes:
        """单条 WS 二进制消息打包：头 6B + N×[13B 头 + payload]。
        type: 1=增量绘制, 2=清屏后绘制（整屏）；fmt: 1=JPEG, 2=PNG。"""
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        out = [struct.pack(">BBI", ftype, len(parts), self.seq)]
        for (x, y, ww, hh, fmt, payload) in parts:
            out.append(struct.pack(">HHHHBI", x, y, ww, hh, fmt, len(payload)))
            out.append(payload)
        return b"".join(out)

    def encode_reset(self, frame) -> bytes:
        """整屏重传：直连/高带宽用 PNG 无损（最清晰）；窄带回 JPEG q84 4:4:4，静止后自动补清晰。"""
        h, w = frame.shape
        bgra = frame.view(np.uint8).reshape(h, w, 4)
        if self.budget >= 800_000:
            png = encode_png(bgra)
            if len(png) <= 1_800_000:
                self.refine = None
                self.refine_y = 0
                return self._pack(2, [(0, 0, w, h, 2, png)])
        fast = self.budget >= 380_000
        q = int(max(74, min(86, self.q))) if fast else int(max(60, min(78, self.q)))
        payload = encode_jpeg(bgra, q, fast)
        self.ema = 0.75 * self.ema + 0.25 * len(payload)
        self.mark_refine(0, 0, w, h)
        return self._pack(2, [(0, 0, w, h, 1, payload)])

    def encode_region(self, frame, x: int, y: int, ww: int, hh: int) -> bytes:
        """区域单张 JPEG（多块分散运动时用外接框）：q≤64 4:2:0，一次编码。"""
        h, w = frame.shape
        bgra = frame.view(np.uint8).reshape(h, w, 4)[y:y + hh, x:x + ww]
        if not bgra.flags["C_CONTIGUOUS"]:
            bgra = np.ascontiguousarray(bgra)
        cap = 58 if (time.monotonic() < self.boost_until and self.budget >= 700_000) else 68
        q = int(min(self.q, cap if self.budget >= 300_000 else 56))
        payload = encode_jpeg_motion(bgra, q, False)
        self._adapt_q(len(payload))
        return self._pack(1, [(x, y, ww, hh, 1, payload)])

    def encode_big(self, frame) -> bytes:
        """整屏大变化（视频/滚动）：q≤64、4:2:0 低成本 JPEG，直接覆盖（type=1，不清屏不闪烁）。"""
        h, w = frame.shape
        bgra = frame.view(np.uint8).reshape(h, w, 4)
        cap = 58 if (time.monotonic() < self.boost_until and self.budget >= 700_000) else 68
        q = int(min(self.q, cap if self.budget >= 300_000 else 56))
        payload = encode_jpeg_motion(bgra, q, False)
        self._adapt_q(len(payload))
        return self._pack(1, [(0, 0, w, h, 1, payload)])

    def encode_rects(self, frame, rects) -> bytes:
        h, w = frame.shape
        bgra = frame.view(np.uint8).reshape(h, w, 4)
        if self.budget >= 600_000:
            png_area, png_bytes_max = PNG_MAX_AREA, PNG_MAX_BYTES
        elif self.budget >= 450_000:
            png_area, png_bytes_max = 16384, 14000
        elif self.budget >= 200_000:
            png_area, png_bytes_max = 4096, 5000
        else:
            png_area, png_bytes_max = 0, 0
        motion = len(rects) > 4
        if motion:
            png_area, png_bytes_max = 0, 0    # 运动帧（多块）不走 PNG，全 JPEG 提速
        png_left = 10                         # 每帧最多尝试 10 次 PNG
        parts = []
        total = 0
        jx0 = jy0 = 1 << 30
        jx1 = jy1 = 0
        for (x, y, ww, hh) in rects:
            crop = bgra[y:y + hh, x:x + ww]
            area = ww * hh
            payload = fmt = None
            if area <= png_area and png_left > 0:
                png_left -= 1
                p = encode_png(crop)
                if len(p) <= png_bytes_max:
                    payload, fmt = p, 2
            if payload is None:
                if area > 250_000:
                    payload, fmt = encode_jpeg_motion(crop, min(self.q, 68), False), 1
                elif motion:
                    capm = 56 if (time.monotonic() < self.boost_until and self.budget >= 700_000) else 66
                    payload, fmt = encode_jpeg(crop, min(self.q, capm), False), 1
                else:
                    s444 = self.q >= 68 and self.budget >= 320_000
                    payload, fmt = encode_jpeg(crop, self.q, s444), 1
                if fmt == 1:
                    jx0 = min(jx0, x); jy0 = min(jy0, y)
                    jx1 = max(jx1, x + ww); jy1 = max(jy1, y + hh)
            total += len(payload)
            parts.append((x, y, ww, hh, fmt, payload))
        self._adapt_q(total)
        jbbox = (jx0, jy0, jx1, jy1) if jx1 > jx0 else None
        return self._pack(1, parts), jbbox


# --------------------------------------------------------------------------- #
# Windows 系统声音：WASAPI loopback（纯 ctypes 调 COM，无第三方依赖）
# --------------------------------------------------------------------------- #
_HRESULT = ctypes.c_int32
_COINIT_MULTITHREADED = 0x0
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_CLSCTX_ALL = 23
_E_RENDER = 0
_E_CONSOLE = 0
_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_REFERENCE_TIME_PER_MS = 10000
_WIN_AUDIO_BUFFER_MS = 200
_CLSID_MMDEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_IMMDEVICE_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_IAUDIO_CLIENT = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
_IID_IAUDIO_CAPTURE_CLIENT = "{C8ADBD64-E71E-48A0-A4DE-185C395CD317}"
_SUBTYPE_PCM = "{00000001-0000-0010-8000-00AA00389B71}"
_SUBTYPE_IEEE_FLOAT = "{00000003-0000-0010-8000-00AA00389B71}"
_WAVE_FORMAT_PCM = 1
_WAVE_FORMAT_IEEE_FLOAT = 3
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


def make_guid(text: str) -> GUID:
    """把 "{XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX}" 解析成 GUID 结构。"""
    h = text.strip().strip("{}").replace("-", "")
    if len(h) != 32:
        raise ValueError(f"invalid GUID: {text!r}")
    d1 = int(h[0:8], 16)
    d2 = int(h[8:12], 16)
    d3 = int(h[12:16], 16)
    return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:32])))


def guid_tuple(g: GUID) -> tuple:
    return (int(g.Data1), int(g.Data2), int(g.Data3), bytes(bytearray(g.Data4)))


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1   # WASAPI 格式结构是紧凑排列（18 字节），不能按 4 字节对齐
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1   # 18 + 2 + 4 + 16 = 40 字节
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", ctypes.c_uint16),
        ("dwChannelMask", ctypes.c_uint32),
        ("SubFormat", GUID),
    ]


def parse_wave_format(buf: bytes) -> Tuple[int, int, str]:
    """解析 WAVEFORMATEX(EXTENSIBLE) 原始字节 → (采样率, 声道数, 样本格式 f32/s16/s32)。"""
    base = WAVEFORMATEX.from_buffer_copy(buf[:ctypes.sizeof(WAVEFORMATEX)])
    rate, ch = int(base.nSamplesPerSec), int(base.nChannels)
    tag, bits = int(base.wFormatTag), int(base.wBitsPerSample)
    is_float = tag == _WAVE_FORMAT_IEEE_FLOAT
    is_pcm = tag == _WAVE_FORMAT_PCM
    if tag == _WAVE_FORMAT_EXTENSIBLE and len(buf) >= ctypes.sizeof(WAVEFORMATEXTENSIBLE):
        ext = WAVEFORMATEXTENSIBLE.from_buffer_copy(buf[:ctypes.sizeof(WAVEFORMATEXTENSIBLE)])
        sub = guid_tuple(ext.SubFormat)
        is_float = sub == guid_tuple(make_guid(_SUBTYPE_IEEE_FLOAT))
        is_pcm = sub == guid_tuple(make_guid(_SUBTYPE_PCM))
    if rate <= 0 or ch <= 0:
        raise RuntimeError(f"无效的音频格式：rate={rate} ch={ch}")
    if is_float and bits == 32:
        sample = "f32"
    elif is_pcm and bits == 16:
        sample = "s16"
    elif is_pcm and bits == 32:
        sample = "s32"
    else:
        raise RuntimeError(f"不支持的音频格式：tag={tag} bits={bits}")
    return rate, ch, sample


class LinearResampler:
    """流式线性插值重采样，输入/输出都是 (n, ch) float32。"""

    def __init__(self, in_rate: int, out_rate: int, channels: int):
        if in_rate <= 0 or out_rate <= 0 or channels <= 0:
            raise ValueError("invalid resampler parameters")
        self.passthrough = in_rate == out_rate
        self.step = float(in_rate) / float(out_rate)
        self.ch = int(channels)
        self.pos = 0.0
        self.prev = None

    def process(self, x):
        if len(x) == 0:
            return x
        if self.passthrough:
            return x
        if self.prev is None:
            self.prev = x[0].copy()
        buf = np.empty((len(x) + 2, self.ch), dtype=np.float32)
        buf[0] = self.prev
        buf[1:-1] = x
        buf[-1] = x[-1]
        n = len(x)
        remaining = n - self.pos
        if remaining <= 0:
            self.pos -= n
            self.prev = x[-1].copy()
            return np.empty((0, self.ch), dtype=np.float32)
        count = int(remaining / self.step) + 1
        positions = self.pos + np.arange(count, dtype=np.float64) * self.step
        positions = positions[positions < n]
        if len(positions) == 0:
            out = np.empty((0, self.ch), dtype=np.float32)
        else:
            # buf 索引 = 输入时间 + 1（buf[0] 是上一包最后一个样本）
            idx = positions + 1.0
            i = np.floor(idx).astype(np.int64)
            frac = (idx - i).astype(np.float32).reshape(-1, 1)
            out = buf[i] * (1.0 - frac) + buf[i + 1] * frac
        self.pos = max(0.0, self.pos + len(positions) * self.step - n)
        self.prev = x[-1].copy()
        return out


class WinAudioConverter:
    """WASAPI mix 格式 PCM → 协议 s16le PCM（AUDIO_RATE / AUDIO_CHANNELS）。"""

    def __init__(self, in_rate: int, in_channels: int, sample_fmt: str,
                 out_rate: Optional[int] = None, out_channels: Optional[int] = None):
        if np is None:
            raise RuntimeError("音频转换需要 numpy")
        self.in_rate = int(in_rate)
        self.in_ch = int(in_channels)
        self.fmt = sample_fmt
        self.out_rate = int(AUDIO_RATE if out_rate is None else out_rate)
        self.out_ch = int(AUDIO_CHANNELS if out_channels is None else out_channels)
        if sample_fmt not in ("f32", "s16", "s32"):
            raise RuntimeError(f"不支持的音频样本格式：{sample_fmt}")
        self.resampler = LinearResampler(self.in_rate, self.out_rate, self.out_ch)
        self.frame_bytes = {"f32": 4, "s16": 2, "s32": 4}[sample_fmt] * self.in_ch

    def _decode(self, raw: bytes):
        raw = raw[:len(raw) - (len(raw) % self.frame_bytes)]   # 裁掉不完整帧
        if not raw:
            return np.empty((0, self.in_ch), dtype=np.float32)
        if self.fmt == "f32":
            x = np.frombuffer(raw, dtype="<f4").astype(np.float32)
        elif self.fmt == "s16":
            x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        else:
            x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        n = len(x) - (len(x) % self.in_ch)
        if n <= 0:
            return np.empty((0, self.in_ch), dtype=np.float32)
        return x[:n].reshape(-1, self.in_ch)

    def feed(self, raw: bytes) -> bytes:
        x = self._decode(raw)
        if len(x) == 0:
            return b""
        if self.out_ch == 1:
            y = x if self.in_ch == 1 else x.mean(axis=1, keepdims=True)
        elif self.in_ch == 1:
            y = np.repeat(x, self.out_ch, axis=1)
        elif self.in_ch == 2:
            y = x
        else:
            y = x[:, :self.out_ch]
        y = self.resampler.process(y)
        if len(y) == 0:
            return b""
        pcm = np.clip(y * 32767.0, -32768.0, 32767.0).astype("<i2")
        return pcm.tobytes()


def _win_audio_err(e: Exception) -> str:
    s = str(e) or repr(e)
    if "0x80070490" in s:
        return "找不到可用的音频输出设备（WASAPI loopback）"
    if "0x80070005" in s:
        return "无权限访问音频输出设备（WASAPI loopback）"
    if "0x88890004" in s:
        return "音频输出设备已切换或失效"
    if "0x88890008" in s or "0x88890003" in s:
        return "音频输出设备不支持共享模式回环采集"
    return f"Windows 音频初始化失败：{s}"


class WinLoopbackCapture:
    """WASAPI loopback：采集默认输出设备（系统正在播放的声音）的原始 PCM 帧。

    用法：open() → 循环 read() → close()。read() 返回 None（暂无数据）、
    b""（静音包，跳过）或原始 mix 格式 PCM 字节；设备失效时抛 RuntimeError。
    """

    def __init__(self):
        if not IS_WIN:
            raise RuntimeError("仅 Windows 支持 WASAPI loopback")
        self.ole32 = ctypes.WinDLL("ole32")
        self.ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self.ole32.CoInitializeEx.restype = _HRESULT
        self.ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self.ole32.CoCreateInstance.restype = _HRESULT
        self.ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self.ole32.CoTaskMemFree.restype = None
        self.ole32.CoUninitialize.argtypes = []
        self.ole32.CoUninitialize.restype = None
        self._com_inited = False
        self.enum = 0
        self.device = 0
        self.client = 0
        self.capture = 0
        self.mix_ptr = 0
        self.device_id = ""
        self.mix_rate = 0
        self.mix_channels = 0
        self.mix_format = ""
        self.block_align = 0

    # --- COM 虚表调用 ---
    def _call(self, ptr, index, restype, argtypes, *args):
        vt = ctypes.cast(ctypes.c_void_p(ptr),
                         ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(vt[index])(ctypes.c_void_p(ptr), *args)

    def _ok(self, hr: int, what: str) -> int:
        if hr < 0:
            raise RuntimeError(f"{what} 失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
        return hr

    def open(self, start: bool = True):
        hr = self.ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
        if hr < 0 and hr != _RPC_E_CHANGED_MODE:
            self._ok(hr, "CoInitializeEx")
        self._com_inited = hr >= 0
        try:
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eConsole)
            enum_p = ctypes.c_void_p()
            clsid = make_guid(_CLSID_MMDEVICE_ENUMERATOR)
            iid = make_guid(_IID_IMMDEVICE_ENUMERATOR)
            self._ok(self.ole32.CoCreateInstance(ctypes.byref(clsid), None, _CLSCTX_ALL,
                                                 ctypes.byref(iid), ctypes.byref(enum_p)),
                     "CoCreateInstance(MMDeviceEnumerator)")
            self.enum = enum_p.value or 0
            dev_p = ctypes.c_void_p()
            self._ok(self._call(self.enum, 4, _HRESULT,
                                [ctypes.c_int, ctypes.c_int,
                                 ctypes.POINTER(ctypes.c_void_p)],
                                _E_RENDER, _E_CONSOLE, ctypes.byref(dev_p)),
                     "GetDefaultAudioEndpoint")
            self.device = dev_p.value or 0
            try:
                id_p = ctypes.c_void_p()
                if self._call(self.device, 5, _HRESULT,
                              [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(id_p)) >= 0 \
                        and id_p.value:
                    self.device_id = ctypes.wstring_at(id_p.value)
                    self.ole32.CoTaskMemFree(ctypes.c_void_p(id_p.value))
            except Exception:
                pass
            # IMMDevice::Activate(IAudioClient)
            client_p = ctypes.c_void_p()
            iid_client = make_guid(_IID_IAUDIO_CLIENT)
            self._ok(self._call(self.device, 3, _HRESULT,
                                [ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_void_p)],
                                ctypes.byref(iid_client), _CLSCTX_ALL, None,
                                ctypes.byref(client_p)),
                     "IMMDevice.Activate(IAudioClient)")
            self.client = client_p.value or 0
            # IAudioClient::GetMixFormat
            mix_pp = ctypes.POINTER(WAVEFORMATEX)()
            self._ok(self._call(self.client, 8, _HRESULT,
                                [ctypes.POINTER(ctypes.POINTER(WAVEFORMATEX))],
                                ctypes.byref(mix_pp)),
                     "IAudioClient.GetMixFormat")
            self.mix_ptr = ctypes.cast(mix_pp, ctypes.c_void_p).value
            base = WAVEFORMATEX.from_address(self.mix_ptr)
            raw = ctypes.string_at(self.mix_ptr, ctypes.sizeof(WAVEFORMATEX))
            if int(base.wFormatTag) == _WAVE_FORMAT_EXTENSIBLE:
                raw = ctypes.string_at(self.mix_ptr, ctypes.sizeof(WAVEFORMATEXTENSIBLE))
            self.mix_rate, self.mix_channels, self.mix_format = parse_wave_format(raw)
            self.block_align = int(base.nBlockAlign) or (
                max(1, self.mix_channels * int(base.wBitsPerSample) // 8))
            # IAudioClient::Initialize(SHARED, LOOPBACK, 200ms, 0, mix_format, NULL)
            hns = _WIN_AUDIO_BUFFER_MS * _REFERENCE_TIME_PER_MS
            self._ok(self._call(self.client, 3, _HRESULT,
                                [ctypes.c_int, ctypes.c_uint32, ctypes.c_int64,
                                 ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p],
                                _AUDCLNT_SHAREMODE_SHARED, _AUDCLNT_STREAMFLAGS_LOOPBACK,
                                hns, 0, self.mix_ptr, None),
                     "IAudioClient.Initialize(loopback)")
            # IAudioClient::GetService(IAudioCaptureClient)
            cap_p = ctypes.c_void_p()
            iid_cap = make_guid(_IID_IAUDIO_CAPTURE_CLIENT)
            self._ok(self._call(self.client, 14, _HRESULT,
                                [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                                ctypes.byref(iid_cap), ctypes.byref(cap_p)),
                     "IAudioClient.GetService(IAudioCaptureClient)")
            self.capture = cap_p.value or 0
            if start:
                self._ok(self._call(self.client, 10, _HRESULT, []), "IAudioClient.Start")
        except Exception:
            self.close()
            raise

    def read(self) -> Optional[bytes]:
        """读一个包：None=暂无数据；b''=静音包；其它=原始 mix 格式 PCM 字节。"""
        if not self.capture:
            raise RuntimeError("音频流未打开")
        pending = ctypes.c_uint32(0)
        self._ok(self._call(self.capture, 5, _HRESULT,
                            [ctypes.POINTER(ctypes.c_uint32)], ctypes.byref(pending)),
                 "IAudioCaptureClient.GetNextPacketSize")
        if pending.value == 0:
            time.sleep(0.004)
            return None
        data_p = ctypes.c_void_p()
        num = ctypes.c_uint32(0)
        flags = ctypes.c_uint32(0)
        hr = self._call(self.capture, 3, _HRESULT,
                        [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                         ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint64),
                         ctypes.POINTER(ctypes.c_uint64)],
                        ctypes.byref(data_p), ctypes.byref(num), ctypes.byref(flags),
                        None, None)
        if hr < 0:
            raise RuntimeError(
                f"IAudioCaptureClient.GetBuffer 失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
        try:
            nbytes = int(num.value) * int(self.block_align)
            if nbytes <= 0:
                return None
            if (int(flags.value) & _AUDCLNT_BUFFERFLAGS_SILENT) or not data_p.value:
                return b""
            return ctypes.string_at(data_p.value, nbytes)
        finally:
            self._call(self.capture, 4, _HRESULT, [ctypes.c_uint32], int(num.value))

    def close(self):
        if self.client:
            try:
                self._call(self.client, 11, _HRESULT, [])  # Stop
            except Exception:
                pass
        for attr in ("capture", "client", "device", "enum"):
            ptr = getattr(self, attr, 0)
            if ptr:
                try:
                    self._call(ptr, 2, ctypes.c_uint32, [])  # Release
                except Exception:
                    pass
                setattr(self, attr, 0)
        if self.mix_ptr:
            try:
                self.ole32.CoTaskMemFree(ctypes.c_void_p(self.mix_ptr))
            except Exception:
                pass
            self.mix_ptr = 0
        if self._com_inited:
            try:
                self.ole32.CoUninitialize()
            except Exception:
                pass
            self._com_inited = False


def win_audio_probe() -> Tuple[bool, str]:
    """探测 Windows 默认输出设备能否用 WASAPI loopback 采集，返回 (ok, err)。"""
    if not IS_WIN:
        return False, "仅 Windows 支持 WASAPI loopback"
    if np is None:
        return False, "缺少 numpy"
    cap = None
    try:
        cap = WinLoopbackCapture()
        cap.open(start=False)
        if cap.mix_rate <= 0 or cap.mix_channels <= 0:
            return False, "未获取到音频输出设备"
        return True, ""
    except Exception as e:
        return False, _win_audio_err(e)
    finally:
        if cap is not None:
            try:
                cap.close()
            except Exception:
                pass


def audio_supported() -> bool:
    """被控端是否具备声音采集能力（Windows: WASAPI loopback；Linux: parec）。"""
    if IS_WIN:
        return True
    return bool(shutil.which("parec"))


# --------------------------------------------------------------------------- #
# 声音采集线程：Linux parec 抓 monitor / Windows WASAPI loopback → 20ms PCM 包 → 事件循环广播
# --------------------------------------------------------------------------- #
class AudioWorker(threading.Thread):
    def __init__(self, agent):
        super().__init__(daemon=True, name="rd-audio")
        self.a = agent
        self.stop_ev = threading.Event()
        self.wake = threading.Event()
        self.sent = 0

    def has_sub(self) -> bool:
        try:
            return any(c.audio and not c.closed for c in list(self.a.clients.values()))
        except Exception:
            return False

    def notify(self):
        self.wake.set()

    def run(self):
        if IS_WIN:
            self._run_windows()
            return
        parec = shutil.which("parec")
        chunk = max(320, AUDIO_RATE * AUDIO_CHANNELS * 2 * AUDIO_CHUNK_MS // 1000)
        last_err = 0.0
        while not self.stop_ev.is_set():
            if not self.has_sub() or not parec:
                self.wake.wait(0.25)
                self.wake.clear()
                continue
            src = pulse_monitor_source()
            if not src:
                now = time.time()
                if now - last_err > 10:
                    log("音频：找不到 PulseAudio/PipeWire monitor 源")
                    last_err = now
                self.wake.wait(1.2)
                self.wake.clear()
                continue
            cmd = [parec, f"--device={src}", "--raw", "--format=s16le",
                   f"--rate={AUDIO_RATE}", f"--channels={AUDIO_CHANNELS}",
                   "--latency-msec=30", "--client-name=rd-agent", "--stream-name=rd-audio"]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0)
            except Exception as e:
                now = time.time()
                if now - last_err > 10:
                    log("音频：启动 parec 失败：", repr(e))
                    last_err = now
                self.wake.wait(1.2)
                self.wake.clear()
                continue
            log(f"音频采集开始：{src} · {AUDIO_RATE}Hz {AUDIO_CHANNELS}ch")
            fd = proc.stdout.fileno()
            buf = bytearray()
            try:
                while not self.stop_ev.is_set() and self.has_sub():
                    try:
                        r, _, _ = select.select([fd], [], [], 0.25)
                    except Exception:
                        break
                    if not r:
                        continue
                    try:
                        data = os.read(fd, chunk - len(buf))
                    except OSError:
                        break
                    if not data:
                        break
                    buf += data
                    while len(buf) >= chunk:
                        pcm = bytes(buf[:chunk])
                        del buf[:chunk]
                        self.a.call_soon(self.a.deliver_audio, pcm)
                        self.sent += chunk
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                log("音频采集停止")
            if self.has_sub() and not self.stop_ev.is_set():
                self.wake.wait(1.5)
                self.wake.clear()

    def _run_windows(self):
        """Windows：WASAPI loopback 采集默认输出设备（系统声音）→ 重采样 → PCM 包。"""
        chunk = max(320, AUDIO_RATE * AUDIO_CHANNELS * 2 * AUDIO_CHUNK_MS // 1000)
        last_err = 0.0
        while not self.stop_ev.is_set():
            if not self.has_sub():
                self.wake.wait(0.25)
                self.wake.clear()
                continue
            cap = None
            try:
                cap = WinLoopbackCapture()
                cap.open()
                log(f"音频采集开始（WASAPI loopback）：{cap.device_id or '默认输出设备'} · "
                    f"{cap.mix_rate}Hz {cap.mix_channels}ch {cap.mix_format} → "
                    f"{AUDIO_RATE}Hz {AUDIO_CHANNELS}ch")
                conv = WinAudioConverter(cap.mix_rate, cap.mix_channels, cap.mix_format)
                buf = bytearray()
                while not self.stop_ev.is_set() and self.has_sub():
                    raw = cap.read()
                    if not raw:
                        continue   # None=暂无数据；b""=静音包
                    pcm = conv.feed(raw)
                    if not pcm:
                        continue
                    buf += pcm
                    while len(buf) >= chunk:
                        out = bytes(buf[:chunk])
                        del buf[:chunk]
                        self.a.call_soon(self.a.deliver_audio, out)
                        self.sent += chunk
            except Exception as e:
                now = time.time()
                if now - last_err > 10:
                    log("音频（Windows WASAPI loopback）失败：", repr(e))
                    last_err = now
                try:
                    self.a.call_soon(self.a.fail_audio, _win_audio_err(e))
                except Exception:
                    pass
            finally:
                if cap is not None:
                    try:
                        cap.close()
                    except Exception:
                        pass
                    log("音频采集停止")
            if self.has_sub() and not self.stop_ev.is_set():
                self.wake.wait(1.5)
                self.wake.clear()


# --------------------------------------------------------------------------- #
# 主服务
# --------------------------------------------------------------------------- #
class Agent:
    def __init__(self, args):
        self.args = args
        self.name = args.name or socket.gethostname()
        self.port = args.port
        self.bind = args.bind
        if args.lan and args.bind == "127.0.0.1":
            self.bind = "0.0.0.0"
        if getattr(args, "ipv6", False) and self.bind in ("127.0.0.1", "0.0.0.0"):
            self.bind = "::"
        self.display = args.display or os.environ.get("DISPLAY") or ":0"
        if not IS_WIN:
            os.environ["DISPLAY"] = self.display
        self.confirm = args.confirm
        self.token = self._load_token()
        # Cookie 不存原始 token：用进程级随机密钥派生，重启后旧 cookie 失效需重新输入 token
        self.session_secret = secrets.token_urlsafe(32)
        self.cookie_value = self._derive_cookie(self.token)
        self.device_tokens = self._load_device_tokens()
        self.tokens_by_value: Dict[str, str] = {self.token: "master"}
        for label, tok in self.device_tokens.items():
            if tok and tok not in self.tokens_by_value:
                self.tokens_by_value[tok] = label
        self.cookie_by_value: Dict[str, str] = {
            self._derive_cookie(t): label for t, label in self.tokens_by_value.items()
        }
        self.tls_enabled = False
        # 审计日志（本地 JSONL，默认关闭）
        self.audit_enabled = bool(getattr(args, "audit", False))
        self.audit_path = Path(getattr(args, "audit_log", None) or
                               (Path.home() / ".cache" / "rd-agent" / "audit.log")).expanduser()
        try:
            self.audit_max_bytes = max(0, int(float(getattr(args, "audit_max_mb", 10) or 0) * 1024 * 1024)) \
                if getattr(args, "audit_max_mb", None) is not None else 10 * 1024 * 1024
        except Exception:
            self.audit_max_bytes = 10 * 1024 * 1024
        try:
            self.audit_keep = max(0, int(getattr(args, "audit_keep", 5))) \
                if getattr(args, "audit_keep", None) is not None else 5
        except Exception:
            self.audit_keep = 5
        self.audit_lock = threading.Lock()
        self.allowed_origins = {
            o.strip().rstrip("/") for o in os.environ.get("RD_ALLOWED_ORIGINS", "").split(",")
            if o.strip()
        }
        self.devices_file = Path(args.devices).expanduser()
        # 文件传输：默认关闭，--files 显式开启；仅限白名单目录（realpath 校验，防符号链接逃逸）
        max_mb = getattr(args, "files_max_mb", None)
        if max_mb:
            self.files_max_bytes = max(1, int(float(max_mb) * 1024 * 1024))
        else:
            self.files_max_bytes = FILES_MAX_BYTES_DEFAULT
        self.files_dirs: List[Path] = []
        if bool(getattr(args, "files", False)):
            self.files_dirs = self._init_files_dirs()
        self.files_enabled: bool = bool(self.files_dirs)
        # 剪贴板隐私开关：clipboard 为总开关；read=被控机→控制端，write=控制端→被控机
        self.clipboard = bool(getattr(args, "clipboard", True))
        self.clipboard_read = self.clipboard and bool(getattr(args, "clipboard_read", True))
        self.clipboard_write = self.clipboard and bool(getattr(args, "clipboard_write", True))
        self.clients: Dict[int, Client] = {}
        self.next_cid = 1
        self.w = self.h = 0
        if IS_WIN:
            self.w, self.h = 1920, 1080
        else:
            try:
                self.w, self.h = x11_geometry(self.display)
            except Exception:
                self.w, self.h = 1920, 1080
        self.backend = "win" if IS_WIN else detect_backend(getattr(args, "backend", "") or "")
        if self.backend == "wayland":
            self.inp = WaylandInput(self.display)
        else:
            self.inp = WinInput() if IS_WIN else X11Input(self.display)
        self.monitors = self._load_monitors()
        # 默认选主屏（Windows 无 primary 标记时选第 0 块）
        self.monitor_i = 0
        for m in self.monitors:
            if m.get("primary"):
                self.monitor_i = int(m["i"])
                break
        self.w, self.h = self.monitors[self.monitor_i]["w"], self.monitors[self.monitor_i]["h"]
        self.last_clip = ""
        self.clip_from_client = None
        self.fail_log: Dict[str, Tuple[int, float]] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.stream = StreamWorker(self)
        self.audio_worker = AudioWorker(self)
        self._audio_src_ok = None
        self.resync_ids: set = set()
        self.resync_lock = threading.Lock()
        self.backlog = 0          # 待发送/未写完字节数（net_monitor 更新，worker 读）
        self.bps_env = BPS_ENV
        self.last_serial = None
        self.last_cur_kind = "default"
        self.last_cur_msg = None
        self.last_cur_pos = None

    # ---- 审计日志 ----
    def audit(self, event: str, **fields):
        if not self.audit_enabled:
            return
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event}
        rec.update(fields)
        try:
            line = json.dumps(rec, ensure_ascii=False) + "\n"
        except Exception:
            return
        try:
            with self.audit_lock:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_audit_if_needed(len(line.encode("utf-8")))
                new = not self.audit_path.exists()
                with open(self.audit_path, "a", encoding="utf-8") as f:
                    f.write(line)
                if new:
                    try:
                        os.chmod(self.audit_path, 0o600)
                    except Exception:
                        pass
        except Exception:
            pass

    def _rotate_audit_if_needed(self, add_bytes: int):
        """审计日志超限时轮转：audit.log → .1 → .2 ...，最多保留 audit_keep 份。"""
        max_b = int(getattr(self, "audit_max_bytes", 0) or 0)
        if max_b <= 0:
            return
        try:
            cur = self.audit_path.stat().st_size if self.audit_path.exists() else 0
        except Exception:
            cur = 0
        if cur <= 0 or cur + add_bytes <= max_b:
            return
        keep = max(0, int(getattr(self, "audit_keep", 5) or 0))
        if keep <= 0:
            try:
                self.audit_path.unlink(missing_ok=True)
            except Exception:
                pass
            return
        for i in range(keep - 1, 0, -1):
            src = self.audit_path.with_name(self.audit_path.name + f".{i}")
            dst = self.audit_path.with_name(self.audit_path.name + f".{i + 1}")
            if src.exists():
                try:
                    os.replace(src, dst)
                except Exception:
                    pass
        try:
            os.replace(self.audit_path, self.audit_path.with_name(self.audit_path.name + ".1"))
        except Exception:
            pass

    # ---- token ----
    def _derive_cookie(self, tok: str) -> str:
        return hashlib.sha256((tok + "\0" + self.session_secret).encode()).hexdigest()

    def _load_device_tokens(self) -> Dict[str, str]:
        """解析每设备独立 token：dict 或 ["label=token", ...] 或 [{name, token}]。"""
        raw = getattr(self.args, "device_tokens", None)
        if not raw:
            raw = os.environ.get("RD_DEVICE_TOKENS", "").strip() or None
        return _parse_tokens(raw)

    def match_token(self, tok: str) -> Optional[str]:
        if not tok:
            return None
        for value, label in self.tokens_by_value.items():
            try:
                if secrets.compare_digest(tok, value):
                    return label
            except Exception:
                continue
        return None

    def _load_token(self) -> str:
        t = os.environ.get("RD_TOKEN") or getattr(self.args, "token", None)
        if t:
            return t.strip()
        p = Path(getattr(self.args, "token_file", None) or DEFAULT_TOKEN_FILE).expanduser()
        try:
            if p.exists():
                s = p.read_text(encoding="utf-8").strip()
                if s:
                    return s
            p.parent.mkdir(parents=True, exist_ok=True)
            s = secrets.token_urlsafe(24)
            p.write_text(s + "\n", encoding="utf-8")
            os.chmod(p, 0o600)
            log(f"已生成 token：{p}")
            return s
        except Exception as e:
            log("读 token 失败，使用临时 token：", e)
            return secrets.token_urlsafe(24)

    # ---- 显示器 ----
    def _load_monitors(self) -> List[dict]:
        if getattr(self, "backend", "") == "wayland":
            w, h = wayland_screen_size()
            return [{"i": 0, "name": "wayland", "x": 0, "y": 0,
                     "w": int(w), "h": int(h), "primary": True}]
        try:
            mons = enumerate_monitors(self.display)
        except Exception as e:
            log("枚举显示器失败，回退单屏：", repr(e))
            mons = []
        if not mons:
            w, h = (1920, 1080) if IS_WIN else x11_geometry(self.display)
            mons = [{"i": 0, "name": "screen", "x": 0, "y": 0,
                     "w": int(w), "h": int(h), "primary": True}]
        return mons

    def enumerate_monitors_now(self) -> Optional[List[dict]]:
        """枚举当前显示器（阻塞，可在工作线程调用）；Wayland 无 wlr-randr 时返回 None。"""
        backend = getattr(self, "backend", "") or ""
        if backend == "wayland":
            wh = wayland_screen_size_opt()
            if not wh:
                return None
            return [{"i": 0, "name": "wayland", "x": 0, "y": 0,
                     "w": int(wh[0]), "h": int(wh[1]), "primary": True}]
        try:
            mons = enumerate_monitors(self.display)
        except Exception:
            return None
        if not mons:
            return None
        return [dict(m) for m in mons]

    def refresh_monitors(self, new: Optional[List[dict]] = None) -> bool:
        """显示器布局/分辨率变化时刷新状态：更新 monitors/monitor_i/w/h，广播 screen 并整屏重传。

        可在工作线程调用；广播/重传标记交事件循环（无事件循环时直接同步执行）。
        """
        if new is None:
            new = self.enumerate_monitors_now()
        if not new:
            return False
        new = [dict(m) for m in new]
        if new == self.monitors:
            return False
        cur_name = self.cur_monitor().get("name")
        idx = None
        for m in new:
            if m.get("name") == cur_name:
                idx = int(m["i"])
                break
        if idx is None:
            # 原显示器消失：优先主屏，否则保持原索引（越界回退 0）
            idx = next((int(m["i"]) for m in new if m.get("primary")), None)
            if idx is None:
                idx = self.monitor_i if self.monitor_i < len(new) else 0
        idx = max(0, min(int(idx), len(new) - 1))
        old_w, old_h = self.w, self.h
        self.monitors = new
        self.monitor_i = idx
        m = self.monitors[idx]
        self.w, self.h = int(m["w"]), int(m["h"])
        log(f"显示器/分辨率变化：{len(new)} 块，当前 #{idx} {m.get('name', '')} "
            f"{m['w']}x{m['h']} @{m['x']},{m['y']}（原 {old_w}x{old_h}）")
        if self.loop is not None:
            self.call_soon(self._announce_screen)
        else:
            self._announce_screen()
        return True

    def cur_monitor(self) -> dict:
        try:
            return self.monitors[self.monitor_i]
        except Exception:
            return self.monitors[0]

    def screen_to_global(self, x: int, y: int) -> Tuple[int, int]:
        """客户端显示器坐标 → 虚拟桌面坐标（用于输入注入）。"""
        m = self.cur_monitor()
        return int(x) + int(m["x"]), int(y) + int(m["y"])

    def global_to_screen(self, x: int, y: int) -> Tuple[int, int]:
        """虚拟桌面坐标 → 客户端显示器坐标（用于光标位置同步）。"""
        m = self.cur_monitor()
        return int(x) - int(m["x"]), int(y) - int(m["y"])

    def set_monitor(self, i) -> bool:
        """切换当前显示器：更新尺寸/输入映射并广播 screen 消息（所有控制器同步）。"""
        try:
            i = int(i)
        except Exception:
            return False
        if i < 0 or i >= len(self.monitors):
            return False
        m = self.monitors[i]
        if i == self.monitor_i:
            # 仍回发一次当前状态，便于客户端同步
            self.broadcast_json({"t": "screen", "w": self.w, "h": self.h,
                                 "i": self.monitor_i, "monitors": self.monitors})
            return True
        self.monitor_i = i
        self.set_screen(int(m["w"]), int(m["h"]))
        log(f"切换显示器 #{i} {m.get('name', '')} {m['w']}x{m['h']} @{m['x']},{m['y']}")
        return True

    # ---- 文件传输 ----
    def _init_files_dirs(self) -> List[Path]:
        raw: List[str] = []
        fa = getattr(self.args, "files_dir", None)
        if isinstance(fa, str):
            raw.extend([fa] if fa.strip() else [])
        elif isinstance(fa, (list, tuple)):
            raw.extend([str(x) for x in fa if str(x).strip()])
        if not raw:
            env = os.environ.get("RD_FILES_DIRS", "")
            raw.extend([p for p in env.split(os.pathsep) if p.strip()])
        if not raw:
            raw = [str(Path.home() / "rd-files")]
        out: List[Path] = []
        for r in raw:
            try:
                p = Path(r).expanduser()
                p.mkdir(parents=True, exist_ok=True)
                rp = Path(os.path.realpath(p))
                if rp.is_dir() and rp not in out:
                    out.append(rp)
            except Exception as e:
                log("文件目录不可用：", r, repr(e))
        if out:
            log("文件传输已开启，允许目录：" + ", ".join(str(d) for d in out))
        return out

    def resolve_file_path(self, root_i: int, rel: str) -> Optional[Path]:
        """把 (root 索引, 相对路径) 解析成白名单目录内的真实路径；越界/非法返回 None。"""
        if not self.files_enabled or root_i < 0 or root_i >= len(self.files_dirs):
            return None
        root = self.files_dirs[root_i]
        rel = (rel or "").strip()
        if "\x00" in rel:
            return None
        rel = rel.replace("\\", "/")
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
            return None
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            return None
        cand = root.joinpath(*parts)
        try:
            real = Path(os.path.realpath(cand))
            real.relative_to(root)
        except Exception:
            return None
        return real

    @staticmethod
    def sanitize_filename(name: str) -> str:
        """上传文件名清洗：去目录、控制字符、首尾点/空格，长度受限。"""
        n = (name or "").replace("\\", "/").split("/")[-1]
        n = re.sub(r"[\x00-\x1f\x7f]", "", n).strip()
        n = n.lstrip(".").strip()
        if not n:
            return ""
        if len(n) > 200:
            stem, ext = os.path.splitext(n)
            ext = ext[:32]
            n = stem[: 200 - len(ext)] + ext
        return n

    def files_rel(self, root_i: int, target: Path) -> str:
        try:
            rel = target.relative_to(self.files_dirs[root_i]).as_posix()
            return "" if rel == "." else rel
        except Exception:
            return ""

    async def send_json_status(self, writer, code: int, reason: str, obj: dict,
                               cookie: str = ""):
        body = json.dumps(obj, ensure_ascii=False).encode()
        await self.send_http(writer, code, reason, body, ctype="application/json",
                             cookie=cookie)

    async def api_files_list(self, writer, qs, cookie: str):
        if not self.files_enabled:
            await self.send_json_status(writer, 403, "Forbidden",
                                        {"ok": False, "err": "files disabled"}, cookie)
            return
        try:
            root_i = int((qs.get("root") or ["0"])[0])
        except Exception:
            root_i = 0
        if root_i < 0 or root_i >= len(self.files_dirs):
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "bad root"}, cookie)
            return
        rel = (qs.get("path") or [""])[0]
        target = self.resolve_file_path(root_i, rel)
        if target is None:
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "bad path"}, cookie)
            return
        if not target.exists() or not target.is_dir():
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "not found"}, cookie)
            return
        entries = []
        try:
            for p in target.iterdir():
                try:
                    if p.name.startswith(FILES_UPLOAD_PREFIX):
                        continue
                    real = Path(os.path.realpath(p))
                    real.relative_to(self.files_dirs[root_i])
                    st = p.stat()
                    is_dir = p.is_dir()
                    entries.append({
                        "name": p.name, "dir": is_dir,
                        "size": 0 if is_dir else int(st.st_size),
                        "mtime": int(st.st_mtime),
                    })
                except Exception:
                    continue
        except Exception as e:
            await self.send_json_status(writer, 500, "Internal Server Error",
                                        {"ok": False, "err": str(e)}, cookie)
            return
        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        roots = [{"i": i, "name": d.name or str(d), "path": str(d)}
                 for i, d in enumerate(self.files_dirs)]
        await self.send_json_status(writer, 200, "OK", {
            "ok": True, "enabled": True, "max_bytes": self.files_max_bytes,
            "roots": roots, "root": root_i, "path": self.files_rel(root_i, target),
            "entries": entries,
        }, cookie)

    async def api_files_download(self, writer, headers, qs, cookie: str, actor: str = ""):
        if not self.files_enabled:
            await self.send_json_status(writer, 403, "Forbidden",
                                        {"ok": False, "err": "files disabled"}, cookie)
            return
        try:
            root_i = int((qs.get("root") or ["0"])[0])
        except Exception:
            root_i = 0
        rel = (qs.get("path") or [""])[0]
        p = self.resolve_file_path(root_i, rel)
        if p is None:
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "bad path"}, cookie)
            return
        if not p.exists() or not p.is_file():
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "not found"}, cookie)
            return
        try:
            size = p.stat().st_size
        except OSError:
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "not found"}, cookie)
            return
        start, end, status, reason = 0, size - 1, 200, "OK"
        rng = (headers.get("range") or "").strip()
        if rng.lower().startswith("bytes=") and "," not in rng and size > 0:
            a, _, b = rng[6:].partition("-")
            try:
                if a == "":
                    n = int(b)
                    start = max(0, size - n)
                else:
                    start = int(a)
                    if b:
                        end = min(size - 1, int(b))
                if start > end or start >= size:
                    await self.send_http(writer, 416, "Range Not Satisfiable", b"",
                                         cookie=cookie)
                    return
                status, reason = 206, "Partial Content"
            except Exception:
                start, end, status, reason = 0, size - 1, 200, "OK"
        length = max(0, end - start + 1)
        ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", p.name) or "download"
        hdr = [f"HTTP/1.1 {status} {reason}",
               "Content-Type: application/octet-stream",
               f"Content-Length: {length}",
               f"Content-Disposition: attachment; filename=\"{ascii_name}\"; "
               f"filename*=UTF-8''{quote(p.name, safe='')}",
               "Accept-Ranges: bytes",
               "Connection: close", "Cache-Control: no-store",
               "X-Content-Type-Options: nosniff"]
        if status == 206:
            hdr.append(f"Content-Range: bytes {start}-{end}/{size}")
        if cookie:
            hdr.append(f"Set-Cookie: {cookie}")
        writer.write(("\r\n".join(hdr) + "\r\n\r\n").encode())
        self.audit("file_download", actor=actor, root=root_i,
                   path=self.files_rel(root_i, p), size=length)
        try:
            with p.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(FILES_CHUNK, remaining))
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
                    remaining -= len(chunk)
        except Exception:
            pass

    async def api_files_upload(self, reader, writer, headers, qs, cookie: str,
                               actor: str = ""):
        if not self.files_enabled:
            await self.send_json_status(writer, 403, "Forbidden",
                                        {"ok": False, "err": "files disabled"}, cookie)
            return
        origin = headers.get("origin")
        if origin and not self.origin_allowed(origin, headers):
            await self.send_json_status(writer, 403, "Forbidden",
                                        {"ok": False, "err": "forbidden origin"}, cookie)
            return
        try:
            root_i = int((qs.get("root") or ["0"])[0])
        except Exception:
            root_i = 0
        if root_i < 0 or root_i >= len(self.files_dirs):
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "bad root"}, cookie)
            return
        dir_rel = (qs.get("dir") or [""])[0]
        d = self.resolve_file_path(root_i, dir_rel)
        if d is None:
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "bad dir"}, cookie)
            return
        if not d.exists() or not d.is_dir():
            await self.send_json_status(writer, 404, "Not Found",
                                        {"ok": False, "err": "dir not found"}, cookie)
            return
        name = self.sanitize_filename((qs.get("name") or [""])[0])
        if not name:
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "bad filename"}, cookie)
            return
        target = self.resolve_file_path(root_i, (self.files_rel(root_i, d) + "/" + name).lstrip("/"))
        if target is None or target.parent != d:
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "bad filename"}, cookie)
            return
        overwrite = (qs.get("overwrite") or [""])[0] in ("1", "true", "yes")
        if target.exists() and not overwrite:
            await self.send_json_status(writer, 409, "Conflict",
                                        {"ok": False, "err": "exists"}, cookie)
            return
        if target.exists() and target.is_dir():
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": "is a directory"}, cookie)
            return
        try:
            length = int(headers.get("content-length", ""))
        except Exception:
            await self.send_json_status(writer, 411, "Length Required",
                                        {"ok": False, "err": "content-length required"}, cookie)
            return
        if length < 0 or length > self.files_max_bytes:
            await self.send_json_status(writer, 413, "Payload Too Large",
                                        {"ok": False, "err": "too large",
                                         "max_bytes": self.files_max_bytes}, cookie)
            return
        tmp = d / f"{FILES_UPLOAD_PREFIX}{secrets.token_hex(8)}"
        got = 0
        try:
            with tmp.open("wb") as f:
                while got < length:
                    chunk = await reader.read(min(FILES_CHUNK, length - got))
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
            if got != length:
                raise IOError("incomplete body")
            os.replace(tmp, target)
            try:
                os.chmod(target, 0o644)
            except Exception:
                pass
        except Exception as e:
            try:
                tmp.unlink()
            except Exception:
                pass
            await self.send_json_status(writer, 400, "Bad Request",
                                        {"ok": False, "err": str(e)}, cookie)
            return
        try:
            self.log_upload(target, got)
        except Exception:
            pass
        self.audit("file_upload", actor=actor, root=root_i,
                   path=self.files_rel(root_i, target), size=got)
        await self.send_json_status(writer, 200, "OK", {
            "ok": True, "name": target.name, "size": got,
            "path": self.files_rel(root_i, target),
        }, cookie)

    def log_upload(self, target: Path, size: int):
        # 注意：只记录目录与大小，不记录文件内容/URL token
        parent = target.parent
        log(f"文件上传完成：{parent.name}/{target.name} ({size} bytes)")

    # ---- 地址 ----
    def lan_ips(self) -> List[str]:
        ips: List[str] = []
        if IS_WIN:
            return ips
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
                                 text=True, timeout=3).stdout
            for line in out.splitlines():
                m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", line)
                if not m:
                    continue
                ip = m.group(1)
                if ip.startswith("127.") or ip.startswith("169.254."):
                    continue
                iface = line.split()[1]
                if iface.startswith(("docker", "veth", "br-", "zt", "tailscale")):
                    continue
                if ip.startswith(("100.", "10.147.")):
                    continue
                ips.append(ip)
        except Exception:
            pass
        return ips

    def lan_ipv6(self) -> List[str]:
        ips: List[str] = []
        if IS_WIN:
            return ips
        try:
            out = subprocess.run(["ip", "-6", "-o", "addr", "show", "scope", "global"],
                                 capture_output=True, text=True, timeout=3).stdout or ""
            for line in out.splitlines():
                m = re.search(r"inet6 ([0-9a-fA-F:]+)/", line)
                if not m:
                    continue
                ip = m.group(1)
                if ip.startswith(("fe80", "::1")):
                    continue
                iface = line.split()[1]
                if iface.startswith(("docker", "veth", "br-", "zt", "tailscale")):
                    continue
                ips.append(ip)
        except Exception:
            pass
        return ips

    # ---- HTTP 解析 ----
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        peer_ip = peer[0] if peer else "?"
        try:
            sock = writer.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
            except Exception:
                writer.close()
                return
            if len(head) > 65536:
                writer.close()
                return
            text = head.decode("latin-1")
            lines = text.split("\r\n")
            try:
                method, target, _ = lines[0].split(" ", 2)
            except Exception:
                writer.close()
                return
            headers = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            u = urlsplit(target)
            path = u.path
            qs = parse_qs(u.query)
            is_ws = headers.get("upgrade", "").lower() == "websocket"

            if path == "/api/ping":
                # 匿名探活：只暴露最小信息；设备名/IP 等走需要 token 的 /api/info、/api/devices
                await self.send_json(writer, {"ok": True, "ver": VERSION})
                return

            if path == "/ws" and is_ws:
                if not self.origin_allowed(headers.get("origin", ""), headers):
                    self.note_auth_fail(peer_ip)
                    self.audit("auth_fail", ip=peer_ip, path=path, reason="origin")
                    await self.send_http(writer, 403, "Forbidden", b"forbidden origin")
                    return
                # WS 只接受 cookie 或 Authorization Bearer；?token= 仅用于首次打开页面
                label = self.match_auth(qs, headers, allow_query=False)
                if not label:
                    self.note_auth_fail(peer_ip)
                    self.audit("auth_fail", ip=peer_ip, path=path)
                    if self.too_many_fails(peer_ip):
                        await self.send_http(writer, 429, "Too Many Requests", b"too many attempts")
                        return
                    await self.send_http(writer, 401, "Unauthorized", b"unauthorized")
                    return
                await self.handle_ws(reader, writer, headers, qs, peer_ip)
                return

            label = self.match_auth(qs, headers)
            if not label:
                self.note_auth_fail(peer_ip)
                self.audit("auth_fail", ip=peer_ip, path=path)
                if self.too_many_fails(peer_ip):
                    await self.send_http(writer, 429, "Too Many Requests", b"too many attempts")
                    return
                page = (STATIC / "login.html").read_text(encoding="utf-8") if (STATIC / "login.html").exists() else LOGIN_FALLBACK
                body = page.replace("{{ERR}}", "输入令牌后继续" if "token" not in qs else "令牌不正确").encode("utf-8")
                await self.send_http(writer, 401, "Unauthorized", body, ctype="text/html; charset=utf-8")
                return

            cookie = self.make_cookie(qs, headers)

            if path in ("/", "/index.html"):
                body = (STATIC / "index.html").read_bytes()
                await self.send_http(writer, 200, "OK", body,
                                     ctype="text/html; charset=utf-8", cookie=cookie)
            elif path in ("/devices", "/devices.html"):
                body = (STATIC / "devices.html").read_bytes()
                await self.send_http(writer, 200, "OK", body,
                                     ctype="text/html; charset=utf-8", cookie=cookie)
            elif path == "/api/devices":
                data = await self.api_devices()
                body = json.dumps(data, ensure_ascii=False).encode()
                await self.send_http(writer, 200, "OK", body, ctype="application/json",
                                     cookie=cookie)
            elif path == "/api/info":
                body = json.dumps(self.self_info(qs, headers), ensure_ascii=False).encode()
                await self.send_http(writer, 200, "OK", body, ctype="application/json",
                                     cookie=cookie)
            elif path == "/api/files":
                await self.api_files_list(writer, qs, cookie)
            elif path == "/api/files/download":
                await self.api_files_download(writer, headers, qs, cookie, actor=label)
            elif path == "/api/files/upload":
                if method != "POST":
                    await self.send_json_status(writer, 405, "Method Not Allowed",
                                                {"ok": False, "err": "use POST"}, cookie)
                else:
                    await self.api_files_upload(reader, writer, headers, qs, cookie, actor=label)
            else:
                # static 白名单（拒绝 .. / 反斜杠 / 编码绕过）
                if ".." in path or "\\" in path or "%" in path:
                    await self.send_http(writer, 404, "Not Found", b"not found")
                    return
                fn = path.lstrip("/")
                if "/" not in fn and fn.endswith((".js", ".css", ".png", ".svg", ".ico")):
                    fp = STATIC / fn
                    if fp.exists():
                        await self.send_http(writer, 200, "OK", fp.read_bytes(),
                                             ctype=self.guess_mime(fn), cookie=cookie)
                        return
                await self.send_http(writer, 404, "Not Found", b"not found")
        except Exception as e:
            log("handle error:", repr(e))
        finally:
            try:
                if not writer.is_closing():
                    writer.close()
            except Exception:
                pass

    @staticmethod
    def guess_mime(fn: str) -> str:
        return {".js": "application/javascript", ".css": "text/css", ".png": "image/png",
                ".svg": "image/svg+xml", ".ico": "image/x-icon"}.get(
            os.path.splitext(fn)[1], "application/octet-stream")

    async def send_http(self, writer, code: int, reason: str, body: bytes,
                        ctype="text/plain; charset=utf-8", cookie: str = ""):
        hdr = [f"HTTP/1.1 {code} {reason}", f"Content-Type: {ctype}",
               f"Content-Length: {len(body)}", "Connection: close",
               "Cache-Control: no-store", "X-Content-Type-Options: nosniff"]
        if cookie:
            hdr.append(f"Set-Cookie: {cookie}")
        writer.write(("\r\n".join(hdr) + "\r\n\r\n").encode() + body)
        try:
            await writer.drain()
        except Exception:
            pass

    async def send_json(self, writer, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode()
        await self.send_http(writer, 200, "OK", body, ctype="application/json")

    def origin_allowed(self, origin: str, headers: dict) -> bool:
        """校验 WebSocket Origin：必须同源（与 Host 一致）或命中 RD_ALLOWED_ORIGINS，防 CSWSH。"""
        o = (origin or "").strip().rstrip("/")
        if not o:
            return False
        if o in self.allowed_origins:
            return True
        try:
            p = urlsplit(o)
            if p.scheme not in ("http", "https") or not p.netloc:
                return False
            host = (headers.get("host") or "").strip().lower()
            if not host:
                return False
            return p.netloc.lower() == host
        except Exception:
            return False

    def match_auth(self, qs, headers, allow_query: bool = True) -> Optional[str]:
        """校验凭据并返回身份标签（"master" 或设备标签）；失败返回 None。"""
        if allow_query:
            q = qs.get("token")
            if q and q[0]:
                label = self.match_token(q[0])
                if label:
                    return label
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            label = self.match_token(auth[7:].strip())
            if label:
                return label
        for part in headers.get("cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == "rd_token" and v:
                    for cv, label in self.cookie_by_value.items():
                        try:
                            if secrets.compare_digest(v, cv):
                                return label
                        except Exception:
                            continue
        return None

    def check_auth(self, qs, headers, allow_query: bool = True) -> bool:
        return self.match_auth(qs, headers, allow_query) is not None

    def make_cookie(self, qs, headers) -> str:
        q = qs.get("token")
        if not q:
            return ""
        label = self.match_token(q[0])
        if not label:
            return ""
        val = self._derive_cookie(q[0])
        secure = "; Secure" if (getattr(self, "tls_enabled", False) or
                               headers.get("x-forwarded-proto", "").lower() == "https") else ""
        return (f"rd_token={val}; Path=/; Max-Age=31536000; "
                f"HttpOnly; SameSite=Lax{secure}")

    def note_auth_fail(self, ip: str):
        n, t = self.fail_log.get(ip, (0, time.time()))
        if time.time() - t > 600:
            n, t = 0, time.time()
        self.fail_log[ip] = (n + 1, t)

    def too_many_fails(self, ip: str) -> bool:
        n, t = self.fail_log.get(ip, (0, 0))
        return n > 30 and time.time() - t < 600

    def self_info(self, qs, headers) -> dict:
        return {
            "name": self.name, "id": self.args.id or self.name, "w": self.w, "h": self.h,
            "lan": self.lan_ips(), "port": self.port, "token": self.token,
            "confirm": self.confirm, "ver": VERSION,
            "clipboard": self.clipboard, "clip_read": self.clipboard_read,
            "clip_write": self.clipboard_write, "backend": self.backend,
            "lan6": self.lan_ipv6(),
        }

    # ---- 设备列表 ----
    async def api_devices(self) -> dict:
        devices = []
        try:
            if self.devices_file.exists():
                cfg = json.loads(self.devices_file.read_text(encoding="utf-8"))
                devices = cfg.get("devices", [])
        except Exception as e:
            log("读 devices.json 失败：", e)
        port = self.port
        # 补上本机（若配置里没有）
        ids = {d.get("id") for d in devices}
        myid = self.args.id or self.name
        if myid not in ids and not any(
                (d.get("lan") or "") in self.lan_ips() for d in devices):
            devices.append({
                "id": myid, "name": self.name,
                "lan": (self.lan_ips() or [""])[0], "tailscale": "", "public": "",
                "note": f"本机 · {platform.system()}",
            })
        sem = asyncio.Semaphore(12)

        async def probe(url: str, insecure: bool = False) -> bool:
            async with sem:
                try:
                    import urllib.request

                    def run():
                        kw = {}
                        if insecure and url.startswith("https://"):
                            import ssl
                            kw["context"] = ssl._create_unverified_context()
                        with urllib.request.urlopen(url + "/api/ping", timeout=3.0, **kw) as r:
                            return json.loads(r.read().decode())
                    await asyncio.to_thread(run)
                    return True
                except Exception:
                    return False

        async def enrich(d: dict) -> dict:
            out = dict(d)
            keys = ("lan", "tailscale", "ip", "public")
            eps = {}
            for key in keys:
                raw = (d.get(key) or "").strip()
                if not raw:
                    eps[key] = None
                    continue
                if raw.startswith("http://") or raw.startswith("https://"):
                    base = raw.rstrip("/")
                else:
                    base = f"http://{raw}:{port}"
                eps[key] = base
            res = await asyncio.gather(*[probe(eps[k], insecure=(k == "ip")) if eps[k]
                                         else asyncio.sleep(0, False) for k in keys])
            out["endpoints"] = {k: {"url": eps[k], "online": bool(ok)}
                                for k, ok in zip(keys, res)}
            return out

        enriched = await asyncio.gather(*[enrich(d) for d in devices])
        return {"ok": True, "self": self.args.id or self.name,
                "name": self.name, "token": self.token, "devices": enriched}

    # ---- WebSocket ----
    async def handle_ws(self, reader, writer, headers, qs, peer_ip: str):
        key = headers.get("sec-websocket-key")
        if not key:
            await self.send_http(writer, 400, "Bad Request", b"no key")
            return
        extra = ""
        cookie = self.make_cookie(qs, headers)
        if cookie:
            extra = f"Set-Cookie: {cookie}\r\n"
        writer.write((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {ws_accept(key)}\r\n{extra}\r\n"
        ).encode())
        await writer.drain()

        cid = self.next_cid
        self.next_cid += 1
        cl = Client(cid, writer, peer_ip)
        cl.token_label = self.match_auth(qs, headers, allow_query=False) or "master"
        sender_task = asyncio.create_task(cl.sender())
        log(f"WS connect #{cid} from {peer_ip}")
        self.audit("ws_connect", cid=cid, actor=cl.token_label, ip=peer_ip)
        try:
            # 一次性确认码
            if self.confirm:
                code = f"{secrets.randbelow(1000000):06d}"
                await self.show_confirm_code(code, peer_ip)
                cl.offer_text({"t": "need_confirm"})
                ok = False
                deadline = time.time() + 90
                tries = 0
                while time.time() < deadline:
                    try:
                        op, payload = await asyncio.wait_for(ws_read(reader), timeout=95)
                    except Exception:
                        return
                    if op != 0x1:
                        continue
                    try:
                        msg = json.loads(payload.decode("utf-8", "ignore"))
                    except Exception:
                        continue
                    if msg.get("t") == "confirm":
                        if str(msg.get("code", "")).strip() == code:
                            ok = True
                            break
                        tries += 1
                        cl.offer_text({"t": "confirm_fail", "tries": tries})
                        if tries >= 3:
                            break
                if not ok:
                    self.audit("confirm_denied", cid=cid, actor=cl.token_label, ip=peer_ip)
                    cl.offer_text({"t": "confirm_denied"})
                    await asyncio.sleep(0.2)
                    return
                self.audit("confirm_ok", cid=cid, actor=cl.token_label, ip=peer_ip)
                self.clear_confirm_code()

            cl.authed = True
            cl.agent = self
            self.clients[cid] = cl
            cl.offer_text({
                "t": "hello", "name": self.name, "w": self.w, "h": self.h,
                "fps": ACTIVE_FPS, "ver": VERSION,
                "input": self.backend,
                "client": cl.token_label,
                "confirm": self.confirm,
                "cursor": "arrow",
                "audio": audio_supported(),
                "files": self.files_enabled,
                "clipboard": self.clipboard,
                "clip_read": self.clipboard_read,
                "clip_write": self.clipboard_write,
                "disp": self.monitor_i,
                "monitors": self.monitors,
            })
            if self.last_cur_msg is not None:
                cl.offer_text(self.last_cur_msg)
            if self.last_cur_pos is not None:
                cl.offer_text(self.last_cur_pos)
            self.request_resync(cid)
            await self.client_loop(reader, cl)
        except EOFError:
            pass
        except Exception as e:
            log(f"WS #{cid} error:", repr(e))
        finally:
            cl.closed = True
            cl.audio = False
            self.clients.pop(cid, None)
            try:
                self.audio_worker.notify()
            except Exception:
                pass
            if not IS_WIN:
                try:
                    self.inp.release_all()
                except Exception:
                    pass
            try:
                cl.queue.put_nowait(None)
            except Exception:
                pass
            sender_task.cancel()
            self.audit("ws_close", cid=cid, actor=cl.token_label, ip=peer_ip)
            log(f"WS close #{cid} from {peer_ip}")

    async def client_loop(self, reader, cl: Client):
        while True:
            op, payload = await ws_read(reader)
            if op == 0x9:  # ping
                cl.offer(ws_frame(0xA, payload))
                continue
            if op == 0xA:
                continue
            if op != 0x1:
                continue
            try:
                msg = json.loads(payload.decode("utf-8", "ignore"))
            except Exception:
                continue
            try:
                self.handle_msg(cl, msg)
            except Exception as e:
                log("msg error:", msg.get("t"), repr(e))

    def handle_msg(self, cl: Client, msg: dict):
        t = msg.get("t")
        if t in ("m", "mm", "b", "c", "s", "kdown", "kup", "key", "text"):
            try:
                self.stream.boost()
            except Exception:
                pass
        inp = self.inp
        if t == "m":
            gx, gy = self.screen_to_global(int(msg["x"]), int(msg["y"]))
            inp.move_to(gx, gy)
        elif t == "mm":
            inp.move_rel(int(msg["dx"]), int(msg["dy"]))
        elif t == "b":
            if "x" in msg and "y" in msg:
                gx, gy = self.screen_to_global(int(msg["x"]), int(msg["y"]))
                inp.move_to(gx, gy)
            inp.button(int(msg.get("btn", 1)), bool(msg.get("down")))
        elif t == "c":
            if "x" in msg and "y" in msg:
                gx, gy = self.screen_to_global(int(msg["x"]), int(msg["y"]))
                inp.move_to(gx, gy)
            b = int(msg.get("btn", 1))
            inp.button(b, True)
            inp.button(b, False)
        elif t == "s":
            if "x" in msg and "y" in msg:
                gx, gy = self.screen_to_global(int(msg["x"]), int(msg["y"]))
                inp.move_to(gx, gy)
            inp.scroll(int(msg.get("dy", 0)))
        elif t in ("kdown", "kup"):
            code = msg.get("code", "")
            if IS_WIN:
                ks = self._win_keysym(msg)
                if not ks:
                    return
                if code in MOD_CODES:
                    (inp.key_down if t == "kdown" else inp.key_up)(ks)
                elif t == "kdown":
                    inp.tap(ks)
                return
            if code in MOD_CODES:
                ks = CODE_KEYSYM.get(code) or code_to_keysym(code, msg.get("key", ""))
                if not ks:
                    return
                mod = {"ControlLeft": "ctrl", "ControlRight": "ctrl", "ShiftLeft": "shift",
                       "ShiftRight": "shift", "AltLeft": "alt", "AltRight": "alt",
                       "MetaLeft": "meta", "MetaRight": "meta"}[code]
                if t == "kdown":
                    if mod not in inp.mods:
                        inp.mods.add(mod)
                        inp.key_down(ks)
                else:
                    if mod in inp.mods:
                        inp.mods.discard(mod)
                        inp.key_up(ks)
                return
            if t == "kdown":
                ks = code_to_keysym(code, msg.get("key", ""))
                if ks:
                    inp.tap(ks)
        elif t == "key":  # 兼容：单次组合键 {key, mods}
            ks = code_to_keysym(msg.get("code", ""), msg.get("key", "")) or msg.get("key")
            if ks:
                inp.combo(msg.get("mods") or [], ks)
        elif t == "text":
            inp.type_text(str(msg.get("text", "")))
        elif t == "setclip":
            actor = getattr(cl, "token_label", "") or "master"
            if not self.clipboard_write:
                self.audit("clipboard_write_denied", actor=actor, ip=getattr(cl, "peer", ""))
                cl.offer_text({"t": "clip", "text": "", "src": "remote",
                               "err": "被控端已禁用剪贴板" if not self.clipboard else "被控端已禁用剪贴板写入"})
                return
            txt = str(msg.get("text", ""))
            self.clip_from_client = hashlib.sha1(txt.encode()).hexdigest()
            inp.set_clip(txt)
            self.last_clip = txt
            self.audit("clipboard_write", actor=actor, ip=getattr(cl, "peer", ""),
                       chars=len(txt))
            # 同步给其他控制端；不回发给发送者（避免本机剪贴板回环/重复提示）
            self.broadcast_json({"t": "clip", "text": txt, "src": "remote"}, exclude=cl.cid)
        elif t == "getclip":
            if not self.clipboard_read:
                self.audit("clipboard_read_denied", actor=getattr(cl, "token_label", "") or "master",
                           ip=getattr(cl, "peer", ""))
                cl.offer_text({"t": "clip", "text": "", "src": "remote",
                               "err": "被控端已禁用剪贴板" if not self.clipboard else "被控端已禁用剪贴板读取"})
                return
            cl.offer_text({"t": "clip", "text": inp.get_clip(), "src": "remote"})
        elif t == "audio":
            on = bool(msg.get("on"))
            ok, err = True, ""
            if on:
                if IS_WIN:
                    ok, err = win_audio_probe()
                    if ok:
                        self._audio_src_ok = "wasapi-loopback"
                elif not shutil.which("parec"):
                    ok, err = False, "被控端缺少 parec（请安装 pulseaudio-utils）"
                else:
                    src = pulse_monitor_source()
                    if not src:
                        ok, err = False, "找不到 PulseAudio/PipeWire 输出监听源"
                    else:
                        self._audio_src_ok = src
            if on and ok:
                cl.audio = True
                cl.offer_text({"t": "audio", "on": 1, "rate": AUDIO_RATE,
                               "ch": AUDIO_CHANNELS})
                self.audio_worker.notify()
                log(f"WS #{cl.cid} 开启声音（{AUDIO_RATE}Hz {AUDIO_CHANNELS}ch）")
            else:
                cl.audio = False
                cl.offer_text({"t": "audio", "on": 0, "err": err})
                self.audio_worker.notify()
        elif t == "resync":
            self.request_resync(cl.cid)
        elif t == "ping":
            cl.offer_text({"t": "pong", "ts": msg.get("ts")})
        elif t == "screen":
            try:
                if self.set_monitor(msg.get("i", 0)):
                    self.audit("screen_select", actor=getattr(cl, "token_label", "") or "master",
                               monitor=self.monitor_i)
            except Exception as e:
                log("screen switch err", e)

    def _win_keysym(self, msg: dict) -> Optional[str]:
        code = msg.get("code", "")
        if code in ("ControlLeft", "ControlRight"):
            return "Control_L"
        if code in ("ShiftLeft", "ShiftRight"):
            return "Shift_L"
        if code in ("AltLeft", "AltRight"):
            return "Alt_L"
        if code in ("MetaLeft", "MetaRight"):
            return "Super_L"
        return code_to_keysym(code, msg.get("key", ""))

    def broadcast_json(self, obj: dict, exclude: Optional[int] = None):
        for cid, c in list(self.clients.items()):
            if exclude is not None and cid == exclude:
                continue
            c.offer_text(obj)

    # ---- 确认码 ----
    async def show_confirm_code(self, code: str, peer_ip: str):
        log(f"连接确认码 {code}（来自 {peer_ip}）")
        if IS_WIN:
            return
        msg = f"连接确认码：{code}（来自 {peer_ip}，90 秒内有效）"
        try:
            subprocess.Popen(
                [shutil.which("notify-send") or "notify-send", "-u", "critical",
                 "-t", "30000", "browser-rd · 连接确认", msg],
                env={**os.environ, "DISPLAY": self.display},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    def clear_confirm_code(self):
        return

    # ---- 推流接口（供 StreamWorker 线程回调；线程安全） ----
    def request_resync(self, cid=None):
        if cid is None:
            with self.resync_lock:
                self.resync_ids |= set(self.clients.keys())
        else:
            with self.resync_lock:
                if cid in self.clients:
                    self.resync_ids.add(cid)
        try:
            self.stream.wake.set()
        except Exception:
            pass

    def mark_all_resync(self):
        with self.resync_lock:
            self.resync_ids |= set(self.clients.keys())

    def pop_resync(self):
        with self.resync_lock:
            if not self.resync_ids:
                return None
            ids = self.resync_ids
            self.resync_ids = set()
            return ids

    def call_soon(self, fn, *args):
        try:
            if self.loop is not None:
                self.loop.call_soon_threadsafe(fn, *args)
        except Exception:
            pass

    def deliver(self, data: bytes, ids=None, reset: bool = False):
        """事件循环线程：把一帧消息发给客户端（ids=None 广播全部）。"""
        if ids is None:
            targets = list(self.clients.values())
        else:
            targets = [self.clients[i] for i in ids if i in self.clients]
        frame = ws_frame(0x2, data)
        for c in targets:
            c.offer(frame)

    def deliver_audio(self, pcm: bytes):
        """事件循环线程：把音频 PCM 包发给已开启声音的客户端（二进制 type=3 + ch/rate + s16le）。"""
        targets = [c for c in list(self.clients.values()) if c.audio and not c.closed]
        if not targets:
            return
        payload = bytes([AUDIO_WS_TYPE]) + struct.pack(">BH", AUDIO_CHANNELS, AUDIO_RATE) + pcm
        frame = ws_frame(0x2, payload)
        for c in targets:
            c.offer_audio(frame)

    def fail_audio(self, err: str):
        """事件循环线程：音频采集失败时通知已订阅客户端并退订。"""
        for c in list(self.clients.values()):
            if c.audio and not c.closed:
                c.audio = False
                c.offer_text({"t": "audio", "on": 0, "err": err})

    def budget_start(self):
        """按客户端来路给初始带宽预算：127.0.0.1（经 frpc 的公网）保守，直连给大预算。"""
        if self.bps_env:
            return float(self.bps_env)
        loop = False
        direct = False
        for c in self.clients.values():
            ip = c.peer or ""
            if ip in ("127.0.0.1", "::1", "localhost"):
                loop = True
            else:
                direct = True
        if direct:
            return float(BPS_DIRECT_START)
        if loop:
            return float(BPS_LOOPBACK_START)
        return float(BPS_LOOPBACK_START)

    def bps_cap(self):
        if self.bps_env:
            return float(max(BPS_MIN, min(BPS_MAX_WAN * 4, self.bps_env)))
        for c in self.clients.values():
            if (c.peer or "") not in ("127.0.0.1", "::1", "localhost"):
                return float(BPS_MAX_LOCAL)
        return float(BPS_MAX_WAN)

    async def net_monitor(self):
        """200ms 采样各客户端积压（发送队列 + 内核写缓冲），供 worker 做拥塞控制。"""
        while True:
            try:
                await asyncio.sleep(0.2)
                if not self.clients:
                    self.backlog = 0
                    continue
                mx = 0
                for c in list(self.clients.values()):
                    try:
                        wb = c.writer.transport.get_write_buffer_size()
                    except Exception:
                        wb = 0
                    v = c.queued_bytes + wb
                    if v > mx:
                        mx = v
                self.backlog = mx
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.2)

    def _announce_screen(self):
        """广播当前屏幕尺寸/显示器列表、标记整屏重传并唤醒抓屏线程。"""
        self.broadcast_json({"t": "screen", "w": self.w, "h": self.h,
                             "i": self.monitor_i, "monitors": self.monitors})
        self.mark_all_resync()
        try:
            self.stream.wake.set()
        except Exception:
            pass

    def set_screen(self, w: int, h: int):
        self.w, self.h = w, h
        self._announce_screen()
        log(f"屏幕 {w}x{h}")

    async def cursor_loop(self):
        """光标位置/形状：独立于抓屏帧率，静止桌面也能实时看到鼠标移动；形状变化（箭头/手型/文本等）同步给客户端。"""
        last = None
        while True:
            try:
                if not self.clients:
                    last = None
                    self.last_serial = None
                    self.last_cur_kind = "default"
                    await asyncio.sleep(0.12)
                    continue
                pc = self.inp.poll_cursor()
                if pc is None:
                    await asyncio.sleep(0.1)
                    continue
                x, y, cur = pc
                x, y = self.global_to_screen(x, y)
                shape_changed = False
                if cur is not None:
                    serial, kind, _name = cur
                    if serial != self.last_serial or kind != self.last_cur_kind:
                        self.last_serial = serial
                        self.last_cur_kind = kind
                        shape_changed = True
                moved = (x, y) != last
                if moved or shape_changed:
                    if moved:
                        last = (x, y)
                    self.last_cur_pos = {"t": "cur", "x": x, "y": y, "vis": 1,
                                         "cs": self.last_cur_kind}
                    self.broadcast_json(self.last_cur_pos)
                await asyncio.sleep(0.03 if (moved or shape_changed) else 0.08)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log("cursor_loop err:", repr(e))
                await asyncio.sleep(0.2)

    # ---- 剪贴板轮询（被控机 ↔ 控制端双向联动，像 NoMachine） ----
    async def clip_loop(self):
        while True:
            try:
                await asyncio.sleep(0.6)
                if not self.clients or not self.clipboard_read:
                    continue
                txt = await asyncio.to_thread(self.inp.get_clip)
                if txt and txt != self.last_clip:
                    self.last_clip = txt
                    self.broadcast_json({"t": "clip", "text": txt, "src": "remote"})
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    # ---- 启动 ----
    async def run(self):
        self.loop = asyncio.get_running_loop()
        ssl_ctx = None
        cert = str(getattr(self.args, "tls_cert", "") or "").strip()
        key = str(getattr(self.args, "tls_key", "") or "").strip()
        if not cert and not key and bool(getattr(self.args, "tls_selfsigned", False)):
            cert, key = ensure_selfsigned_cert(
                Path.home() / ".config" / "rd-agent" / "tls",
                socket.gethostname(),
                self.lan_ips() + self.lan_ipv6(),
            )
            log("已生成/复用自签 TLS 证书：", cert)
        if cert or key:
            if not (cert and key):
                raise RuntimeError("--tls-cert 与 --tls-key 需同时指定")
            ssl_ctx = make_ssl_context(cert, key)
            self.tls_enabled = True
            log("已启用原生 TLS：", cert)
        server = await asyncio.start_server(self.handle, self.bind, self.port,
                                            limit=131072, ssl=ssl_ctx)
        self.stream.start()
        self.audio_worker.start()
        self._tasks = [asyncio.create_task(self.cursor_loop()),
                       asyncio.create_task(self.clip_loop()),
                       asyncio.create_task(self.net_monitor())]
        log(f"rd-agent {VERSION} 监听 {self.bind}:{self.port} · 屏幕 {self.w}x{self.h} · 设备 {self.name} · 后端 {self.backend}")
        self.audit("start", name=self.name, backend=self.backend, bind=self.bind,
                   port=self.port, tls=self.tls_enabled)
        scheme = "https" if self.tls_enabled else "http"
        token_file = Path(getattr(self.args, "token_file", DEFAULT_TOKEN_FILE)).expanduser()
        print(f"本机入口： {scheme}://127.0.0.1:{self.port}/  （首次打开需输入令牌文件 {token_file} 中的 token）", flush=True)
        if self.bind in ("0.0.0.0", "::"):
            for ip in self.lan_ips():
                print(f"局域网：   {scheme}://{ip}:{self.port}/", flush=True)
            for ip in self.lan_ipv6():
                print(f"IPv6：     {scheme}://[{ip}]:{self.port}/", flush=True)
            try:
                ts = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True,
                                    timeout=3).stdout.strip().splitlines()
                for ip in ts:
                    print(f"Tailscale：{scheme}://{ip.strip()}:{self.port}/", flush=True)
            except Exception:
                pass
        print(f"设备列表： {scheme}://127.0.0.1:{self.port}/devices  （含 token 链接：agent.py --print-url）", flush=True)
        async with server:
            await server.serve_forever()


LOGIN_FALLBACK = """<!doctype html><meta charset="utf-8"><title>browser-rd · 鉴权</title>
<style>body{background:#10131a;color:#e6e6e6;font-family:system-ui;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
form{background:#1a1f2b;padding:28px 32px;border-radius:12px;min-width:300px}input{width:100%;padding:10px;border-radius:8px;border:1px solid #333;background:#0f1218;color:#fff;font-size:16px;box-sizing:border-box}
button{margin-top:12px;width:100%;padding:10px;border:0;border-radius:8px;background:#3b82f6;color:#fff;font-size:16px}
.e{color:#f87171;font-size:13px;margin-bottom:10px}</style>
<form method="get" action="/"><div class="e">{{ERR}}</div>
<input type="text" name="token" placeholder="访问令牌" autofocus autocomplete="off">
<button type="submit">进入</button></form>"""


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="browser-rd · 被控端 agent")
    p.add_argument("--version", action="version", version=f"browser-rd agent {VERSION}")
    p.add_argument("--config", default=None,
                   help="配置文件路径（默认 ~/.config/rd-agent/config.json；优先级 CLI > 环境变量 > config.json）")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--bind", default=None,
                   help="监听地址，默认 127.0.0.1（只经 Tailscale/frp）；0.0.0.0 或 --lan 开放局域网")
    p.add_argument("--lan", action=argparse.BooleanOptionalAction, default=None,
                   help="局域网选项：监听 0.0.0.0，同网段设备可直接访问 http://<局域网IP>:8797（--no-lan 关闭）")
    p.add_argument("--display", default=None)
    p.add_argument("--token", default="")
    p.add_argument("--token-file", default=None)
    p.add_argument("--name", default=None)
    p.add_argument("--id", default=None)
    p.add_argument("--devices", default=None)
    p.add_argument("--confirm", action=argparse.BooleanOptionalAction, default=None,
                   help="连接需在屏上显示的一次性 6 位确认码（默认开；--no-confirm 关闭，不推荐）")
    p.add_argument("--files", action=argparse.BooleanOptionalAction, default=None,
                   help="开启文件传输（默认关闭；仅允许 --files-dir 指定的白名单目录；--no-files 关闭）")
    p.add_argument("--files-dir", action="append", default=None, metavar="DIR",
                   help="文件传输允许目录，可重复指定（默认 ~/rd-files；也可用 RD_FILES_DIRS 冒号分隔）")
    p.add_argument("--files-max-mb", type=float, default=None,
                   help="单文件上传大小上限 MB（默认 256；也可用 RD_FILES_MAX_MB）")
    p.add_argument("--clipboard", action=argparse.BooleanOptionalAction, default=None,
                   help="剪贴板联动总开关（默认开；--no-clipboard 完全禁用剪贴板联动）")
    p.add_argument("--clipboard-read", action=argparse.BooleanOptionalAction, default=None,
                   help="是否允许读取被控机剪贴板并同步到控制端（默认开；--no-clipboard-read 禁用）")
    p.add_argument("--clipboard-write", action=argparse.BooleanOptionalAction, default=None,
                   help="是否允许控制端改写被控机剪贴板（默认开；--no-clipboard-write 禁用）")
    p.add_argument("--backend", choices=["auto", "x11", "wayland", "win"], default=None,
                   help="抓屏/输入后端（默认 auto：Wayland 会话自动用 xdg-desktop-portal ScreenCast + PipeWire）")
    p.add_argument("--ipv6", action=argparse.BooleanOptionalAction, default=None,
                   help="监听 IPv6（所有接口 ::），默认关闭；也可用 RD_IPV6=1")
    p.add_argument("--tls-cert", default=None, metavar="CERT",
                   help="原生 TLS 证书文件（PEM，需与 --tls-key 同时指定；也可用 RD_TLS_CERT）")
    p.add_argument("--tls-key", default=None, metavar="KEY",
                   help="原生 TLS 私钥文件（PEM；也可用 RD_TLS_KEY）")
    p.add_argument("--tls-selfsigned", action=argparse.BooleanOptionalAction, default=None,
                   help="自动生成/复用自签 TLS 证书（~/.config/rd-agent/tls/，需 openssl；未显式指定 --tls-cert/--tls-key 时生效）")
    p.add_argument("--device-token", action="append", dest="device_tokens", default=None, metavar="LABEL=TOKEN",
                   help="每设备独立 token（可重复；也可用 RD_DEVICE_TOKENS=label=tok,label2=tok2 或 config.json device_tokens）")
    p.add_argument("--audit", action=argparse.BooleanOptionalAction, default=None,
                   help="开启本地 JSONL 审计日志（默认关闭；也可用 RD_AUDIT=1）")
    p.add_argument("--audit-log", default=None, metavar="PATH",
                   help="审计日志路径（默认 ~/.cache/rd-agent/audit.log；也可用 RD_AUDIT_LOG）")
    p.add_argument("--audit-max-mb", type=float, default=None,
                   help="单个审计日志大小上限 MB，超过后轮转（默认 10；0 关闭轮转；也可用 RD_AUDIT_MAX_MB）")
    p.add_argument("--audit-keep", type=int, default=None,
                   help="审计日志轮转保留份数（默认 5；也可用 RD_AUDIT_KEEP）")
    p.add_argument("--print-url", action="store_true",
                   help="只打印含 token 的访问链接并退出（不写日志/journal）")
    return p.parse_args(argv)


def _parse_bool(v) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
    return None


def default_config_path() -> Path:
    return Path(os.environ.get("RD_CONFIG") or
                (Path.home() / ".config" / "rd-agent" / "config.json")).expanduser()


def _load_config_file(path: Path) -> dict:
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        log("config.json 顶层必须是 JSON 对象，已忽略：", path)
    except Exception as e:
        log("读 config.json 失败，已忽略：", path, repr(e))
    return {}


def _parse_tokens(raw) -> Dict[str, str]:
    """解析每设备 token：dict / "label=tok,label2=tok2" / ["label=tok"] / [{name, token}]。"""
    out: Dict[str, str] = {}
    if not raw:
        return out
    if isinstance(raw, dict):
        for k, v in raw.items():
            label, tok = str(k).strip(), str(v or "").strip()
            if label and tok:
                out[label] = tok
        return out
    if isinstance(raw, str):
        items = [p for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return out
    for item in items:
        if isinstance(item, dict):
            label = str(item.get("name") or item.get("label") or "").strip()
            tok = str(item.get("token") or "").strip()
            if label and tok:
                out[label] = tok
            continue
        s = str(item).strip()
        if "=" in s:
            label, tok = s.split("=", 1)
            label, tok = label.strip(), tok.strip()
            if label and tok:
                out[label] = tok
    return out


def resolve_config(args) -> argparse.Namespace:
    """合并配置：CLI > 环境变量 > config.json > 内置默认值。"""
    cfg_path = Path(getattr(args, "config", None) or default_config_path()).expanduser()
    cfg = _load_config_file(cfg_path)

    def pick(attr: str, env: Optional[str], key: str, default, kind: str = "str"):
        v = getattr(args, attr, None)
        if v is not None:
            if kind == "tokens":
                return _parse_tokens(v)
            return v
        if env:
            raw = os.environ.get(env)
            if raw is not None:
                if kind == "bool":
                    b = _parse_bool(raw)
                    if b is not None:
                        return b
                elif kind == "int":
                    try:
                        return int(raw)
                    except Exception:
                        pass
                elif kind == "float":
                    try:
                        return float(raw)
                    except Exception:
                        pass
                elif kind == "list":
                    parts = [p for p in raw.split(os.pathsep) if p.strip()]
                    if parts:
                        return parts
                elif kind == "tokens":
                    toks = _parse_tokens(raw)
                    if toks:
                        return toks
                elif raw != "" or kind == "allow_empty":
                    return raw
        if key in cfg and cfg[key] is not None:
            raw = cfg[key]
            if kind == "bool":
                b = _parse_bool(raw)
                if b is not None:
                    return b
            elif kind in ("int", "float"):
                try:
                    return int(raw) if kind == "int" else float(raw)
                except Exception:
                    pass
            elif kind == "list":
                if isinstance(raw, (list, tuple)):
                    items = [str(x) for x in raw if str(x).strip()]
                    if items:
                        return items
                elif isinstance(raw, str):
                    items = [p for p in raw.split(os.pathsep) if p.strip()]
                    if items:
                        return items
            elif kind == "tokens":
                toks = _parse_tokens(raw)
                if toks:
                    return toks
            else:
                return str(raw)
        return default

    args.port = pick("port", "RD_PORT", "port", DEFAULT_PORT, "int")
    args.bind = pick("bind", "RD_BIND", "bind", DEFAULT_BIND_BASE)
    args.lan = pick("lan", "RD_LAN", "lan", False, "bool")
    args.display = pick("display", None, "display", "")
    args.token_file = pick("token_file", "RD_TOKEN_FILE", "token_file",
                           str(DEFAULT_TOKEN_FILE))
    args.name = pick("name", "RD_NAME", "name", None)
    args.id = pick("id", "RD_ID", "id", "")
    args.devices = pick("devices", "RD_DEVICES", "devices", str(DEFAULT_DEVICES_FILE))
    args.confirm = pick("confirm", "RD_CONFIRM", "confirm", True, "bool")
    args.files = pick("files", "RD_FILES", "files", False, "bool")
    args.files_dir = pick("files_dir", "RD_FILES_DIRS", "files_dirs", None, "list")
    args.files_max_mb = pick("files_max_mb", "RD_FILES_MAX_MB", "files_max_mb", None, "float")
    args.clipboard = pick("clipboard", "RD_CLIPBOARD", "clipboard", True, "bool")
    args.clipboard_read = pick("clipboard_read", "RD_CLIPBOARD_READ", "clipboard_read", True, "bool")
    args.clipboard_write = pick("clipboard_write", "RD_CLIPBOARD_WRITE", "clipboard_write", True, "bool")
    args.backend = pick("backend", "RD_BACKEND", "backend", "auto")
    args.ipv6 = pick("ipv6", "RD_IPV6", "ipv6", False, "bool")
    args.tls_cert = pick("tls_cert", "RD_TLS_CERT", "tls_cert", "")
    args.tls_key = pick("tls_key", "RD_TLS_KEY", "tls_key", "")
    args.tls_selfsigned = pick("tls_selfsigned", "RD_TLS_SELF_SIGNED", "tls_selfsigned", False, "bool")
    args.device_tokens = pick("device_tokens", "RD_DEVICE_TOKENS", "device_tokens", {}, "tokens")
    args.audit = pick("audit", "RD_AUDIT", "audit", False, "bool")
    args.audit_log = pick("audit_log", "RD_AUDIT_LOG", "audit_log",
                          str(Path.home() / ".cache" / "rd-agent" / "audit.log"))
    args.audit_max_mb = pick("audit_max_mb", "RD_AUDIT_MAX_MB", "audit_max_mb", 10.0, "float")
    args.audit_keep = pick("audit_keep", "RD_AUDIT_KEEP", "audit_keep", 5, "int")
    args.config = str(cfg_path)
    args._config_loaded = bool(cfg)
    return args


def main():
    args = resolve_config(parse_args())
    if args.print_url:
        tok = os.environ.get("RD_TOKEN") or args.token
        if not tok:
            p = Path(args.token_file).expanduser()
            try:
                tok = p.read_text(encoding="utf-8").strip()
            except Exception:
                tok = ""
        if not tok:
            print("未找到 token：请先启动一次 agent 或用 --token/--token-file 指定", file=sys.stderr)
            raise SystemExit(1)
        uq = quote(tok, safe="")
        scheme = "https" if ((args.tls_cert and args.tls_key) or
                             getattr(args, "tls_selfsigned", False)) else "http"
        print(f"{scheme}://127.0.0.1:{args.port}/?token={uq}")
        print(f"{scheme}://127.0.0.1:{args.port}/devices?token={uq}")
        return
    try:
        import signal

        def _stop(*_):
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except Exception:
        pass
    agent = Agent(args)
    try:
        asyncio.run(agent.run())
    except (KeyboardInterrupt, SystemExit):
        pass


if __name__ == "__main__":
    main()
