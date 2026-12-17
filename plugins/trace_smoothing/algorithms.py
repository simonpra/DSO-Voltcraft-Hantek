"""Pure-NumPy signal smoothing algorithms and per-channel temporal EMA state."""

from __future__ import annotations

import functools
from typing import Any

import numpy as np

ALGORITHM_OPTIONS: list[tuple[str, str]] = [
    ("moving_average", "Moving Average"),
    ("gaussian", "Gaussian"),
    ("savitzky_golay", "Savitzky-Golay"),
    ("median", "Median"),
    ("ema", "Frame Average (EMA)"),
]

SPATIAL_ALGORITHMS: frozenset[str] = frozenset(
    {"moving_average", "gaussian", "savitzky_golay", "median"}
)


def normalize_window(window: int, max_len: int) -> int:
    """Clamp ``window`` to an odd integer within ``[1, max_len]``."""
    if max_len <= 0:
        return 1
    limit = max_len if max_len % 2 == 1 else max(1, max_len - 1)
    w = max(1, min(int(window), limit))
    if w % 2 == 0:
        w = max(1, w - 1)
    return w


def _prepare_array_and_window(
    samples: np.ndarray, window: int
) -> tuple[np.ndarray, int]:
    arr = np.asarray(samples, dtype=np.float64).ravel()
    if arr.size < 3:
        return arr.copy(), 1
    w = normalize_window(window, arr.size)
    if w < 3:
        return arr.copy(), 1
    return arr, w


def smooth_moving_average(samples: np.ndarray, window: int) -> np.ndarray:
    """Apply an edge-padded uniform boxcar moving average filter."""
    arr, w = _prepare_array_and_window(samples, window)
    if w < 3:
        return arr
    half = w // 2
    padded = np.pad(arr, half, mode="edge")
    kernel = np.full(w, 1.0 / float(w), dtype=np.float64)
    return np.convolve(padded, kernel, mode="valid")


def smooth_gaussian(samples: np.ndarray, window: int) -> np.ndarray:
    """Apply an edge-padded Gaussian low-pass convolution filter."""
    arr, w = _prepare_array_and_window(samples, window)
    if w < 3:
        return arr
    half = w // 2
    sigma = max(0.5, float(w) / 4.0)
    x = np.arange(-half, half + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(arr, half, mode="edge")
    return np.convolve(padded, kernel, mode="valid")


@functools.lru_cache(maxsize=64)
def _savgol_kernel(window: int, polyorder: int) -> np.ndarray:
    """Compute and cache 1D Savitzky-Golay smoothing convolution weights."""
    half = window // 2
    x = np.arange(-half, half + 1, dtype=np.float64)
    vandermonde = np.vander(x, N=polyorder + 1, increasing=True)
    # Row 0 of pseudoinverse evaluates the fitted polynomial at x = 0.
    # Reverse for np.convolve (symmetric for smoothing, kept explicit for clarity).
    coeffs = np.linalg.pinv(vandermonde)[0]
    return coeffs[::-1].copy()


def smooth_savitzky_golay(
    samples: np.ndarray, window: int, polyorder: int = 3
) -> np.ndarray:
    """Apply a local polynomial Savitzky-Golay smoothing filter."""
    arr, w = _prepare_array_and_window(samples, window)
    if w < 3:
        return arr
    p = min(int(polyorder), max(1, w - 2))
    half = w // 2
    padded = np.pad(arr, half, mode="edge")
    return np.convolve(padded, _savgol_kernel(w, p), mode="valid")


def smooth_median(samples: np.ndarray, window: int) -> np.ndarray:
    """Apply an edge-padded sliding-window median filter."""
    arr, w = _prepare_array_and_window(samples, window)
    if w < 3:
        return arr
    half = w // 2
    padded = np.pad(arr, half, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, w)
    return np.median(windows, axis=1)


def apply_spatial_smoothing(
    algorithm: str, samples: np.ndarray, window: int
) -> np.ndarray:
    """Dispatch spatial smoothing by ``algorithm`` key."""
    if algorithm == "moving_average":
        return smooth_moving_average(samples, window)
    if algorithm == "gaussian":
        return smooth_gaussian(samples, window)
    if algorithm == "savitzky_golay":
        return smooth_savitzky_golay(samples, window)
    if algorithm == "median":
        return smooth_median(samples, window)
    raise ValueError(f"Unknown spatial smoothing algorithm: {algorithm!r}")


class ChannelEMAFilter:
    """Per-channel cross-frame exponential moving average filter."""

    def __init__(self) -> None:
        self._ema: dict[str, np.ndarray] = {}
        self._last_ts: dict[str, float | None] = {}
        self._last_meta: dict[str, tuple[Any, ...]] = {}

    def update(
        self,
        ch_key: str,
        samples: np.ndarray,
        alpha: float,
        timestamp: float | None = None,
        meta: tuple[Any, ...] = (),
    ) -> np.ndarray:
        """Blend ``samples`` into the running channel average and return a copy."""
        arr = np.asarray(samples, dtype=np.float64).ravel()
        a = float(np.clip(alpha, 0.01, 1.0))

        prev = self._ema.get(ch_key)
        if (
            prev is None
            or prev.shape != arr.shape
            or self._last_meta.get(ch_key) != meta
        ):
            self._ema[ch_key] = arr.copy()
            self._last_ts[ch_key] = timestamp
            self._last_meta[ch_key] = meta
            return self._ema[ch_key].copy()

        # Skip re-accumulation on frozen/paused captures that re-emit the same timestamp.
        if timestamp is not None and self._last_ts.get(ch_key) == timestamp:
            return prev.copy()

        updated = a * arr + (1.0 - a) * prev
        self._ema[ch_key] = updated
        self._last_ts[ch_key] = timestamp
        self._last_meta[ch_key] = meta
        return updated.copy()

    def reset(self, ch_key: str | None = None) -> None:
        """Clear accumulated EMA state for one channel or all channels."""
        if ch_key is None:
            self._ema.clear()
            self._last_ts.clear()
            self._last_meta.clear()
            return
        self._ema.pop(ch_key, None)
        self._last_ts.pop(ch_key, None)
        self._last_meta.pop(ch_key, None)
