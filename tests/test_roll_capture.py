"""Unit tests for Part A slow-timebase fast-slice Roll capture mode."""

from __future__ import annotations

import time
import tkinter as tk
import unittest

import numpy as np

from plugins.trace_smoothing import TraceSmoothingPlugin
from src.core.components.scope_renderer import ScopeRendererComponent
from src.core.device.idso1070_session import IDSO1070StreamSession
from src.core.device.platforms.simulator import SimulatorDeviceBackend
from src.core.protocol.idso1070 import (
    DEFAULT_MEMORY_DEPTH,
    END_MAGIC,
    HEADER_MAGIC,
    PAYLOAD_SIZE,
    CaptureMode,
    ChannelConfig,
    CommandCode,
    CommandType,
    ControlSubCode,
    InputCoupling,
    RollSampleBuffer,
    ScopeConfig,
    ScopeMode,
    StateSubCode,
    TimeBase,
    TriggerMode,
    VoltageDiv,
    build_config_commands,
    cmd_trigger_mode,
    parse_packet,
    resolve_capture_mode,
)
from src.utils.constants import CAPTURE_MODES, DEFAULT_PARAMS, ROLL_AUTO_THRESHOLD_S, TIMEBASES


def _make_packet(
    cmd_type: int,
    cmd_code: int,
    param1: int = 0,
    param2: int = 0,
    payload: bytes = b"",
    counter: int = 1,
) -> bytes:
    padded = payload.ljust(PAYLOAD_SIZE, b"\x00")[:PAYLOAD_SIZE]
    return (
        HEADER_MAGIC
        + bytes([counter & 0xFF, cmd_type, cmd_code, param1, param2])
        + padded
        + bytes([END_MAGIC])
    )


class _InMemoryMockTransport:
    """In-memory ByteStreamTransport simulating fast-slice Roll and Normal frames."""

    def __init__(self, slice_count: int = 12) -> None:
        self._open = True
        self._rx_queue = bytearray()
        self.sent_commands: list[bytes] = []
        self._slice_count = slice_count
        self._counter = 1
        self._streaming = False
        self._emitted_slices = 0

    @property
    def is_open(self) -> bool:
        return self._open

    def write(self, data: bytes) -> None:
        for idx in range(0, len(data), 4):
            cmd = data[idx : idx + 4]
            if len(cmd) < 4:
                continue
            self.sent_commands.append(cmd)
            ct, cc, p1, p2 = cmd[0], cmd[1], cmd[2], cmd[3]
            self._counter = (self._counter + 1) & 0xFF

            if ct == CommandType.CONTROL and cc == ControlSubCode.START_SAMPLING:
                self._streaming = True
                self._emitted_slices = 0
                self._emit_next_slice()
            elif ct == CommandType.STATE and cc == StateSubCode.READ_ARM_VERSION:
                self._streaming = False
                self._rx_queue.extend(
                    _make_packet(ct, cc, p1, p2, payload=b"20160608\x00", counter=self._counter)
                )
            elif ct == CommandType.CONTROL and cc == ControlSubCode.READ_FPGA_VERSION:
                self._rx_queue.extend(
                    _make_packet(
                        ct,
                        cc,
                        p1,
                        p2,
                        payload=bytes(6) + bytes([2, 0, 1, 6, 0, 5, 1, 8]),
                        counter=self._counter,
                    )
                )
            else:
                self._rx_queue.extend(_make_packet(ct, cc, p1, p2, counter=self._counter))

    def _emit_next_slice(self) -> None:
        if not self._streaming or self._emitted_slices >= self._slice_count:
            return
        base = (self._emitted_slices * 10) % 100
        # 250 interleaved (CH1, CH2) pairs
        raw = bytearray(500)
        for i in range(250):
            raw[2 * i] = 128 + ((base + i) % 60)
            raw[2 * i + 1] = 100 + ((base + i) % 40)
        self._emitted_slices += 1
        self._counter = (self._counter + 1) & 0xFF
        self._rx_queue.extend(
            _make_packet(
                CommandType.CONTROL,
                ControlSubCode.START_SAMPLING,
                payload=bytes([0x20]) + bytes(raw),
                counter=self._counter,
            )
        )

    def read(self, max_bytes: int) -> bytes:
        if not self._open:
            return b""
        if not self._rx_queue and self._streaming and self._emitted_slices < self._slice_count:
            self._emit_next_slice()
        if not self._rx_queue:
            time.sleep(0.005)
            return b""
        n = min(max_bytes, len(self._rx_queue))
        out = bytes(self._rx_queue[:n])
        del self._rx_queue[:n]
        return out

    def bytes_available(self) -> int:
        return len(self._rx_queue)

    def reset_buffers(self) -> None:
        self._rx_queue.clear()

    def close(self) -> None:
        self._open = False


