"""Pure-NumPy waveform measurements and capture file I/O helpers."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np


def compute_measurements(samples: np.ndarray, sample_rate: float) -> dict[str, float | None]:
    """Compute basic voltage and frequency metrics for a 1D sample array.

    Returns ``vmin``, ``vmax``, ``vpp``, ``vmean``, ``vrms``, and ``freq_hz``
    (estimated via interpolated rising zero-crossings; ``None`` if < 2 crossings).
    """
    arr = np.asarray(samples, dtype=np.float64)
    if arr.size == 0:
        return {
            "vmin": None,
            "vmax": None,
            "vpp": None,
            "vmean": None,
            "vrms": None,
            "freq_hz": None,
        }

    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    vpp = vmax - vmin
    vmean = float(np.mean(arr))
    vrms = float(np.sqrt(np.mean(arr * arr)))

    freq_hz: float | None = None
    if arr.size >= 2 and sample_rate > 0.0 and vpp > 0.0:
        midpoint = 0.5 * (vmin + vmax)
        centered = arr - midpoint
        rising_idx = np.flatnonzero((centered[:-1] < 0.0) & (centered[1:] >= 0.0))
        if rising_idx.size >= 2:
            denom = centered[rising_idx + 1] - centered[rising_idx]
            frac = np.where(denom != 0.0, -centered[rising_idx] / denom, 0.0)
            crossings = rising_idx.astype(np.float64) + frac
            avg_period_samples = (crossings[-1] - crossings[0]) / (crossings.size - 1)
            if avg_period_samples > 0.0:
                freq_hz = float(sample_rate / avg_period_samples)

    return {
        "vmin": vmin,
        "vmax": vmax,
        "vpp": vpp,
        "vmean": vmean,
        "vrms": vrms,
        "freq_hz": freq_hz,
    }


def save_capture_npz(filepath: str, waveform: dict[str, Any]) -> None:
    """Save a waveform dictionary to a compressed ``.npz`` archive."""
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)

    arrays: dict[str, np.ndarray] = {}
    meta: dict[str, Any] = {}
    for key, value in waveform.items():
        if isinstance(value, np.ndarray):
            arrays[key] = value
        else:
            meta[key] = value

    arrays["__meta_json__"] = np.array(json.dumps(meta))
    np.savez_compressed(path, **arrays)


def load_capture_npz(filepath: str) -> dict[str, Any]:
    """Load a waveform dictionary previously saved with ``save_capture_npz``."""
    result: dict[str, Any] = {}
    with np.load(filepath, allow_pickle=False) as archive:
        for key in archive.files:
            if key == "__meta_json__":
                meta = json.loads(str(archive[key].item()))
                if isinstance(meta, dict):
                    result.update(meta)
            else:
                result[key] = archive[key]
    return result


def export_capture_csv(filepath: str, waveform: dict[str, Any]) -> None:
    """Export 1D channel arrays from ``waveform`` to a CSV file."""
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)

    channels: dict[str, np.ndarray] = {
        key: np.asarray(val).ravel()
        for key, val in waveform.items()
        if isinstance(val, np.ndarray) and val.ndim == 1 and val.size > 0
    }
    if not channels:
        raise ValueError("Waveform contains no 1D channel arrays to export.")

    num_samples = max(arr.size for arr in channels.values())
    sample_rate = float(waveform.get("sample_rate", 1.0) or 1.0)
    dt = 1.0 / sample_rate if sample_rate > 0.0 else 1.0

    col_names = list(channels.keys())
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time_s", *col_names])
        for idx in range(num_samples):
            row: list[Any] = [f"{idx * dt:.9g}"]
            for name in col_names:
                arr = channels[name]
                row.append(f"{float(arr[idx]):.6g}" if idx < arr.size else "")
            writer.writerow(row)
