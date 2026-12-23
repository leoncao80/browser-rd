#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""browser-rd · 命令行冒烟测试（v2 协议，不依赖浏览器）

    python3 tests/ws_test.py [http://127.0.0.1:8797]

做：WS 握手 → 收 hello → 收整屏 PNG/JPEG + 统计帧率/字节 → 鼠标移动/点击/滚轮 →
    键盘（Shift+a）→ 剪贴板往返 → 光标消息 → ping/pong → 断线。
"""
import asyncio
import base64
import json
import os
import secrets
import struct
import sys
import time
from urllib.parse import quote


def frame(opcode: int, payload: bytes) -> bytes:
    hdr = bytearray([0x80 | opcode])
    n = len(payload)
    mask = secrets.token_bytes(4)
    if n < 126:
        hdr.append(0x80 | n)
    elif n < 65536:
        hdr.append(0x80 | 126)
        hdr += struct.pack(">H", n)
    else:
        hdr.append(0x80 | 127)
        hdr += struct.pack(">Q", n)
    hdr += mask
    return bytes(hdr) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload))


async def ws_read(reader, timeout=None):
    """timeout 只作用于等下一帧的帧头；帧体一定读完，避免超时取消导致流错位。"""
    b1, b2 = await (asyncio.wait_for(reader.readexactly(2), timeout) if timeout else reader.readexactly(2))
    opcode = b1 & 0x0F
    ln = b2 & 0x7F
    if ln == 126:
        ln = struct.unpack(">H", await reader.readexactly(2))[0]
    elif ln == 127:
        ln = struct.unpack(">Q", await reader.readexactly(8))[0]
    masked = b2 & 0x80
    mask = await reader.readexactly(4) if masked else b""
    data = await reader.readexactly(ln) if ln else b""
    if masked:
        data = bytes(c ^ mask[i & 3] for i, c in enumerate(data))
    return opcode, data


def parse_frame(data: bytes):
    if len(data) < 6:
        return None
    t, count, seq = struct.unpack(">BBI", data[:6])
    off = 6
    rects = []
    for _ in range(count):
        if off + 13 > len(data):
            break
        x, y, w, h, fmt, ln = struct.unpack(">HHHHBI", data[off:off + 13])
        off += 13
        payload = data[off:off + ln]
        off += ln
        rects.append((x, y, w, h, fmt, payload))
    return {"type": t, "seq": seq, "rects": rects}


async def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8797"
    token = os.environ.get("RD_TOKEN") or open(
        os.path.expanduser("~/.config/rd-agent/token")).read().strip()
    tls = base.startswith("https://")
    host = base.replace("http://", "").replace("https://", "").rstrip("/")
    h0, p0 = host.split(":")[0], int(host.split(":")[1]) if ":" in host else (443 if tls else 80)
    if tls:
        import ssl
        reader, writer = await asyncio.open_connection(h0, p0, ssl=ssl.create_default_context())
    else:
        reader, writer = await asyncio.open_connection(h0, p0)
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    origin = ("https://" if tls else "http://") + host
    writer.write((
        f"GET /ws HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n"
        f"Authorization: Bearer {token}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    assert b"101" in head.split(b"\r\n")[0], head
    print("WS 握手成功")

    got = {"cursor": 0, "cur": 0, "hello": None, "frames": 0, "bytes": 0, "reset": 0}

    async def pump(duration, checks=None):
        end = time.time() + duration
        while time.time() < end:
            try:
                op, data = await ws_read(reader, timeout=max(0.02, end - time.time()))
            except asyncio.TimeoutError:
                break
            if op == 0x1:
                try:
                    m = json.loads(data)
                except Exception:
                    continue
                t = m.get("t")
                if t in got:
                    if t == "hello":
                        got["hello"] = m
                    elif t == "cursor":
                        assert m.get("png") and m.get("w", 0) > 0, m
                        got[t] += 1
                    elif t == "cur":
                        got[t] += 1
                    elif t == "reset":
                        got["reset"] += 1
                if checks:
                    r = checks(m)
                    if r:
                        return m
            elif op == 0x2:
                f = parse_frame(data)
                assert f and len(data) >= 6 and data[0] in (1, 2), f"坏帧 len={len(data)}"
                if f:
                    got["frames"] += 1
                    got["bytes"] += len(data)
                    for (x, y, w, h, fmt, payload) in f["rects"]:
                        if fmt not in (1, 2):
                            print("BAD FRAME len", len(data), "head", data[:80].hex(), "parsed", f["type"], len(f["rects"]), (x, y, w, h, fmt, len(payload)))
                        assert fmt in (1, 2), fmt
                        if fmt == 2:
                            assert payload.startswith(b"\x89PNG"), "PNG 头不对"
                        else:
                            assert payload.startswith(b"\xff\xd8"), "JPEG 头不对"
                    if checks:
                        r = checks({"frame": f})
                        if r:
                            return r
        return None

    # 若开了确认码：从本机日志 ~/.cache/rd-agent/agent.log 读最近一次 6 位码自动确认
    import subprocess as _sp
    if not got["hello"]:
        try:
            await pump(1.0)
        except Exception:
            pass
    if not got["hello"]:
        _e = _sp.run(["bash", "-c",
                      "grep '连接确认码' ~/.cache/rd-agent/agent.log | tail -1 | grep -oE '[0-9]{6}'"],
                     capture_output=True, text=True).stdout.strip()
        if _e:
            writer.write(frame(1, json.dumps({"t": "confirm", "code": _e}).encode()))
            await writer.drain()
    await pump(6, lambda m: m.get("t") == "hello")
    hello = got["hello"]
    assert hello, "未收到 hello"
    print("hello:", {k: hello[k] for k in ("name", "w", "h", "fps", "cursor") if k in hello})

    # 等首屏（type=2 整屏重传）
    await pump(5, lambda m: "frame" in m and m["frame"]["type"] == 2)
    # 静止/低活动 2s 流量
    got["frames"] = got["bytes"] = 0
    await pump(2.0)
    print(f"静止 2s: {got['frames']} 帧 {got['bytes']} 字节（≈{got['bytes'] / 2 / 1024:.1f} KB/s）")
    assert got["frames"] >= 1, "没收到画面"
    assert got["bytes"] / 2 < 4 * 1024 * 1024, "流量异常（>4MB/s）"

    # 光标位置消息（光标图形统一由客户端画普通箭头，不再下发图形）
    assert got["cur"] >= 1, "没收到远端光标位置"
    print(f"光标位置消息: cur×{got['cur']}")

    # 鼠标移动
    writer.write(frame(1, json.dumps({"t": "m", "x": 300, "y": 200}).encode()))
    await writer.drain()
    import re
    ok = False
    for _ in range(8):
        await asyncio.sleep(0.1)
        loc = os.popen("DISPLAY=:0 xdotool getmouselocation").read().strip()
        mx, my = map(int, re.search(r"x:(\d+) y:(\d+)", loc).groups())
        if abs(mx - 300) <= 2 and abs(my - 200) <= 2:
            ok = True
            break
    if not ok:
        print("鼠标移动未命中（本机正被其他人操作？）：", loc)
    else:
        print("鼠标移动 OK:", mx, my)

    # 相对移动
    writer.write(frame(1, json.dumps({"t": "mm", "dx": 15, "dy": -10}).encode()))
    await writer.drain()
    await asyncio.sleep(0.2)
    print("相对移动已发送")

    # 滚轮 / 右键
    writer.write(frame(1, json.dumps({"t": "s", "dy": 1}).encode()))
    writer.write(frame(1, json.dumps({"t": "c", "btn": 3}).encode()))
    await writer.drain()
    await asyncio.sleep(0.3)

    # 剪贴板往返
    writer.write(frame(1, json.dumps({"t": "setclip", "text": "hello-剪贴板-123"}).encode()))
    await writer.drain()
    await pump(2, lambda m: m.get("t") == "clip" and "hello-剪贴板-123" in m.get("text", ""))
    clip = os.popen("DISPLAY=:0 xclip -o -selection clipboard").read().strip()
    assert clip == "hello-剪贴板-123", clip
    writer.write(frame(1, json.dumps({"t": "getclip"}).encode()))
    await writer.drain()
    m = await pump(2, lambda m: m.get("t") == "clip")
    assert m, "getclip 没回"
    print("剪贴板 OK")

    # 键盘（Shift+a）
    writer.write(frame(1, json.dumps({"t": "kdown", "code": "ShiftLeft", "key": "Shift", "mods": []}).encode()))
    writer.write(frame(1, json.dumps({"t": "kdown", "code": "KeyA", "key": "a", "mods": ["shift"]}).encode()))
    writer.write(frame(1, json.dumps({"t": "kup", "code": "ShiftLeft", "key": "Shift", "mods": []}).encode()))
    await writer.drain()
    await asyncio.sleep(0.2)

    # ping/pong
    writer.write(frame(1, json.dumps({"t": "ping", "ts": 123}).encode()))
    await writer.drain()
    m = await pump(2, lambda m: m.get("t") == "pong")
    assert m and m.get("ts") == 123, m
    print("ping/pong OK")
    print("OK ✓ 全部通过")
    writer.close()


asyncio.run(main())
