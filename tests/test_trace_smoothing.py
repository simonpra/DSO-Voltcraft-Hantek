"""Unit tests for the Trace Smoothing & CRT Phosphor plugin."""

from __future__ import annotations

import unittest
from typing import Any

import numpy as np

from plugins.trace_smoothing import TraceSmoothingPlugin
from plugins.trace_smoothing.algorithms import (
    ChannelEMAFilter,
    apply_spatial_smoothing,
    normalize_window,
    smooth_gaussian,
    smooth_median,
    smooth_moving_average,
    smooth_savitzky_golay,
)
from plugins.trace_smoothing.phosphor import (
    BG_COLOR,
    MAX_HISTORY,
    PhosphorHistory,
    _decimate_mean,
    blend_hex,
)
from src.core.app_context import AppContext
from src.core.events import EventBus


class _MockContext:
    """Minimal ``AppContext`` stand-in for headless plugin tests."""

    def __init__(self) -> None:
        self.event_bus = EventBus()
        self.state: dict[str, Any] = {
            "params": {
                "timebase": "1ms/div",
                "ch1_enabled": True,
                "ch1_vdiv": "1V",
                "ch1_coupling": "DC",
                "ch1_offset": 0.0,
                "ch2_enabled": True,
                "ch2_vdiv": "1V",
                "ch2_coupling": "DC",
                "ch2_offset": 0.0,
            },
            "frozen_waveform": None,
        }

    def get_service(self, _name: str) -> Any:
        return None


class _MockCanvas:
    """Lightweight Tkinter Canvas stub recording draw, hide, and z-order calls."""

    def __init__(self) -> None:
        self.created_lines: list[tuple[tuple[float, ...], dict[str, Any]]] = []
        self.deleted_tags: list[str] = []
        self.configured: list[tuple[str, dict[str, Any]]] = []
        self.raised: list[tuple[str, str]] = []
        self.lowered: list[tuple[str, str]] = []
        self.existing_tags: set[str] = {"graticule", "trigger_marker", "hud"}

    def delete(self, tag: str) -> None:
        self.deleted_tags.append(tag)
        if tag == "phosphor_overlay":
            self.existing_tags.discard("phosphor_overlay")

    def itemconfigure(self, tag: str, **kwargs: Any) -> None:
        self.configured.append((tag, kwargs))

    def create_line(self, *coords: float, **kwargs: Any) -> int:
        self.created_lines.append((coords, kwargs))
        for t in kwargs.get("tags", ()):
            self.existing_tags.add(t)
        return len(self.created_lines)

    def find_withtag(self, tag: str) -> tuple[int, ...]:
        return (1,) if tag in self.existing_tags else ()

    def tag_raise(self, tag: str, above_this: str) -> None:
        self.raised.append((tag, above_this))

    def tag_lower(self, tag: str, below_this: str) -> None:
        self.lowered.append((tag, below_this))


def _make_waveform(
    ch1: np.ndarray | None,
    ch2: np.ndarray | None,
    *,
    timestamp: float = 1.0,
    timebase_s: float = 1e-3,
) -> dict[str, Any]:
    return {
        "ch1": ch1,
        "ch2": ch2,
        "sample_rate": 200_000.0,
        "timebase_s": timebase_s,
        "vdiv_ch1": 1.0,
        "vdiv_ch2": 1.0,
        "trigger_level": 0.0,
        "timestamp": timestamp,
        "source": "simulator",
    }