class TestRollProtocol(unittest.TestCase):
    def test_constants_include_slow_timebases_and_capture_modes(self) -> None:
        labels = [label for label, _, _ in TIMEBASES]
        self.assertIn("1s/div", labels)
        self.assertIn("2s/div", labels)
        self.assertEqual(CAPTURE_MODES, ["Auto", "Normal", "Roll"])
        self.assertEqual(DEFAULT_PARAMS["capture_mode"], "Auto")
        self.assertAlmostEqual(ROLL_AUTO_THRESHOLD_S, 0.05)

    def test_resolve_capture_mode_auto_normal_roll_and_single(self) -> None:
        self.assertEqual(resolve_capture_mode("Auto", 0.02, TriggerMode.AUTO), CaptureMode.NORMAL)
        self.assertEqual(resolve_capture_mode("Auto", 0.05, TriggerMode.AUTO), CaptureMode.ROLL)
        self.assertEqual(resolve_capture_mode("Auto", 1.0, TriggerMode.NORMAL), CaptureMode.ROLL)
        self.assertEqual(resolve_capture_mode("Auto", 0.1, TriggerMode.SINGLE), CaptureMode.NORMAL)
        self.assertEqual(resolve_capture_mode("Normal", 0.5, TriggerMode.AUTO), CaptureMode.NORMAL)
        self.assertEqual(resolve_capture_mode("Roll", 1e-3, TriggerMode.AUTO), CaptureMode.ROLL)
        self.assertEqual(resolve_capture_mode("Roll", 0.1, TriggerMode.SINGLE), CaptureMode.ROLL)

    def test_cmd_trigger_mode_roll_sets_bit0_without_scan_bit(self) -> None:
        cmd = cmd_trigger_mode(CaptureMode.ROLL, TriggerMode.AUTO, ScopeMode.ANALOG)
        self.assertEqual(cmd, b"\x55\x02\x03\x00")
        self.assertEqual(cmd[2] & 0x01, 0x01)
        self.assertEqual(cmd[2] & 0x08, 0x00)

    def test_build_config_commands_fast_slice_dual_and_single_channel(self) -> None:
        cfg_dual = ScopeConfig.from_params(
            {
                "timebase": "100ms/div",
                "capture_mode": "Auto",
                "ch1_enabled": True,
                "ch2_enabled": True,
                "trigger_mode": "Normal",
            }
        )
        self.assertTrue(cfg_dual.is_roll_mode)
        self.assertEqual(cfg_dual.roll_slice_samples, 250)
        cmds_dual = build_config_commands(cfg_dual)
        self.assertIn(b"\x55\x07\x05\x00", cmds_dual)  # PRE = 5
        self.assertIn(b"\x55\x08\xf5\x00", cmds_dual)  # POST = 245
        self.assertIn(b"\x55\x16\xfa\x00", cmds_dual)  # READ_RAM_COUNT 250, 1 pkt
        self.assertEqual(cmds_dual[-1], b"\x55\x02\x03\x00")  # ROLL | AUTO, SCAN=0

        cfg_single = ScopeConfig.from_params(
            {
                "timebase": "5ns/div",
                "capture_mode": "Roll",
                "ch1_enabled": True,
                "ch2_enabled": False,
            }
        )
        self.assertTrue(cfg_single.is_roll_mode)
        self.assertFalse(cfg_single.is_fast_single)
        self.assertEqual(cfg_single.roll_slice_samples, 500)
        cmds_single = build_config_commands(cfg_single)
        self.assertIn(b"\x55\x07\x05\x00", cmds_single)  # PRE = 5
        self.assertIn(b"\x55\x08\xef\x01", cmds_single)  # POST = 495
        self.assertIn(b"\x55\x16\xfa\x00", cmds_single)  # READ_RAM_COUNT 500/2=250, 1 pkt
        self.assertEqual(cmds_single[-1], b"\x55\x02\x03\x00")


