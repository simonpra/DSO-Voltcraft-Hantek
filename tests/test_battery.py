"""Unit tests for battery telemetry, voltage estimation, and live polling."""

from __future__ import annotations

import unittest

from src.core.device.battery import BatteryTracker, estimate_liion_voltage
from src.core.device.idso1070_session import IDSO1070StreamSession
from src.core.device.platforms.simulator import SimulatorDeviceBackend
from src.core.protocol.idso1070 import (
    END_MAGIC,
    HEADER_MAGIC,
    PAYLOAD_SIZE,
    CommandType,
    StateSubCode,
    cmd_read_battery_level,
    parse_packet,
)


def _make_packet(cmd_type: int, cmd_code: int, payload: bytes = b"", param1: int = 0) -> bytes:
    padded = payload.ljust(PAYLOAD_SIZE, b"\x00")[:PAYLOAD_SIZE]
    return (
        HEADER_MAGIC
        + bytes([0xFA, cmd_type, cmd_code, param1, 0x00])
        + padded
        + bytes([END_MAGIC])
    )


class TestBatteryTelemetry(unittest.TestCase):
    def test_parse_battery_packet(self) -> None:
        self.assertEqual(cmd_read_battery_level(), b"\x57\x03\x00\x00")
        raw = _make_packet(CommandType.STATE, StateSubCode.READ_BATTERY_LEVEL, bytes([56]))
        pkt = parse_packet(raw)
        self.assertEqual(pkt.kind, "battery")
        self.assertEqual(pkt.data["battery_level"], 56)

    def test_estimate_liion_voltage_bounds_and_monotonic(self) -> None:
        self.assertEqual(estimate_liion_voltage(-10), 3.20)
        self.assertEqual(estimate_liion_voltage(0), 3.20)
        self.assertEqual(estimate_liion_voltage(100), 4.20)
        self.assertEqual(estimate_liion_voltage(150), 4.20)
        voltages = [estimate_liion_voltage(p) for p in range(0, 101, 5)]
        self.assertEqual(voltages, sorted(voltages))
        self.assertGreater(estimate_liion_voltage(56), 3.75)
        self.assertLess(estimate_liion_voltage(56), 3.90)

    def test_tracker_smooths_ripple_and_detects_wifi_discharging_eta(self) -> None:
        tracker = BatteryTracker(source_name="WiFi")
        self.assertIsNone(tracker.get_info())

        # Simulate WiFi discharging from 60% -> 56% over 10 minutes with +/-1% jitter
        t0 = 1000.0
        samples = [
            (t0, 60),
            (t0 + 60, 59),
            (t0 + 120, 60),  # +1% ripple
            (t0 + 240, 58),
            (t0 + 360, 58),
            (t0 + 480, 57),
            (t0 + 600, 56),
        ]
        info = None
        for ts, lvl in samples:
            info = tracker.update(lvl, timestamp=ts)

        assert info is not None
        self.assertEqual(info["level"], 57)  # median of [58, 57, 56]
        self.assertEqual(info["raw_level"], 56)
        self.assertEqual(info["status"], "discharging")
        self.assertFalse(info["is_charging"])
        self.assertIsNotNone(info["trend_pct_per_hr"])
        self.assertLess(info["trend_pct_per_hr"], -10.0)
        self.assertIsNotNone(info["eta_minutes"])
        self.assertGreater(info["eta_minutes"], 60.0)

    def test_tracker_detects_usb_charging_and_full(self) -> None:
        tracker = BatteryTracker(source_name="USB")
        info = tracker.update(72, timestamp=100.0)
        self.assertEqual(info["status"], "usb_charging")
        self.assertTrue(info["is_charging"])

        tracker.reset()
        info_full = tracker.update(100, timestamp=200.0)
        self.assertEqual(info_full["status"], "usb_full")
        self.assertFalse(info_full["is_charging"])

    def test_tracker_infers_charging_over_wifi_on_rising_trend(self) -> None:
        tracker = BatteryTracker(source_name="WiFi")
        t0 = 2000.0
        for idx, lvl in enumerate((50, 51, 52, 53, 54)):
            info = tracker.update(lvl, timestamp=t0 + idx * 60.0)
        self.assertEqual(info["status"], "charging")
        self.assertTrue(info["is_charging"])
        self.assertIsNone(info["eta_minutes"])

    def test_session_preserves_battery_across_eeprom_packet(self) -> None:
        session = IDSO1070StreamSession(source_name="WiFi")
        bat_pkt = parse_packet(
            _make_packet(CommandType.STATE, StateSubCode.READ_BATTERY_LEVEL, bytes([64]))
        )
        eeprom_pkt = parse_packet(
            _make_packet(CommandType.EEPROM, 0xAA, bytes([0x10, 0x04] * 42), param1=0x00)
        )
        session._handle_parsed_packet(bat_pkt)
        session._handle_parsed_packet(eeprom_pkt)

        self.assertEqual(session.calibration.battery_level, 64)
        info = session.get_battery_info()
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info["level"], 64)
        self.assertEqual(info["source"], "WiFi")

    def test_simulator_battery_lifecycle(self) -> None:
        sim = SimulatorDeviceBackend(frame_rate_hz=30.0)
        self.assertIsNone(sim.get_battery_info())
        sim.start(0)
        try:
            info = sim.get_battery_info()
            self.assertIsNotNone(info)
            assert info is not None
            self.assertEqual(info["level"], 85)
            self.assertEqual(info["status"], "simulated")
        finally:
            sim.stop()
        self.assertIsNone(sim.get_battery_info())


if __name__ == "__main__":
    unittest.main()
