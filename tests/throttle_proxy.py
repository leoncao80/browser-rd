#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""测试用：限速反向代理（模拟窄带链路）

    python3 tests/throttle_proxy.py [listen_port=8780] [target_port=8797] [rate_KBps=150]

把服务端 → 客户端的字节流按 rate 令牌桶限速（读得慢→自动对服务端形成 TCP 背压），
客户端 → 服务端不限速。用来验证代理端的拥塞控制/延迟表现。
"""
import asyncio
import sys


async def main():
    lp = int(sys.argv[1]) if len(sys.argv) > 1 else 8780
    tp = int(sys.argv[2]) if len(sys.argv) > 2 else 8797
    rate = float(sys.argv[3]) * 1024 if len(sys.argv) > 3 else 150 * 1024

    async def handle(cr, cw):
        try:
            sr, sw = await asyncio.open_connection("127.0.0.1", tp)
        except Exception:
            cw.close()
            return

        async def up():          # client → server，不限速
            try:
                while True:
                    d = await cr.read(65536)
                    if not d:
                        break
                    sw.write(d)
                    await sw.drain()
            except Exception:
                pass
            finally:
                try:
                    sw.close()
                except Exception:
                    pass

        async def down():        # server → client，令牌桶限速
            tokens = 0.0
            last = asyncio.get_event_loop().time()
            try:
                while True:
                    d = await sr.read(16384)
                    if not d:
                        break
                    while True:
                        now = asyncio.get_event_loop().time()
                        tokens = min(rate * 0.25, tokens + (now - last) * rate)
                        last = now
                        if tokens >= len(d):
                            tokens -= len(d)
                            break
                        await asyncio.sleep(min(0.05, (len(d) - tokens) / rate))
                    cw.write(d)
                    await cw.drain()
            except Exception:
                pass
            finally:
                try:
                    cw.close()
                except Exception:
                    pass

        t1 = asyncio.create_task(up())
        t2 = asyncio.create_task(down())
        await asyncio.wait([t1, t2])

    srv = await asyncio.start_server(handle, "127.0.0.1", lp)
    print(f"限速代理 :{lp} → 127.0.0.1:{tp}，下行 {rate / 1024:.0f} KB/s", flush=True)
    async with srv:
        await srv.serve_forever()


asyncio.run(main())
