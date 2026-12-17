"""Unit tests for ``EventBus`` and waveform processing plugins."""

from __future__ import annotations

import unittest
from typing import Any

import numpy as np

from plugins.measurements import MeasurementsPlugin
from src.core.events import EventBus


class _MockContext:
    """Minimal ``AppContext`` stand-in for headless component tests."""

    def __init__(self) -> None:
        self.event_bus = EventBus()
        self.state: dict[str, Any] = {"params": {}, "frozen_waveform": None}

    def get_service(self, _name: str) -> Any:
        return None


class TestEventBus(unittest.TestCase):
    """Tests for ``EventBus`` pub/sub and pipeline behavior."""

    def test_subscribe_publish_and_unsubscribe(self) -> None:
        bus = EventBus()
        received: list[Any] = []

        def handler(data: Any) -> None:
            received.append(data)

        bus.subscribe("TEST_EVT", handler)
        bus.subscribe("TEST_EVT", handler)  # duplicate should be ignored
        bus.publish("TEST_EVT", {"ok": True})
        self.assertEqual(received, [{"ok": True}])

        bus.unsubscribe("TEST_EVT", handler)
        bus.publish("TEST_EVT", {"ok": False})
        self.assertEqual(received, [{"ok": True}])

    def test_publish_isolates_subscriber_errors(self) -> None:
        bus = EventBus()
        called: list[str] = []

        def failing(_data: Any) -> None:
            raise RuntimeError("boom")

        def healthy(data: Any) -> None:
            called.append(str(data))

        bus.subscribe("EVT", failing)
        bus.subscribe("EVT", healthy)
        bus.publish("EVT", "ping")
        self.assertEqual(called, ["ping"])

    def test_pipeline_chains_one_and_two_arg_stages(self) -> None:
        bus = EventBus()

        def stage_scale(data: np.ndarray) -> np.ndarray:
            return data * 2.0

        def stage_noop(_data: np.ndarray) -> None:
            return None

        def stage_add_raw(data: np.ndarray, raw: float) -> np.ndarray:
            return data + raw

        bus.subscribe("PIPE", stage_scale)
        bus.subscribe("PIPE", stage_noop)
        bus.subscribe("PIPE", stage_add_raw)

        out = bus.pipeline("PIPE", np.array([1.0, 2.0]), raw=0.5)
        np.testing.assert_allclose(out, np.array([2.5, 4.5]))

    def test_pipeline_isolates_stage_errors(self) -> None:
        bus = EventBus()

        def bad_stage(_data: int) -> int:
            raise ValueError("bad stage")

        def good_stage(data: int) -> int:
            return data + 10

        bus.subscribe("PIPE", bad_stage)
        bus.subscribe("PIPE", good_stage)
        self.assertEqual(bus.pipeline("PIPE", 5), 15)


class TestMeasurementsPlugin(unittest.TestCase):
    """Headless tests for ``MeasurementsPlugin`` via ``WAVEFORM_READY``."""

    def test_measurements_plugin_computes_ch1_and_ch2(self) -> None:
        ctx = _MockContext()
        plugin = MeasurementsPlugin()
        plugin.on_load(ctx)

        sr = 80_000.0
        t = np.arange(0, 1600) / sr  # 20 ms
        ch1 = 1.5 * np.sin(2.0 * np.pi * 2_000.0 * t)
        ch2 = 0.5 * np.sin(2.0 * np.pi * 500.0 * t)

        ctx.event_bus.publish(
            "WAVEFORM_READY",
            {
                "ch1": ch1,
                "ch2": ch2,
                "sample_rate": sr,
                "timebase_s": 2e-3,
                "vdiv_ch1": 1.0,
                "vdiv_ch2": 0.5,
                "trigger_level": 0.0,
                "timestamp": 1.0,
                "source": "simulator",
            },
        )

        metrics = plugin.get_metrics()
        self.assertAlmostEqual(metrics["ch1"]["vpp"], 3.0, places=2)
        self.assertAlmostEqual(metrics["ch1"]["freq_hz"], 2_000.0, delta=10.0)
        self.assertAlmostEqual(metrics["ch2"]["vpp"], 1.0, places=2)
        self.assertAlmostEqual(metrics["ch2"]["freq_hz"], 500.0, delta=5.0)

        plugin.on_unload(ctx)


if __name__ == "__main__":
    unittest.main()
