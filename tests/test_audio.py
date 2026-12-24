#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""声音回归测试：Windows WASAPI loopback 格式解析/重采样/转换、订阅与失败通知

运行: python3 tests/test_audio.py
不依赖真实声卡 / WASAPI（Windows 采集器用假对象替代）。
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent as agent_mod  # noqa: E402


class DummyInput:
    def __init__(self, display=""):
        self.display = display
        self.mods = set()

    def move_to(self, x, y):
        pass

    def move_rel(self, dx, dy):
        pass

    def button(self, btn, down):
        pass

    def scroll(self, dy):
        pass

    def get_clip(self):
        return ""

    def set_clip(self, text):
        return True

    def poll_cursor(self):
        return None

    def release_all(self):
        pass


class FakeClient:
    def __init__(self, cid=1, audio=False):
        self.cid = cid
        self.audio = audio
        self.closed = False
        self.messages = []

    def offer_text(self, obj):
        self.messages.append(obj)
        return True


class AudioFormatTests(unittest.TestCase):
    def test_make_guid(self):
        g = agent_mod.make_guid("{00000003-0000-0010-8000-00AA00389B71}")
        self.assertEqual(g.Data1, 3)
        self.assertEqual(g.Data2, 0)
        self.assertEqual(g.Data3, 0x0010)
        self.assertEqual(bytes(bytearray(g.Data4)), bytes.fromhex("800000aa00389b71"))
        with self.assertRaises(ValueError):
            agent_mod.make_guid("not-a-guid")

    def test_parse_wave_format_float(self):
        fmt = agent_mod.WAVEFORMATEX(3, 2, 48000, 384000, 8, 32, 0)
        self.assertEqual(agent_mod.parse_wave_format(bytes(fmt)), (48000, 2, "f32"))

    def test_parse_wave_format_pcm16(self):
        fmt = agent_mod.WAVEFORMATEX(1, 1, 44100, 88200, 2, 16, 0)
        self.assertEqual(agent_mod.parse_wave_format(bytes(fmt)), (44100, 1, "s16"))

    def test_parse_wave_format_pcm32(self):
        fmt = agent_mod.WAVEFORMATEX(1, 2, 48000, 384000, 8, 32, 0)
        self.assertEqual(agent_mod.parse_wave_format(bytes(fmt)), (48000, 2, "s32"))

    def test_parse_wave_format_extensible(self):
        ext = agent_mod.WAVEFORMATEXTENSIBLE(
            agent_mod.WAVEFORMATEX(0xFFFE, 2, 48000, 384000, 8, 32, 22),
            32, 3, agent_mod.make_guid(agent_mod._SUBTYPE_IEEE_FLOAT))
        self.assertEqual(agent_mod.parse_wave_format(bytes(ext)), (48000, 2, "f32"))
        pcm = agent_mod.WAVEFORMATEXTENSIBLE(
            agent_mod.WAVEFORMATEX(0xFFFE, 2, 48000, 192000, 4, 16, 22),
            16, 3, agent_mod.make_guid(agent_mod._SUBTYPE_PCM))
        self.assertEqual(agent_mod.parse_wave_format(bytes(pcm)), (48000, 2, "s16"))

    def test_struct_sizes_packed(self):
        self.assertEqual(ctypes.sizeof(agent_mod.WAVEFORMATEX), 18)
        self.assertEqual(ctypes.sizeof(agent_mod.WAVEFORMATEXTENSIBLE), 40)

    def test_parse_wave_format_extensible_raw_bytes(self):
        # 真实 WASAPI 返回的 40 字节 WAVEFORMATEXTENSIBLE（float32 48kHz 双声道）
        raw = struct.pack("<HHIIHHH", 0xFFFE, 2, 48000, 384000, 8, 32, 22)
        raw += struct.pack("<HI", 32, 3)
        raw += bytes.fromhex("0300000000001000800000aa00389b71")
        self.assertEqual(len(raw), 40)
        self.assertEqual(agent_mod.parse_wave_format(raw), (48000, 2, "f32"))
        pcm = struct.pack("<HHIIHHH", 0xFFFE, 2, 48000, 192000, 4, 16, 22)
        pcm += struct.pack("<HI", 16, 3)
        pcm += bytes.fromhex("0100000000001000800000aa00389b71")
        self.assertEqual(agent_mod.parse_wave_format(pcm), (48000, 2, "s16"))

    def test_parse_wave_format_unsupported(self):
        fmt = agent_mod.WAVEFORMATEX(1, 2, 48000, 96000, 4, 8, 0)
        with self.assertRaises(RuntimeError):
            agent_mod.parse_wave_format(bytes(fmt))

    def test_error_message_mapping(self):
        self.assertIn("找不到", agent_mod._win_audio_err(
            RuntimeError("GetDefaultAudioEndpoint 失败（HRESULT=0x80070490）")))
        self.assertIn("Windows 音频初始化失败", agent_mod._win_audio_err(RuntimeError("boom")))