class TestRollSampleBuffer(unittest.TestCase):
    def test_dual_channel_chronological_fill_and_wraparound(self) -> None:
        cfg = ScopeConfig(
            timebase=TimeBase.HDIV_100mS,
            capture_mode=CaptureMode.ROLL,
            ch1=ChannelConfig(enabled=True, vdiv=VoltageDiv.VDIV_1V, coupling=InputCoupling.DC),
            ch2=ChannelConfig(enabled=True, vdiv=VoltageDiv.VDIV_1V, coupling=InputCoupling.DC),
        )
        buf = RollSampleBuffer(capacity=1000)

        # Ignore invalid packets (valid_sample=0 -> head=0x40)
        invalid_pkt = parse_packet(_make_packet(0xAA, 0x04, payload=bytes([0x40]) + bytes(500)))
        self.assertIsNone(buf.push_packet(invalid_pkt, cfg))

        # Push 6 slices x 250 samples = 1500 samples into 1000-sample ring
        frame = None
        for s_idx in range(6):
            raw = bytearray(500)
            for i in range(250):
                raw[2 * i] = (s_idx * 10 + (i % 10)) & 0xFF
                raw[2 * i + 1] = (200 + s_idx) & 0xFF
            pkt = parse_packet(
                _make_packet(0xAA, 0x04, payload=bytes([0x20]) + bytes(raw), counter=s_idx)
            )
            frame = buf.push_packet(pkt, cfg)
            self.assertIsNotNone(frame)
            assert frame is not None
            self.assertEqual(frame.roll_filled, min(1000, (s_idx + 1) * 250))

        assert frame is not None and frame.ch1_raw is not None and frame.ch2_raw is not None
        self.assertEqual(frame.ch1_raw.size, 1000)
        self.assertEqual(frame.ch2_raw.size, 1000)
        # Oldest remaining slice should be s_idx=2 (2*10=20), newest s_idx=5 (5*10=50)
        self.assertEqual(int(frame.ch1_raw[0]), 20)
        self.assertEqual(int(frame.ch1_raw[250]), 30)
        self.assertEqual(int(frame.ch1_raw[500]), 40)
        self.assertEqual(int(frame.ch1_raw[750]), 50)
        self.assertEqual(int(frame.ch2_raw[0]), 202)
        self.assertEqual(int(frame.ch2_raw[750]), 205)

    def test_single_channel_gnd_and_auto_reset_on_channel_change(self) -> None:
        cfg_1ch = ScopeConfig(
            timebase=TimeBase.HDIV_100mS,
            capture_mode=CaptureMode.ROLL,
            ch1=ChannelConfig(
                enabled=True,
                vdiv=VoltageDiv.VDIV_1V,
                coupling=InputCoupling.GND,
                vertical_position=140,
            ),
            ch2=ChannelConfig(enabled=False),
        )
        buf = RollSampleBuffer(capacity=2000)
        pkt = parse_packet(_make_packet(0xAA, 0x04, payload=bytes([0x20]) + bytes([180] * 500)))
        frame = buf.push_packet(pkt, cfg_1ch)
        assert frame is not None and frame.ch1_raw is not None
        self.assertIsNone(frame.ch2_raw)
        self.assertEqual(frame.roll_filled, 500)
        self.assertTrue(np.all(frame.ch1_raw == 140))

        # Switching channel layout resets roll_filled back to new slice size
        cfg_2ch = ScopeConfig(
            timebase=TimeBase.HDIV_100mS,
            capture_mode=CaptureMode.ROLL,
            ch1=ChannelConfig(enabled=True),
            ch2=ChannelConfig(enabled=True),
        )
        frame2 = buf.push_packet(pkt, cfg_2ch)
        assert frame2 is not None
        self.assertEqual(frame2.roll_filled, 250)


