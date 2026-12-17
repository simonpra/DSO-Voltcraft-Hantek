"""Unit tests for ``src.utils.functions``."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

import numpy as np

from src.utils.functions import (
    compute_measurements,
    export_capture_csv,
    load_capture_npz,
    save_capture_npz,
)


class TestComputeMeasurements(unittest.TestCase):
    """Tests for ``compute_measurements``."""

    def test_sine_wave_metrics(self) -> None:
        sample_rate = 100_000.0
        freq = 1_000.0
        amp = 2.0
        offset = 0.5
        t = np.arange(0, 1000) / sample_rate  # 10 ms = 10 full cycles
        samples = offset + amp * np.sin(2.0 * np.pi * freq * t)

        metrics = compute_measurements(samples, sample_rate)

        self.assertAlmostEqual(metrics["vmin"], offset - amp, places=3)
        self.assertAlmostEqual(metrics["vmax"], offset + amp, places=3)
        self.assertAlmostEqual(metrics["vpp"], 2.0 * amp, places=3)
        self.assertAlmostEqual(metrics["vmean"], offset, places=3)
        expected_vrms = np.sqrt(offset**2 + (amp**2) / 2.0)
        self.assertAlmostEqual(metrics["vrms"], expected_vrms, places=3)
        self.assertIsNotNone(metrics["freq_hz"])
        self.assertAlmostEqual(metrics["freq_hz"], freq, delta=5.0)

    def test_dc_signal_has_no_frequency(self) -> None:
        samples = np.full(256, -1.25, dtype=np.float64)
        metrics = compute_measurements(samples, 10_000.0)

        self.assertAlmostEqual(metrics["vmin"], -1.25)
        self.assertAlmostEqual(metrics["vmax"], -1.25)
        self.assertAlmostEqual(metrics["vpp"], 0.0)
        self.assertAlmostEqual(metrics["vmean"], -1.25)
        self.assertAlmostEqual(metrics["vrms"], 1.25)
        self.assertIsNone(metrics["freq_hz"])

    def test_empty_array_returns_none_metrics(self) -> None:
        metrics = compute_measurements(np.array([], dtype=np.float64), 1_000.0)
        for key in ("vmin", "vmax", "vpp", "vmean", "vrms", "freq_hz"):
            self.assertIsNone(metrics[key])

    def test_zero_sample_rate_returns_none_frequency(self) -> None:
        t = np.linspace(0.0, 2.0 * np.pi, 100)
        samples = np.sin(t)
        metrics = compute_measurements(samples, 0.0)
        self.assertIsNone(metrics["freq_hz"])
        self.assertIsNotNone(metrics["vpp"])


class TestCaptureIO(unittest.TestCase):
    """Tests for ``save_capture_npz``, ``load_capture_npz``, and ``export_capture_csv``."""

    def test_npz_round_trip(self) -> None:
        waveform = {
            "ch1": np.array([0.0, 1.0, 0.0, -1.0], dtype=np.float64),
            "ch2": np.array([0.5, 0.5, -0.5, -0.5], dtype=np.float64),
            "sample_rate": 250_000.0,
            "timebase_s": 1e-3,
            "vdiv_ch1": 1.0,
            "vdiv_ch2": 0.5,
            "trigger_level": 0.25,
            "timestamp": 1700000000.0,
            "source": "simulator",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "nested" / "capture.npz"
            save_capture_npz(str(target), waveform)
            self.assertTrue(target.exists())

            loaded = load_capture_npz(str(target))
            np.testing.assert_allclose(loaded["ch1"], waveform["ch1"])
            np.testing.assert_allclose(loaded["ch2"], waveform["ch2"])
            self.assertEqual(loaded["sample_rate"], waveform["sample_rate"])
            self.assertEqual(loaded["timebase_s"], waveform["timebase_s"])
            self.assertEqual(loaded["source"], "simulator")

    def test_export_csv_writes_expected_rows(self) -> None:
        waveform = {
            "ch1": np.array([0.0, 1.5, -1.5], dtype=np.float64),
            "ch2": np.array([0.2, 0.4], dtype=np.float64),
            "sample_rate": 1000.0,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "out.csv"
            export_capture_csv(str(csv_path), waveform)

            with csv_path.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))

        self.assertEqual(rows[0], ["time_s", "ch1", "ch2"])
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1][0], "0")
        self.assertEqual(rows[2][0], "0.001")
        self.assertEqual(rows[3][2], "")  # ch2 shorter than ch1

    def test_export_csv_raises_without_channels(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "empty.csv"
            with self.assertRaises(ValueError):
                export_capture_csv(str(csv_path), {"sample_rate": 1000.0})


if __name__ == "__main__":
    unittest.main()