class ResamplerTests(unittest.TestCase):
    def test_downsample_48k_to_24k_stereo_continuous(self):
        r = agent_mod.LinearResampler(48000, 24000, 2)
        ramp = np.arange(480, dtype=np.float32).reshape(-1, 1)
        x = np.hstack([ramp, ramp])
        out = []
        for i in range(0, 480, 96):
            out.append(r.process(x[i:i + 96]))
        y = np.vstack(out)
        self.assertEqual(len(y), 240)
        # 2:1 抽取应取偶数样本 0,2,4,...
        np.testing.assert_allclose(y[:5, 0], [0, 2, 4, 6, 8])
        # 跨包连续：第二包首样本为 96*2/2=96
        self.assertAlmostEqual(float(y[48, 0]), 96.0, places=3)

    def test_downsample_44k1_to_24k_count(self):
        r = agent_mod.LinearResampler(44100, 24000, 1)
        ramp = np.arange(44100, dtype=np.float32).reshape(-1, 1)
        out = []
        for i in range(0, 44100, 441):
            out.append(r.process(ramp[i:i + 441]))
        y = np.vstack(out)
        self.assertAlmostEqual(len(y), 24000, delta=2)
        self.assertLess(float(y[0, 0]), float(y[-1, 0]))

    def test_upsample_8k_to_24k(self):
        r = agent_mod.LinearResampler(8000, 24000, 1)
        x = np.arange(800, dtype=np.float32).reshape(-1, 1)
        y = r.process(x)
        self.assertEqual(len(y), 2400)
        np.testing.assert_allclose(y[:4, 0], [0.0, 1 / 3, 2 / 3, 1.0], rtol=1e-4)

    def test_passthrough_same_rate(self):
        r = agent_mod.LinearResampler(24000, 24000, 1)
        x = np.arange(10, dtype=np.float32).reshape(-1, 1)
        y = r.process(x)
        self.assertEqual(y.shape, x.shape)


class ConverterTests(unittest.TestCase):
    def test_float_stereo_48k_to_mono_s16_24k(self):
        c = agent_mod.WinAudioConverter(48000, 2, "f32", out_rate=24000, out_channels=1)
        frames = np.zeros((480, 2), dtype="<f4")
        frames[:, 0] = 0.5
        frames[:, 1] = 0.5
        out = c.feed(frames.tobytes())
        pcm = np.frombuffer(out, dtype="<i2")
        self.assertEqual(len(pcm), 240)
        self.assertTrue(np.all(np.abs(pcm) > 16000))   # 0.5 → 约 16383

    def test_s16_passthrough_stereo(self):
        c = agent_mod.WinAudioConverter(24000, 2, "s16", out_rate=24000, out_channels=2)
        frames = np.full((240, 2), 1000, dtype="<i2")
        pcm = np.frombuffer(c.feed(frames.tobytes()), dtype="<i2")
        self.assertEqual(len(pcm), 480)   # 240 帧 × 2 声道
        self.assertTrue(np.all(np.abs(pcm - 1000) <= 1))

    def test_mono_to_stereo_duplicate(self):
        c = agent_mod.WinAudioConverter(24000, 1, "s16", out_rate=24000, out_channels=2)
        frames = np.full((100, 1), 500, dtype="<i2")
        pcm = np.frombuffer(c.feed(frames.tobytes()), dtype="<i2")
        self.assertEqual(len(pcm), 200)
        self.assertTrue(np.all(np.abs(pcm - 500) <= 1))

    def test_clipping_and_partial_frame_trim(self):
        c = agent_mod.WinAudioConverter(24000, 1, "f32", out_rate=24000, out_channels=1)
        frames = np.array([[2.0], [-2.0], [0.0]], dtype="<f4")
        raw = frames.tobytes() + b"\x00\x00"   # 末尾多 2 字节，应被裁掉
        pcm = np.frombuffer(c.feed(raw), dtype="<i2")
        self.assertEqual(len(pcm), 3)
        self.assertEqual(int(pcm[0]), 32767)
        self.assertEqual(int(pcm[1]), -32768)
        self.assertEqual(int(pcm[2]), 0)