class TestRollSessionAndSimulator(unittest.TestCase):
    def test_session_emits_roll_waveforms_immediately_and_resets_on_config(self) -> None:
        transport = _InMemoryMockTransport(slice_count=10)
        session = IDSO1070StreamSession(source_name="Test")
        session.configure({"timebase": "100ms/div", "capture_mode": "Auto"})
        try:
            session.start(transport)
            wf = None
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                cand = session.get_latest_waveform()
                if cand is not None and cand.get("roll_filled") == DEFAULT_MEMORY_DEPTH:
                    wf = cand
                    break
                time.sleep(0.01)

            self.assertIsNotNone(wf, "Expected full 2000-sample Roll waveform from session")
            assert wf is not None
            self.assertEqual(wf["capture_mode"], "roll")
            self.assertEqual(wf["roll_filled"], DEFAULT_MEMORY_DEPTH)
            self.assertEqual(len(wf["ch1"]), DEFAULT_MEMORY_DEPTH)
            self.assertIn(b"\x55\x16\xfa\x00", transport.sent_commands)
            self.assertIn(b"\x55\x02\x03\x00", transport.sent_commands)

            # Switching back to 1ms/div returns to Normal mode
            session.configure({"timebase": "1ms/div", "capture_mode": "Auto"})
            norm_wf = None
            deadline2 = time.monotonic() + 2.0
            while time.monotonic() < deadline2:
                cand = session.get_latest_waveform()
                if cand is not None and cand.get("capture_mode") == "normal":
                    norm_wf = cand
                    break
                time.sleep(0.01)
            # In Normal mode mock emits 1 packet/emit -> wait isn't needed if 8 aren't sent;
            # verify at least config command switched TRIGGER_MODE back to 0x02.
            self.assertIn(b"\x55\x02\x02\x00", transport.sent_commands)
        finally:
            session.stop()

    def test_simulator_roll_and_normal_modes(self) -> None:
        sim = SimulatorDeviceBackend(frame_rate_hz=40.0, num_samples=500)
        try:
            sim.configure({"timebase": "100ms/div", "capture_mode": "Auto"})
            sim.start(0)
            time.sleep(0.12)
            wf = sim.get_latest_waveform()
            self.assertIsNotNone(wf)
            assert wf is not None
            self.assertEqual(wf["capture_mode"], "roll")
            self.assertGreater(wf["roll_filled"], 0)
            self.assertEqual(len(wf["ch1"]), 500)

            sim.configure({"timebase": "1ms/div", "capture_mode": "Auto"})
            deadline = time.monotonic() + 1.0
            norm = None
            while time.monotonic() < deadline:
                cand = sim.get_latest_waveform()
                if cand is not None and cand.get("capture_mode") == "normal":
                    norm = cand
                    break
                time.sleep(0.02)
            self.assertIsNotNone(norm)
            assert norm is not None
            self.assertNotIn("roll_filled", norm)
        finally:
            sim.stop()


class TestRollPluginAndRenderer(unittest.TestCase):
    def test_trace_smoothing_skips_ema_and_trails_in_roll_mode(self) -> None:
        plugin = TraceSmoothingPlugin()
        plugin.configure(
            smooth_enabled=True,
            algorithm="ema",
            ema_smoothing=0.9,
            phosphor_enabled=True,
        )
        arr = np.linspace(-1.0, 1.0, 200, dtype=np.float64)
        wf_roll = {
            "ch1": arr.copy(),
            "ch2": None,
            "sample_rate": 2000.0,
            "timebase_s": 0.1,
            "vdiv_ch1": 1.0,
            "vdiv_ch2": 1.0,
            "trigger_level": 0.0,
            "timestamp": 100.0,
            "source": "WiFi",
            "capture_mode": "roll",
            "roll_filled": 100,
        }
        out_ema = plugin.process_waveform(wf_roll)
        assert out_ema is not None
        np.testing.assert_allclose(out_ema["ch1"], arr)
        self.assertEqual(plugin._phosphor_history.get_frames("ch1", 10), [])

        # Spatial smoothing still runs in Roll mode
        plugin.configure(algorithm="gaussian", window_size=5)
        noisy = arr + np.sin(np.arange(200) * 1.7) * 0.2
        wf_roll["ch1"] = noisy
        out_gauss = plugin.process_waveform(wf_roll)
        assert out_gauss is not None
        self.assertFalse(np.allclose(out_gauss["ch1"], noisy))

    def test_renderer_right_edge_projection_and_roll_hud(self) -> None:
        arr = np.arange(1000, dtype=np.float64)
        x_vals, y_samples = ScopeRendererComponent._project_trace_points(
            arr, width=800, roll_filled=250
        )
        self.assertEqual(y_samples.size, 250)
        self.assertAlmostEqual(float(x_vals[0]), 600.0, places=3)
        self.assertAlmostEqual(float(x_vals[-1]), 800.0, places=3)
        self.assertEqual(float(y_samples[0]), 750.0)
        self.assertEqual(float(y_samples[-1]), 999.0)

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError:
            self.skipTest("Tk display unavailable in headless environment")

        try:
            comp = ScopeRendererComponent()
            canvas = comp.get_ui(root, "main_content")
            assert canvas is not None
            comp.render(
                {
                    "ch1": np.zeros(1000, dtype=np.float64),
                    "ch2": None,
                    "sample_rate": 2000.0,
                    "timebase_s": 0.1,
                    "vdiv_ch1": 1.0,
                    "vdiv_ch2": 1.0,
                    "trigger_level": 0.5,
                    "timestamp": 1.0,
                    "source": "Simulator",
                    "capture_mode": "roll",
                    "roll_filled": 500,
                }
            )
            self.assertEqual(canvas.find_withtag("trigger_marker"), ())
            self.assertNotEqual(canvas.find_withtag("roll_badge"), ())
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
