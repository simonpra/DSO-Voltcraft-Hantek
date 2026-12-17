"""Unit tests for the Hantek IDSO1070 protocol encoder/decoder."""

from __future__ import annotations

import struct
import unittest

import numpy as np

from src.core.processor import WaveformProcessor, zoom_fast_timebase
from src.core.protocol.idso1070 import (
    END_MAGIC,
    HEADER_MAGIC,
    PACKET_SIZE,
    PAYLOAD_SIZE,
    ChannelConfig,
    ChannelSelector,
    DeviceCalibration,
    SampleAssembler,
    ScopeConfig,
    TriggerChannel,
    VoltageDiv,
    apply_interleaved_calibration,
    build_command,
    build_config_commands,
    build_init_commands,
    cmd_channel_selection,
    cmd_read_ram_count,
    cmd_relays_for_vdiv,
    cmd_sample_rate,
    cmd_set_auto_power_off,
    cmd_start_sampling,
    cmd_stop_sampling,
    cmd_write_eeprom,
    extract_packets,
    parse_eeprom_page00,
    parse_packet,
)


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


class TestIDSO1070Protocol(unittest.TestCase):
    def test_build_command_length_and_bytes(self) -> None:
        pkt = build_command(0xAA, 0x04, 0x00, 0x00)
        self.assertEqual(pkt, b"\xAA\x04\x00\x00")
        self.assertEqual(cmd_start_sampling(), b"\xAA\x04\x00\x00")
        self.assertEqual(cmd_stop_sampling(), b"\x57\x04\x00\x00")

    def test_init_and_config_commands_are_4_bytes_each(self) -> None:
        cfg = ScopeConfig(
            ch1=ChannelConfig(enabled=True, vdiv=1.0, coupling="DC"),
            ch2=ChannelConfig(enabled=True, vdiv=1.0, coupling="AC"),
            timebase=1e-3,
        )
        init_cmds = build_init_commands(cfg)
        self.assertGreaterEqual(len(init_cmds), 4)
        for cmd in init_cmds:
            self.assertEqual(len(cmd), 4)

        cfg_cmds = build_config_commands(cfg)
        self.assertGreaterEqual(len(cfg_cmds), 8)
        for cmd in cfg_cmds:
            self.assertEqual(len(cmd), 4)

    def test_extract_and_parse_packet(self) -> None:
        pkt = _make_packet(0xAA, 0x04, payload=bytes([0x20]) + bytes([128] * 500), counter=7)
        stream = bytearray(b"\x00\x11" + pkt + b"\x99")
        packets = extract_packets(stream)
        self.assertEqual(len(packets), 1)
        self.assertEqual(bytes(stream), b"\x99")

        parsed = packets[0]
        self.assertEqual(parsed.counter, 7)
        self.assertEqual(parsed.cmd_type, 0xAA)
        self.assertEqual(parsed.cmd_code, 0x04)
        self.assertEqual(len(parsed.payload), PAYLOAD_SIZE)
        self.assertEqual(len(pkt), PACKET_SIZE)

    def test_sample_assembler_two_channels(self) -> None:
        cfg = ScopeConfig(
            ch1=ChannelConfig(enabled=True, vdiv=1.0, coupling="DC"),
            ch2=ChannelConfig(enabled=True, vdiv=1.0, coupling="DC"),
            timebase=1e-3,
        )
        assembler = SampleAssembler()
        frame = None
        # 8 packets for 2 channels (2000 samples per channel)
        for idx in range(8):
            samples = bytes([128 + (i % 30) for i in range(500)])
            pkt = _make_packet(0xAA, 0x04, payload=bytes([0x20 | idx]) + samples, counter=idx)
            parsed = parse_packet(pkt)
            frame = assembler.push_packet(parsed, cfg)
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertIsNotNone(frame.ch1_raw)
        self.assertIsNotNone(frame.ch2_raw)
        assert frame.ch1_raw is not None and frame.ch2_raw is not None
        self.assertEqual(len(frame.ch1_raw), 2000)
        self.assertEqual(len(frame.ch2_raw), 2000)

    def test_sample_assembler_single_channel_native_4_packets(self) -> None:
        cfg = ScopeConfig.from_params({
            "timebase": "1ms/div",
            "ch1_enabled": True,
            "ch2_enabled": False,
        })
        self.assertEqual(cfg.packets_per_frame, 4)
        self.assertEqual(cfg.hardware_sample_rate_hz, 200_000.0)
        assembler = SampleAssembler()
        frame = None
        for idx in range(4):
            samples = bytes([188] * 500)
            pkt = _make_packet(0xAA, 0x04, payload=bytes([0x20 | idx]) + samples, counter=10 + idx)
            frame = assembler.push_packet(parse_packet(pkt), cfg)
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertIsNotNone(frame.ch1_raw)
        self.assertIsNone(frame.ch2_raw)
        assert frame.ch1_raw is not None
        self.assertEqual(len(frame.ch1_raw), 2000)
        self.assertTrue((frame.ch1_raw == 188).all())

    def test_relay_thresholds_match_protocol_spec(self) -> None:
        # 50mV: Relay 1 low (0x7F/0xBF), Relay 2 low (0xFD/0xFB)
        self.assertEqual(
            cmd_relays_for_vdiv(VoltageDiv.VDIV_50mV, VoltageDiv.VDIV_50mV),
            [b"\x55\x03\x7f\x00", b"\x55\x03\xfd\x00", b"\x55\x03\xbf\x00", b"\x55\x03\xfb\x00"],
        )
        # 100mV..500mV: Relay 1 low (0x7F/0xBF), Relay 2 HIGH (0x02/0x04)
        for vdiv in (VoltageDiv.VDIV_100mV, VoltageDiv.VDIV_200mV, VoltageDiv.VDIV_500mV):
            self.assertEqual(
                cmd_relays_for_vdiv(vdiv, vdiv),
                [b"\x55\x03\x7f\x00", b"\x55\x03\x02\x00", b"\x55\x03\xbf\x00", b"\x55\x03\x04\x00"],
            )
        # 1V..5V: Relay 1 HIGH (0x80/0x40), Relay 2 HIGH (0x02/0x04)
        self.assertEqual(
            cmd_relays_for_vdiv(VoltageDiv.VDIV_1V, VoltageDiv.VDIV_5V),
            [b"\x55\x03\x80\x00", b"\x55\x03\x02\x00", b"\x55\x03\x40\x00", b"\x55\x03\x04\x00"],
        )

    def test_sample_rate_channel_selection_and_ram_count_modes(self) -> None:
        # Dual-channel >= 500ns/div -> SR=0x00, CH_SEL=0x02
        self.assertEqual(cmd_sample_rate(500e-9, single_channel=False), b"\x55\x11\x00\x00")
        # Dual-channel <= 200ns/div -> SR=0x01 (125 MSa/s)
        self.assertEqual(cmd_sample_rate(200e-9, single_channel=False), b"\x55\x11\x01\x00")
        # Single-channel 500ns..1us/div -> SR=0x02 (200 MSa/s)
        self.assertEqual(cmd_sample_rate(1e-6, single_channel=True), b"\x55\x11\x02\x00")
        self.assertEqual(cmd_sample_rate(500e-9, single_channel=True), b"\x55\x11\x02\x00")
        # Single-channel <= 200ns/div -> SR=0x03 (250 MSa/s)
        self.assertEqual(cmd_sample_rate(200e-9, single_channel=True), b"\x55\x11\x03\x00")
        self.assertEqual(cmd_sample_rate(5e-9, single_channel=True), b"\x55\x11\x03\x00")

        # Channel selection
        self.assertEqual(cmd_channel_selection(True, False, fast_single=True), b"\x55\x04\x00\x00")
        self.assertEqual(cmd_channel_selection(False, True, fast_single=True), b"\x55\x04\x01\x00")
        self.assertEqual(cmd_channel_selection(True, False, fast_single=False), b"\x55\x04\x02\x00")
        self.assertEqual(cmd_channel_selection(True, True, fast_single=False), b"\x55\x04\x02\x00")
        self.assertEqual(cmd_channel_selection(False, False, fast_single=False), b"\x55\x04\x03\x00")

        # READ_RAM_COUNT: single slow = N/2 (1000, 4 pkts), single fast = 1500 (4 pkts), dual = 2000 (8 pkts)
        self.assertEqual(cmd_read_ram_count(1, 2000, 0.5, 4, fast_single=False), b"\x55\x16\xe8\x33")
        self.assertEqual(cmd_read_ram_count(1, 2000, 0.5, 4, fast_single=True), b"\x55\x16\xdc\x35")
        self.assertEqual(cmd_read_ram_count(2, 2000, 0.5, 8, fast_single=False), b"\x55\x16\xd0\x77")

    def test_eeprom_pages_ext_trigger_auto_power_off_and_write(self) -> None:
        # Build Page 0 with explicit CH1, EXT (<500), and CH2 trigger bounds
        words = [1100, 2500] * 18 + [1410, 3178, 372, 1355, 1406, 3174]
        payload0 = struct.pack("<42H", *words)
        cal = parse_eeprom_page00(payload0)
        self.assertEqual(cal.trigger_bounds(TriggerChannel.CH1), (1410, 3178))
        self.assertEqual(cal.trigger_bounds(TriggerChannel.EXT), (372, 1355))
        self.assertEqual(cal.trigger_bounds(TriggerChannel.CH2), (1406, 3174))

        # Page 4 swap flags + Pages 7-12 LUTs (verifying CH2 pages 11-12 do NOT overwrite CH1)
        words4 = [0] * 18
        words4[16] = 0
        words4[17] = 1
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=4, payload=struct.pack("<18h", *words4))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=7, payload=bytes([255] * 100))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=8, payload=bytes([254] * 100))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=9, payload=bytes([253] * 56))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=10, payload=bytes([1] * 100))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=11, payload=bytes([2] * 100))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=12, payload=bytes([3] * 56))))
        cal.apply_eeprom_packet(parse_packet(_make_packet(0xEE, 0xAA, param1=16, payload=bytes([0]))))

        self.assertEqual(cal.ch1_interleave_swap_flag, 0)
        self.assertEqual(cal.ch2_interleave_swap_flag, 1)
        self.assertEqual(int(cal.ch1_interleave_lut[0]), -1)
        self.assertEqual(int(cal.ch1_interleave_lut[150]), -2)
        self.assertEqual(int(cal.ch1_interleave_lut[250]), -3)
        self.assertEqual(int(cal.ch2_interleave_lut[0]), 1)
        self.assertEqual(int(cal.ch2_interleave_lut[150]), 2)
        self.assertEqual(int(cal.ch2_interleave_lut[250]), 3)
        self.assertTrue(cal.auto_power_off)

        # Interleaved calibration: swap only when swap_enabled=True (250 MSa/s)
        raw = np.array([100, 120, 102, 122], dtype=np.uint8)
        no_swap = apply_interleaved_calibration(raw, ChannelSelector.CH1, cal, swap_enabled=False)
        swapped = apply_interleaved_calibration(raw, ChannelSelector.CH1, cal, swap_enabled=True)
        # LUT[100] == -2 (idx 100 is in page 8), so odd 120 -> 118
        self.assertEqual(no_swap.tolist(), [100, 118, 102, 120])
        self.assertEqual(swapped.tolist(), [118, 100, 120, 102])

        # Auto Power-Off commands & parsing
        self.assertEqual(cmd_set_auto_power_off(True), b"\x57\x05\x00\x00")
        self.assertEqual(cmd_set_auto_power_off(False), b"\x57\x06\x00\x00")
        self.assertTrue(parse_packet(_make_packet(0x57, 0x05)).data["enabled"])
        self.assertFalse(parse_packet(_make_packet(0x57, 0x06)).data["enabled"])

        # EEPROM write command framing (509 bytes)
        wr = cmd_write_eeprom(16, bytes([1]) + bytes(99))
        self.assertEqual(len(wr), PACKET_SIZE)
        self.assertEqual(wr[:4], b"\xee\xcc\x10\x00")
        self.assertEqual(wr[4], 1)
        self.assertEqual(wr[-1], END_MAGIC)
        with self.assertRaises(ValueError):
            cmd_write_eeprom(78, bytes(100))
        with self.assertRaises(ValueError):
            cmd_write_eeprom(0, bytes(50))

    def test_fast_timebase_zoom_preserves_display_span(self) -> None:
        # 2000 samples at 250 MSa/s (8 us span), displayed at 200ns/div (2 us span = 4x zoom)
        t = np.arange(2000, dtype=np.float64) / 250e6
        # Smooth rising step around sample 1005 (t = 4.02 us)
        sig = 1.0 + np.tanh((t - 4.02e-6) / 100e-9)
        z1, z2, eff_sr = zoom_fast_timebase(
            sig,
            None,
            sample_rate=250e6,
            timebase_s=200e-9,
            trigger_x_pos=0.5,
            trigger_source="CH1",
            trigger_level=1.0,
            trigger_rising=True,
        )
        assert z1 is not None and z2 is None
        self.assertEqual(z1.size, 2000)
        self.assertAlmostEqual(eff_sr, 1e9, places=1)
        self.assertAlmostEqual(z1.size / eff_sr, 10.0 * 200e-9, places=12)
        # Rising crossing at 1.0 V should be centered at index ~1000
        self.assertAlmostEqual(float(z1[1000]), 1.0, delta=0.05)

        # Verify WaveformProcessor integration
        proc = WaveformProcessor()
        wf = proc.to_waveform_dict(
            raw_ch1=np.clip(np.rint(128 + sig * 30.0), 0, 255).astype(np.uint8),
            vdiv_ch1=1.0,
            sample_rate=250e6,
            timebase_s=200e-9,
            trigger_level=1.0,
            trigger_x_pos=0.5,
            zoom_to_timebase=True,
        )
        self.assertAlmostEqual(wf["sample_rate"], 1e9, places=1)

    def test_timebase_sample_rates_match_hardware_divider(self) -> None:
        from src.core.protocol.idso1070 import TIMEBASE_LABEL_TO_ENUM, timebase_info

        for label in ("10us/div", "20us/div", "50us/div", "100us/div", "200us/div",
                      "500us/div", "1ms/div", "2ms/div", "5ms/div", "10ms/div",
                      "20ms/div", "50ms/div", "100ms/div", "200ms/div", "500ms/div"):
            _, sr = timebase_info(label)
            freq_div = int(TIMEBASE_LABEL_TO_ENUM[label])
            self.assertAlmostEqual(sr, 100_000_000.0 / (freq_div + 1), places=6)


if __name__ == "__main__":
    unittest.main()