class AudioSupportTests(unittest.TestCase):
    def test_audio_supported_linux_requires_parec(self):
        with mock.patch.object(agent_mod, "IS_WIN", False):
            with mock.patch.object(agent_mod.shutil, "which", return_value="/usr/bin/parec"):
                self.assertTrue(agent_mod.audio_supported())
            with mock.patch.object(agent_mod.shutil, "which", return_value=None):
                self.assertFalse(agent_mod.audio_supported())

    def test_audio_supported_windows_true(self):
        with mock.patch.object(agent_mod, "IS_WIN", True):
            with mock.patch.object(agent_mod.shutil, "which", return_value=None):
                self.assertTrue(agent_mod.audio_supported())

    def test_win_audio_probe_non_windows(self):
        with mock.patch.object(agent_mod, "IS_WIN", False):
            ok, err = agent_mod.win_audio_probe()
        self.assertFalse(ok)
        self.assertTrue(err)


class FakeAgent:
    def __init__(self):
        self.clients = {1: FakeClient(1)}
        self.audio_pkts = []
        self.fail_msg = None

    def call_soon(self, fn, *args):
        fn(*args)

    def deliver_audio(self, pcm):
        self.audio_pkts.append(pcm)

    def fail_audio(self, err):
        self.fail_msg = err


class FakeCapture:
    mix_rate = 48000
    mix_channels = 2
    mix_format = "f32"
    device_id = "fake-speaker"

    def __init__(self):
        self.reads = 0
        self.closed = False

    def open(self, start=True):
        pass

    def read(self):
        self.reads += 1
        if self.reads > 60:
            return None
        # 10ms 双声道 float32 1.0 → 转成 24kHz 单声道 s16 每包 480 字节
        return np.ones((480, 2), dtype="<f4").tobytes()

    def close(self):
        self.closed = True