class TestSmoothingAlgorithms(unittest.TestCase):
    """Tests for pure-NumPy spatial smoothing functions."""

    def test_normalize_window_enforces_odd_bounds(self) -> None:
        self.assertEqual(normalize_window(8, 100), 7)
        self.assertEqual(normalize_window(9, 100), 9)
        self.assertEqual(normalize_window(15, 10), 9)
        self.assertEqual(normalize_window(5, 2), 1)

    def test_spatial_filters_preserve_dc_and_length(self) -> None:
        dc = np.full(256, 1.25, dtype=np.float64)
        for algo in ("moving_average", "gaussian", "savitzky_golay", "median"):
            out = apply_spatial_smoothing(algo, dc, window=11)
            self.assertEqual(out.shape, dc.shape)
            np.testing.assert_allclose(out, dc, atol=1e-10)

    def test_spatial_filters_reduce_noise_variance(self) -> None:
        rng = np.random.default_rng(42)
        t = np.linspace(0.0, 2.0 * np.pi, 512)
        clean = np.sin(3.0 * t)
        noisy = clean + rng.normal(0.0, 0.25, size=clean.size)
        raw_err = float(np.std(noisy - clean))

        for algo in ("moving_average", "gaussian", "savitzky_golay", "median"):
            smoothed = apply_spatial_smoothing(algo, noisy, window=11)
            smoothed_err = float(np.std(smoothed - clean))
            self.assertLess(smoothed_err, raw_err * 0.65, msg=f"{algo} did not denoise enough")

    def test_median_eliminates_impulse_spike_preserving_step(self) -> None:
        step = np.concatenate([np.zeros(50), np.full(50, 2.0)])
        spiked = step.copy()
        spiked[20] = 10.0  # single-sample ADC spike
        out = smooth_median(spiked, window=5)
        np.testing.assert_allclose(out, step, atol=1e-12)

    def test_savitzky_golay_preserves_peak_better_than_moving_average(self) -> None:
        t = np.linspace(0.0, 2.0 * np.pi, 100)
        sine = np.sin(2.0 * t)
        sg = smooth_savitzky_golay(sine, window=21)
        ma = smooth_moving_average(sine, window=21)
        self.assertGreater(float(np.max(sg)), float(np.max(ma)))
        self.assertGreater(float(np.max(sg)), 0.95)

    def test_short_and_empty_edge_cases(self) -> None:
        empty = np.empty(0, dtype=np.float64)
        tiny = np.array([1.0, 2.0], dtype=np.float64)
        for fn in (smooth_moving_average, smooth_gaussian, smooth_savitzky_golay, smooth_median):
            self.assertEqual(fn(empty, 9).size, 0)
            np.testing.assert_allclose(fn(tiny, 9), tiny)


class TestChannelEMAFilter(unittest.TestCase):
    """Tests for temporal exponential moving average behavior."""

    def test_ema_converges_and_ignores_duplicate_timestamps(self) -> None:
        ema = ChannelEMAFilter()
        zero = np.zeros(16, dtype=np.float64)
        one = np.ones(16, dtype=np.float64)

        y0 = ema.update("ch1", zero, alpha=0.5, timestamp=1.0, meta=(1e-3, 1.0, "DC"))
        np.testing.assert_allclose(y0, zero)

        y1 = ema.update("ch1", one, alpha=0.5, timestamp=2.0, meta=(1e-3, 1.0, "DC"))
        np.testing.assert_allclose(y1, np.full(16, 0.5))

        # Repeated timestamp (frozen capture) must not advance the filter
        y1_frozen = ema.update("ch1", one, alpha=0.5, timestamp=2.0, meta=(1e-3, 1.0, "DC"))
        np.testing.assert_allclose(y1_frozen, y1)

        y2 = ema.update("ch1", one, alpha=0.5, timestamp=3.0, meta=(1e-3, 1.0, "DC"))
        np.testing.assert_allclose(y2, np.full(16, 0.75))

    def test_ema_resets_on_metadata_or_length_change(self) -> None:
        ema = ChannelEMAFilter()
        ema.update("ch1", np.zeros(16), alpha=0.25, timestamp=1.0, meta=(1e-3, 1.0, "DC"))
        # Timebase changed -> should reset immediately to the new frame
        reset_out = ema.update("ch1", np.full(16, 4.0), alpha=0.25, timestamp=2.0, meta=(2e-3, 1.0, "DC"))
        np.testing.assert_allclose(reset_out, np.full(16, 4.0))

        # Length changed -> should reset immediately
        len_out = ema.update("ch1", np.full(32, -2.0), alpha=0.25, timestamp=3.0, meta=(2e-3, 1.0, "DC"))
        np.testing.assert_allclose(len_out, np.full(32, -2.0))


