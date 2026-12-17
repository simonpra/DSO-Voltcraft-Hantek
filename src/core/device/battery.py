"""Battery telemetry tracking, Li-ion voltage estimation, and charging inference.

The Hantek iDSO1070 / iDSO1070A firmware (``57 03 00 00``) returns a single
uint8 percentage (``0..100``) in payload byte 0 without a raw voltage field or
hardware charging flag. This module smooths +/-1% ADC jitter, estimates the
single 18650 Li-ion cell voltage from a standard discharge curve, and infers
charging state from transport power (USB 5V) or sustained rising level trends.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

# Approximate open-circuit / light-load single 18650 Li-ion curve: (pct, volts).
_LIION_CURVE: tuple[tuple[float, float], ...] = (
    (0.0, 3.20),
    (10.0, 3.55),
    (20.0, 3.68),
    (40.0, 3.76),
    (60.0, 3.84),
    (80.0, 3.98),
    (95.0, 4.13),
    (100.0, 4.20),
)


def estimate_liion_voltage(percent: float) -> float:
    """Estimate single-cell 18650 Li-ion voltage (V) from a ``0..100`` percentage."""
    pct = max(0.0, min(100.0, float(percent)))
    for i in range(len(_LIION_CURVE) - 1):
        p0, v0 = _LIION_CURVE[i]
        p1, v1 = _LIION_CURVE[i + 1]
        if p0 <= pct <= p1:
            t = (pct - p0) / (p1 - p0) if p1 > p0 else 0.0
            return round(v0 + t * (v1 - v0), 2)
    return _LIION_CURVE[-1][1]


class BatteryTracker:
    """Tracks live battery samples to smooth jitter and infer charging / ETA."""

    def __init__(self, source_name: str = "Unknown", max_samples: int = 60) -> None:
        self._source_name = source_name
        self._samples: deque[tuple[float, int]] = deque(maxlen=max(5, int(max_samples)))
        self._last_raw: int | None = None
        self._last_updated: float | None = None

    def reset(self) -> None:
        """Clear accumulated battery history."""
        self._samples.clear()
        self._last_raw = None
        self._last_updated = None

    def update(self, raw_level: int, timestamp: float | None = None) -> dict[str, Any]:
        """Record a new ``0..100`` battery reading and return the telemetry dict."""
        clamped = max(0, min(100, int(raw_level)))
        now = float(time.time() if timestamp is None else timestamp)
        self._last_raw = clamped
        self._last_updated = now
        self._samples.append((now, clamped))
        return self.get_info() or {}

    def _smoothed_level(self) -> int:
        assert self._last_raw is not None
        if len(self._samples) < 3:
            return self._last_raw
        recent = sorted(val for _, val in list(self._samples)[-3:])
        return recent[1]  # median of last 3 samples suppresses +/-1% TX ripple

    def _compute_slope_pct_per_hr(self) -> float | None:
        """Compute least-squares slope (%/hr) when enough time has elapsed."""
        if len(self._samples) < 4:
            return None
        t0 = self._samples[0][0]
        dt_total = self._samples[-1][0] - t0
        if dt_total < 45.0:
            return None

        xs = [t - t0 for t, _ in self._samples]
        ys = [float(v) for _, v in self._samples]
        n = float(len(xs))
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        denom = sum((x - mean_x) ** 2 for x in xs)
        if denom <= 1e-9:
            return None
        slope_per_s = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom
        return slope_per_s * 3600.0

    def get_info(self) -> dict[str, Any] | None:
        """Return the latest battery telemetry dictionary, or ``None`` if no reading yet."""
        if self._last_raw is None or self._last_updated is None:
            return None

        level = self._smoothed_level()
        slope_hr = self._compute_slope_pct_per_hr()
        src_lower = self._source_name.strip().lower()

        is_charging = False
        if src_lower == "usb":
            if level >= 100:
                status = "usb_full"
            else:
                status = "usb_charging"
                is_charging = True
        elif src_lower == "simulator":
            status = "simulated"
        else:
            # WiFi / battery-powered: infer charging only on a clear rising trend
            # (e.g., external 5V USB wall charger attached while streaming over WiFi).
            net_rise = level - self._samples[0][1]
            if (slope_hr is not None and slope_hr >= 3.0 and net_rise >= 2) or net_rise >= 3:
                status = "charging"
                is_charging = True
            elif level >= 100:
                status = "full"
            else:
                status = "discharging"

        eta_minutes: float | None = None
        if status == "discharging" and slope_hr is not None and slope_hr <= -2.0:
            eta_minutes = max(0.0, (float(level) / abs(slope_hr)) * 60.0)

        return {
            "level": int(level),
            "raw_level": int(self._last_raw),
            "voltage_est": estimate_liion_voltage(level),
            "source": self._source_name,
            "status": status,
            "is_charging": is_charging,
            "trend_pct_per_hr": round(slope_hr, 1) if slope_hr is not None else None,
            "eta_minutes": round(eta_minutes, 0) if eta_minutes is not None else None,
            "updated_at": self._last_updated,
        }
