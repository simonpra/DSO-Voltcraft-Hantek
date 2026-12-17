"""Waveform scaling and time-axis conversion for raw 8-bit ADC oscilloscope data."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from src.core.protocol.idso1070 import (
    CENTER_SAMPLE,
    COUNTS_PER_DIV,
    HORIZONTAL_DIVISIONS,
    vdiv_volts,
)


def _lanczos_resample(arr: np.ndarray, coords: np.ndarray, radius: int = 3) -> np.ndarray:
    """Vectorized Lanczos windowed-sinc interpolation of 1D array ``arr`` at ``coords``."""
    n = arr.size
    if n == 0 or coords.size == 0:
        return np.empty(0, dtype=np.float64)
    if n == 1:
        return np.full(coords.size, float(arr[0]), dtype=np.float64)

    i0 = np.floor(coords).astype(np.int64)
    offsets = np.arange(-radius + 1, radius + 1, dtype=np.int64)
    grid = i0[:, None] + offsets[None, :]
    d = coords[:, None] - grid
    idx = np.clip(grid, 0, n - 1)

    mask = np.abs(d) < float(radius)
    w = np.where(mask, np.sinc(d) * np.sinc(d / float(radius)), 0.0)
    w_sum = np.sum(w, axis=1, keepdims=True)
    w = np.where(w_sum != 0.0, w / w_sum, 0.0)
    return np.einsum("ij,ij->i", arr[idx], w)


def _find_soft_trigger_index(
    arr: np.ndarray,
    expected_idx: float,
    trigger_level: float,
    rising: bool = True,
    search_radius: int = 40,
) -> float | None:
    """Locate the sub-sample trigger crossing closest to ``expected_idx``."""
    n = arr.size
    if n < 2:
        return None
    lo = max(0, int(round(expected_idx)) - search_radius)
    hi = min(n - 1, int(round(expected_idx)) + search_radius)
    if hi <= lo:
        return None

    seg = arr[lo : hi + 1] - float(trigger_level)
    if rising:
        hits = np.flatnonzero((seg[:-1] < 0.0) & (seg[1:] >= 0.0))
    else:
        hits = np.flatnonzero((seg[:-1] > 0.0) & (seg[1:] <= 0.0))
    if hits.size == 0:
        return None

    # Interpolate fractional crossing positions and pick the one nearest expected_idx.
    denom = seg[hits + 1] - seg[hits]
    frac = np.where(denom != 0.0, -seg[hits] / denom, 0.0)
    positions = lo + hits.astype(np.float64) + frac
    nearest = int(np.argmin(np.abs(positions - expected_idx)))
    return float(positions[nearest])


def zoom_fast_timebase(
    ch1: np.ndarray | None,
    ch2: np.ndarray | None,
    *,
    sample_rate: float,
    timebase_s: float,
    trigger_x_pos: float = 0.5,
    trigger_source: str = "CH1",
    trigger_level: float = 0.0,
    trigger_rising: bool = True,
    horizontal_divisions: int = HORIZONTAL_DIVISIONS,
) -> tuple[np.ndarray | None, np.ndarray | None, float]:
    """Window and Lanczos-sinc resample fast timebases so ``len / rate == 10 * timebase_s``.

    When the acquired hardware buffer spans more time than the screen width
    (e.g. ``5ns/div .. 1us/div`` dual-channel or ``5ns/div .. 500ns/div`` single-channel),
    this zooms around the trigger point matching the official app's ``lerp_update``
    behavior and returns ``(ch1_zoomed, ch2_zoomed, effective_sample_rate)``.
    """
    ref_len = ch1.size if ch1 is not None else (ch2.size if ch2 is not None else 0)
    if ref_len < 4 or sample_rate <= 0.0 or timebase_s <= 0.0:
        return ch1, ch2, float(sample_rate)

    frame_span_s = ref_len / float(sample_rate)
    display_span_s = float(horizontal_divisions) * float(timebase_s)
    zoom_factor = frame_span_s / display_span_s
    if zoom_factor <= 1.001:
        return ch1, ch2, float(sample_rate)

    # Hardware PRE_TRIGGER_LENGTH adds +5 samples to int(N * trigger_x_pos).
    center = float(trigger_x_pos) * float(ref_len) + 5.0
    trig_arr = ch1 if trigger_source == "CH1" else (ch2 if trigger_source == "CH2" else None)
    if trig_arr is not None:
        refined = _find_soft_trigger_index(
            trig_arr,
            expected_idx=center,
            trigger_level=trigger_level,
            rising=trigger_rising,
            search_radius=max(16, int(round(0.025 * ref_len))),
        )
        if refined is not None:
            center = refined

    raw_window = float(ref_len) / zoom_factor
    start_idx = center - float(trigger_x_pos) * raw_window
    coords = start_idx + np.arange(ref_len, dtype=np.float64) / zoom_factor

    out_ch1 = _lanczos_resample(ch1, coords) if ch1 is not None else None
    out_ch2 = _lanczos_resample(ch2, coords) if ch2 is not None else None
    return out_ch1, out_ch2, float(sample_rate) * zoom_factor


@dataclass
class ProcessedWaveform:
    """Scaled floating-point oscilloscope waveform and corresponding time axes."""

    ch1: np.ndarray | None
    ch2: np.ndarray | None
    t_s: np.ndarray
    t_us: np.ndarray
    sample_rate: float
    timebase_s: float
    vdiv_ch1: float
    vdiv_ch2: float
    trigger_level: float
    timestamp: float
    source: str

    def to_waveform_dict(self) -> dict[str, Any]:
        """Return the canonical 9-key waveform dictionary contract."""
        return {
            "ch1": self.ch1,
            "ch2": self.ch2,
            "sample_rate": float(self.sample_rate),
            "timebase_s": float(self.timebase_s),
            "vdiv_ch1": float(self.vdiv_ch1),
            "vdiv_ch2": float(self.vdiv_ch2),
            "trigger_level": float(self.trigger_level),
            "timestamp": float(self.timestamp),
            "source": str(self.source),
        }


class WaveformProcessor:
    """Convert raw 8-bit ADC samples into calibrated voltage arrays and time axes."""

    def __init__(
        self,
        counts_per_div: float = COUNTS_PER_DIV,
        default_zero_adc: float = float(CENTER_SAMPLE),
    ) -> None:
        if counts_per_div <= 0.0:
            raise ValueError("counts_per_div must be positive")
        self.counts_per_div = float(counts_per_div)
        self.default_zero_adc = float(default_zero_adc)

    @staticmethod
    def _resolve_vdiv(vdiv: float | str) -> float:
        if isinstance(vdiv, str):
            return vdiv_volts(vdiv)
        val = float(vdiv)
        if val <= 0.0:
            raise ValueError(f"vdiv must be positive, got {vdiv!r}")
        return val

    def raw_to_volts(
        self,
        raw_samples: np.ndarray | bytes | bytearray | list[int],
        vdiv: float | str,
        offset: float = 0.0,
        zero_adc: float | None = None,
    ) -> np.ndarray:
        """Convert 8-bit unsigned ADC samples ``[0..255]`` to ``float64`` volts.

        The IDSO1070 spans 8 vertical divisions across 240 active counts
        (``[8..248]``), giving ``30.0`` ADC counts per division around
        ``zero_adc`` (128 by default, or the calibrated channel zero level).
        """
        if isinstance(raw_samples, (bytes, bytearray, memoryview)):
            arr = np.frombuffer(raw_samples, dtype=np.uint8).astype(np.float64)
        else:
            arr = np.asarray(raw_samples, dtype=np.float64).ravel()

        scale_v_per_div = self._resolve_vdiv(vdiv)
        baseline = self.default_zero_adc if zero_adc is None else float(zero_adc)
        return ((arr - baseline) / self.counts_per_div) * scale_v_per_div + float(offset)

    def volts_to_raw(
        self,
        volts: np.ndarray | list[float],
        vdiv: float | str,
        offset: float = 0.0,
        zero_adc: float | None = None,
    ) -> np.ndarray:
        """Convert voltage values back into clipped 8-bit ADC counts ``[0..255]``."""
        arr = np.asarray(volts, dtype=np.float64).ravel()
        scale_v_per_div = self._resolve_vdiv(vdiv)
        baseline = self.default_zero_adc if zero_adc is None else float(zero_adc)
        counts = ((arr - float(offset)) / scale_v_per_div) * self.counts_per_div + baseline
        return np.clip(np.rint(counts), 0, 255).astype(np.uint8)

    @staticmethod
    def build_time_axis(
        num_samples: int,
        sample_rate: float,
        trigger_x_pos: float = 0.0,
    ) -> np.ndarray:
        """Return a 1D ``float64`` time axis in seconds."""
        if num_samples <= 0:
            return np.empty(0, dtype=np.float64)
        rate = float(sample_rate)
        if rate <= 0.0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate!r}")
        idx = np.arange(num_samples, dtype=np.float64)
        if trigger_x_pos != 0.0:
            idx = idx - (float(trigger_x_pos) * num_samples)
        return idx / rate

    @classmethod
    def build_time_axis_us(
        cls,
        num_samples: int,
        sample_rate: float,
        trigger_x_pos: float = 0.0,
    ) -> np.ndarray:
        """Return a 1D ``float64`` time axis in microseconds."""
        return cls.build_time_axis(num_samples, sample_rate, trigger_x_pos=trigger_x_pos) * 1e6

    def process(
        self,
        raw_ch1: np.ndarray | bytes | bytearray | list[int] | None = None,
        raw_ch2: np.ndarray | bytes | bytearray | list[int] | None = None,
        *,
        vdiv_ch1: float | str = 1.0,
        vdiv_ch2: float | str = 1.0,
        offset_ch1: float = 0.0,
        offset_ch2: float = 0.0,
        zero_adc_ch1: float | None = None,
        zero_adc_ch2: float | None = None,
        sample_rate: float = 250_000.0,
        timebase_s: float = 1e-3,
        trigger_level: float = 0.0,
        trigger_x_pos: float = 0.0,
        trigger_source: str = "CH1",
        trigger_rising: bool = True,
        zoom_to_timebase: bool = False,
        timestamp: float | None = None,
        source: str = "USB",
    ) -> ProcessedWaveform:
        """Scale raw channel ADC arrays and compute seconds/microseconds time axes."""
        v1 = self._resolve_vdiv(vdiv_ch1)
        v2 = self._resolve_vdiv(vdiv_ch2)

        ch1 = (
            self.raw_to_volts(raw_ch1, v1, offset=offset_ch1, zero_adc=zero_adc_ch1)
            if raw_ch1 is not None
            else None
        )
        ch2 = (
            self.raw_to_volts(raw_ch2, v2, offset=offset_ch2, zero_adc=zero_adc_ch2)
            if raw_ch2 is not None
            else None
        )

        effective_rate = float(sample_rate)
        if zoom_to_timebase:
            zoom_x = trigger_x_pos if trigger_x_pos > 0.0 else 0.5
            ch1, ch2, effective_rate = zoom_fast_timebase(
                ch1,
                ch2,
                sample_rate=effective_rate,
                timebase_s=float(timebase_s),
                trigger_x_pos=zoom_x,
                trigger_source=trigger_source,
                trigger_level=float(trigger_level),
                trigger_rising=bool(trigger_rising),
            )

        num_samples = 0
        if ch1 is not None:
            num_samples = ch1.size
        elif ch2 is not None:
            num_samples = ch2.size

        t_s = self.build_time_axis(num_samples, effective_rate, trigger_x_pos=trigger_x_pos)
        t_us = t_s * 1e6

        return ProcessedWaveform(
            ch1=ch1,
            ch2=ch2,
            t_s=t_s,
            t_us=t_us,
            sample_rate=effective_rate,
            timebase_s=float(timebase_s),
            vdiv_ch1=v1,
            vdiv_ch2=v2,
            trigger_level=float(trigger_level),
            timestamp=time.time() if timestamp is None else float(timestamp),
            source=source,
        )

    def to_waveform_dict(
        self,
        raw_ch1: np.ndarray | bytes | bytearray | list[int] | None = None,
        raw_ch2: np.ndarray | bytes | bytearray | list[int] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Convenience wrapper returning the canonical waveform dictionary."""
        return self.process(raw_ch1=raw_ch1, raw_ch2=raw_ch2, **kwargs).to_waveform_dict()