class TestPhosphorHelpers(unittest.TestCase):
    """Tests for color blending and CRT persistence ring buffer."""

    def test_blend_hex_endpoints_midpoint_and_clamp(self) -> None:
        self.assertEqual(blend_hex("#FFFFFF", "#000000", 0.0), "#000000")
        self.assertEqual(blend_hex("#FFFFFF", "#000000", 1.0), "#FFFFFF")
        self.assertEqual(blend_hex("#FFFFFF", "#000000", -0.5), "#000000")
        self.assertEqual(blend_hex("#FFFFFF", "#000000", 2.0), "#FFFFFF")
        self.assertEqual(blend_hex("#FE0000", BG_COLOR, 1.0), "#FE0000")
        self.assertEqual(blend_hex("#00FF00", "#000000", 0.5), "#008000")

    def test_phosphor_history_ring_buffer_dedup_and_reset(self) -> None:
        hist = PhosphorHistory()
        arr = np.linspace(-1.0, 1.0, 64)
        for i in range(MAX_HISTORY + 6):
            hist.record("ch1", arr, vdiv=1.0, offset=0.0, timestamp=float(i), meta=(1e-3, 64))
            # Duplicate timestamp ignored
            hist.record("ch1", arr * 2.0, vdiv=1.0, offset=0.0, timestamp=float(i), meta=(1e-3, 64))

        frames = hist.get_frames("ch1", MAX_HISTORY + 10)
        self.assertEqual(len(frames), MAX_HISTORY)
        self.assertEqual(frames[-1].timestamp, float(MAX_HISTORY + 5))

        # Metadata change resets channel history
        hist.record("ch1", arr, vdiv=1.0, offset=0.0, timestamp=999.0, meta=(5e-3, 64))
        self.assertEqual(len(hist.get_frames("ch1", MAX_HISTORY)), 1)

        hist.reset()
        self.assertEqual(hist.get_frames("ch1", MAX_HISTORY), [])

    def test_decimate_mean_aligns_non_divisible_lengths_without_truncation(self) -> None:
        n = 2048
        width = 760
        for step_idx in (n // 2, (3 * n) // 4):
            arr = np.zeros(n, dtype=np.float64)
            arr[step_idx:] = 1.0
            expected_x = step_idx * float(width) / float(n - 1)

            x_beam, y_beam = _decimate_mean(arr, width=width, max_points=width)
            x_trail, y_trail = _decimate_mean(arr, width=width, max_points=width // 2)

            beam_cross = float(x_beam[int(np.argmax(y_beam >= 0.5))])
            trail_cross = float(x_trail[int(np.argmax(y_trail >= 0.5))])

            self.assertLess(abs(beam_cross - expected_x), 1.5)
            self.assertLess(abs(trail_cross - expected_x), 1.5)
            self.assertLess(abs(beam_cross - trail_cross), 1.5)


class TestTraceSmoothingPlugin(unittest.TestCase):
    """Integration tests for ``TraceSmoothingPlugin`` on ``EventBus``."""

    def test_plugin_discovery(self) -> None:
        import plugins.trace_smoothing as mod

        classes = AppContext._discover_component_classes(mod, mod.__name__)
        self.assertEqual(classes, [TraceSmoothingPlugin])

    def test_channel_selection_and_non_destructive_pipeline(self) -> None:
        ctx = _MockContext()
        plugin = TraceSmoothingPlugin()
        plugin.on_load(ctx)

        rng = np.random.default_rng(7)
        ch1_raw = np.sin(np.linspace(0.0, 4.0 * np.pi, 200)) + rng.normal(0.0, 0.3, 200)
        ch2_raw = np.cos(np.linspace(0.0, 4.0 * np.pi, 200)) + rng.normal(0.0, 0.3, 200)
        ch1_copy = ch1_raw.copy()
        ch2_copy = ch2_raw.copy()

        # Disabled -> pass-through
        wf = _make_waveform(ch1_raw, ch2_raw, timestamp=1.0)
        out = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf, raw=wf.copy())
        np.testing.assert_array_equal(out["ch1"], ch1_copy)
        np.testing.assert_array_equal(out["ch2"], ch2_copy)

        # CH1 only
        plugin.configure(smooth_enabled=True, ch1_enabled=True, ch2_enabled=False, algorithm="gaussian", window_size=11)
        out_ch1 = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf, raw=wf.copy())
        self.assertFalse(np.array_equal(out_ch1["ch1"], ch1_copy))
        np.testing.assert_array_equal(out_ch1["ch2"], ch2_copy)
        # Input waveform never mutated
        np.testing.assert_array_equal(wf["ch1"], ch1_copy)
        np.testing.assert_array_equal(wf["ch2"], ch2_copy)

        # CH2 only
        plugin.configure(ch1_enabled=False, ch2_enabled=True)
        out_ch2 = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf, raw=wf.copy())
        np.testing.assert_array_equal(out_ch2["ch1"], ch1_copy)
        self.assertFalse(np.array_equal(out_ch2["ch2"], ch2_copy))

        # Both channels
        plugin.configure(ch1_enabled=True, ch2_enabled=True)
        out_both = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf, raw=wf.copy())
        self.assertFalse(np.array_equal(out_both["ch1"], ch1_copy))
        self.assertFalse(np.array_equal(out_both["ch2"], ch2_copy))

        plugin.on_unload(ctx)

    def test_independent_crt_phosphor_standalone_and_layered(self) -> None:
        ctx = _MockContext()
        plugin = TraceSmoothingPlugin()
        plugin.on_load(ctx)

        t = np.linspace(0.0, 2.0 * np.pi, 128)
        raw_ch1 = np.sin(t) + 0.2 * np.sin(15.0 * t)
        raw_ch2 = np.cos(t)

        # 1) Standalone CRT Phosphor (smooth_enabled=False, phosphor_enabled=True, CH1 only)
        plugin.configure(
            smooth_enabled=False,
            phosphor_enabled=True,
            ch1_enabled=True,
            ch2_enabled=False,
            phosphor_persistence=6,
            phosphor_palette="p31_green",
        )

        last_out = None
        for idx in range(4):
            wf = _make_waveform(raw_ch1.copy(), raw_ch2.copy(), timestamp=float(idx + 1))
            last_out = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf, raw=wf.copy())
            # Raw samples are untouched because smooth_enabled is False
            np.testing.assert_array_equal(last_out["ch1"], raw_ch1)

        canvas = _MockCanvas()
        ctx.event_bus.publish(
            "OVERLAY_DRAW",
            {"canvas": canvas, "width": 640, "height": 400, "waveform": last_out},
        )
        # Only trace_ch1 hidden; 3 trail frames + 4 glow beam passes = 7 lines
        self.assertIn(("trace_ch1", {"state": "hidden"}), canvas.configured)
        self.assertNotIn(("trace_ch2", {"state": "hidden"}), canvas.configured)
        self.assertEqual(len(canvas.created_lines), 7)
        self.assertIn(("phosphor_overlay", "graticule"), canvas.raised)
        self.assertIn(("phosphor_overlay", "trigger_marker"), canvas.lowered)

        # 2) Layered: Savitzky-Golay smoothing + CRT Phosphor together on both channels
        plugin.configure(
            smooth_enabled=True,
            algorithm="savitzky_golay",
            window_size=11,
            phosphor_enabled=True,
            ch1_enabled=True,
            ch2_enabled=True,
        )
        wf5 = _make_waveform(raw_ch1.copy(), raw_ch2.copy(), timestamp=5.0)
        layered_out = ctx.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", wf5, raw=wf5.copy())
        self.assertFalse(np.array_equal(layered_out["ch1"], raw_ch1))
        # Phosphor history recorded the smoothed trace
        stored_ch1 = plugin._phosphor_history.get_frames("ch1", 1)[0].samples
        np.testing.assert_allclose(stored_ch1, layered_out["ch1"])

        # Unload cleanly removes subscriptions
        plugin.on_unload(ctx)
        canvas_after = _MockCanvas()
        ctx.event_bus.publish(
            "OVERLAY_DRAW",
            {"canvas": canvas_after, "width": 640, "height": 400, "waveform": layered_out},
        )
        self.assertEqual(canvas_after.created_lines, [])


if __name__ == "__main__":
    unittest.main()