class AudioSubscribeTests(unittest.IsolatedAsyncioTestCase):
    TOKEN = "test-token-audio-1234567890"

    def _make_agent(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        token_file = Path(tmp.name) / "token"
        token_file.write_text(self.TOKEN, encoding="utf-8")
        args = argparse.Namespace(
            port=0, bind="127.0.0.1", lan=False, display=":0",
            token="", token_file=str(token_file), name="test-host", id="test-id",
            devices=str(Path(tmp.name) / "devices.json"), confirm=False, print_url=False,
            files=False, files_dir=None, files_max_mb=None,
        )
        patches = {
            "X11Input": DummyInput,
            "WinInput": DummyInput,
            "x11_geometry": lambda _d: (640, 480),
            "enumerate_monitors": lambda _d: [{"i": 0, "name": "S0", "x": 0, "y": 0,
                                               "w": 640, "h": 480, "primary": True}],
        }
        for name, val in patches.items():
            if hasattr(agent_mod, name):
                p = mock.patch.object(agent_mod, name, val)
                p.start()
                self.addCleanup(p.stop)
        return agent_mod.Agent(args)

    def test_audio_subscribe_windows_ok(self):
        agent = self._make_agent()
        cl = FakeClient(1)
        agent.clients = {1: cl}
        with mock.patch.object(agent_mod, "IS_WIN", True), \
                mock.patch.object(agent_mod, "win_audio_probe", return_value=(True, "")):
            agent.handle_msg(cl, {"t": "audio", "on": True})
        self.assertTrue(cl.audio)
        msg = cl.messages[-1]
        self.assertEqual(msg["t"], "audio")
        self.assertEqual(msg["on"], 1)
        self.assertEqual(msg["rate"], agent_mod.AUDIO_RATE)
        self.assertEqual(msg["ch"], agent_mod.AUDIO_CHANNELS)

    def test_audio_subscribe_windows_probe_fail(self):
        agent = self._make_agent()
        cl = FakeClient(1)
        agent.clients = {1: cl}
        with mock.patch.object(agent_mod, "IS_WIN", True), \
                mock.patch.object(agent_mod, "win_audio_probe",
                                  return_value=(False, "找不到可用的音频输出设备")):
            agent.handle_msg(cl, {"t": "audio", "on": True})
        self.assertFalse(cl.audio)
        msg = cl.messages[-1]
        self.assertEqual(msg["t"], "audio")
        self.assertEqual(msg["on"], 0)
        self.assertIn("音频输出设备", msg["err"])

    def test_audio_unsubscribe(self):
        agent = self._make_agent()
        cl = FakeClient(1, audio=True)
        agent.clients = {1: cl}
        with mock.patch.object(agent_mod, "IS_WIN", True):
            agent.handle_msg(cl, {"t": "audio", "on": False})
        self.assertFalse(cl.audio)
        self.assertEqual(cl.messages[-1], {"t": "audio", "on": 0, "err": ""})

    def test_fail_audio_notifies_only_subscribers(self):
        agent = self._make_agent()
        sub = FakeClient(2, audio=True)
        other = FakeClient(3, audio=False)
        agent.clients = {2: sub, 3: other}
        agent.fail_audio("设备失效")
        self.assertFalse(sub.audio)
        self.assertEqual(sub.messages[-1], {"t": "audio", "on": 0, "err": "设备失效"})
        self.assertEqual(other.messages, [])
        self.assertFalse(other.audio)

    def test_hello_reports_windows_audio_support(self):
        with mock.patch.object(agent_mod, "IS_WIN", True):
            self.assertTrue(agent_mod.audio_supported())


class WindowsWorkerTests(unittest.TestCase):
    def test_run_windows_streams_pcm_chunks(self):
        fa = FakeAgent()
        fa.clients = {1: FakeClient(1, audio=True)}
        worker = agent_mod.AudioWorker(fa)
        with mock.patch.object(agent_mod, "IS_WIN", True), \
                mock.patch.object(agent_mod, "WinLoopbackCapture", FakeCapture), \
                mock.patch.object(agent_mod, "log", lambda *a, **k: None):
            worker.start()
            deadline = time.time() + 5.0
            while time.time() < deadline and not fa.audio_pkts:
                time.sleep(0.01)
            worker.stop_ev.set()
            worker.join(timeout=3.0)
        self.assertTrue(fa.audio_pkts, "应在 Windows 路径产出 PCM 包")
        chunk = max(320, agent_mod.AUDIO_RATE * agent_mod.AUDIO_CHANNELS * 2
                    * agent_mod.AUDIO_CHUNK_MS // 1000)
        self.assertEqual(len(fa.audio_pkts[0]), chunk)
        self.assertIsNone(fa.fail_msg)

    def test_run_windows_failure_notifies_clients(self):
        fa = FakeAgent()
        fa.clients = {1: FakeClient(1, audio=True)}

        class BrokenCapture(FakeCapture):
            def open(self, start=True):
                raise RuntimeError("GetDefaultAudioEndpoint 失败（HRESULT=0x80070490）")

        worker = agent_mod.AudioWorker(fa)
        with mock.patch.object(agent_mod, "IS_WIN", True), \
                mock.patch.object(agent_mod, "WinLoopbackCapture", BrokenCapture), \
                mock.patch.object(agent_mod, "log", lambda *a, **k: None):
            worker.start()
            deadline = time.time() + 5.0
            while time.time() < deadline and fa.fail_msg is None:
                time.sleep(0.01)
            worker.stop_ev.set()
            worker.join(timeout=3.0)
        self.assertIn("找不到可用的音频输出设备", fa.fail_msg or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
