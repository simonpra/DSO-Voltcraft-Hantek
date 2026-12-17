"""Software waveform simulator backend mirroring IDSO1070 acquisition."""

from __future__ import annotations

import math
import threading
import time
from typing import Any

import numpy as np

from src.core.device.base import BaseDeviceBackend
from src.core.device.battery import BatteryTracker
from src.core.protocol.idso1070 import (
    DEFAULT_MEMORY_DEPTH,
    CaptureMode,
    resolve_capture_mode,
    timebase_info,
    vdiv_volts,
)
from src.utils.constants import DEFAULT_PARAMS


class SimulatorDeviceBackend(BaseDeviceBackend):
    """Generates realistic 2-channel waveforms at ~30 Hz without hardware."""

    DEVICE_NAME = "Simulator (IDSO1070 Virtual Scope)"

    def __init__(self, frame_rate_hz: float = 30.0, num_samples: int = DEFAULT_MEMORY_DEPTH) -> None:
        self._lock = threading.Lock()
        self._params: dict[str, Any] = DEFAULT_PARAMS.copy()
        self._frame_interval: float = 1.0 / max(1.0, float(frame_rate_hz))
        self._num_samples: int = int(num_samples)

        self._running_thread: bool = False
        self._thread: threading.Thread | None = None
        self._latest_waveform: dict[str, Any] | None = None
        self._rng = np.random.default_rng()
        self._free_run_phase: float = 0.0
        self._single_armed: bool = True
        self._battery_tracker = BatteryTracker(source_name="Simulator")

        self._roll_ch1: np.ndarray | None = None
        self._roll_ch2: np.ndarray | None = None
        self._roll_filled: int = 0
        self._roll_phase_s: float = 0.0
        self._roll_last_tick: float | None = None
        self._roll_key: tuple[Any, ...] | None = None

    def _reset_roll_state(self) -> None:
        self._roll_ch1 = None
        self._roll_ch2 = None
        self._roll_filled = 0
        self._roll_phase_s = 0.0
        self._roll_last_tick = None
        self._roll_key = None

    def get_device_names(self) -> list[str]:
        """Return the virtual simulator device identifier."""
        return [self.DEVICE_NAME]

    def start(self, device_id: str | int = 0) -> None:
        """Start the ~30 Hz background waveform generation loop."""
        self.stop()
        with self._lock:
            self._running_thread = True
            self._single_armed = True
            self._reset_roll_state()
            params = dict(self._params)
            self._battery_tracker.reset()
            self._battery_tracker.update(85)

        if params.get("running", True):
            initial = self._generate_waveform(params)
            if initial is not None:
                with self._lock:
                    self._latest_waveform = initial

        self._thread = threading.Thread(
            target=self._run_loop,
            name="IDSO1070-Simulator",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the simulator thread cleanly."""
        with self._lock:
            self._running_thread = False
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._lock:
            self._thread = None
            self._battery_tracker.reset()

    def configure(self, params: dict[str, Any]) -> None:
        """Update simulated scope settings."""
        if not params:
            return
        with self._lock:
            if params.get("trigger_mode") == "Single" or params.get("running") is True:
                self._single_armed = True
            self._params.update(params)

    def get_latest_waveform(self) -> dict[str, Any] | None:
        """Return the most recently generated waveform dictionary, or ``None``."""
        with self._lock:
            return self._latest_waveform

    def get_battery_info(self) -> dict[str, Any] | None:
        """Return simulated battery telemetry while the simulator is running."""
        with self._lock:
            return self._battery_tracker.get_info()

    def _run_loop(self) -> None:
        while True:
            loop_start = time.perf_counter()
            with self._lock:
                if not self._running_thread:
                    break
                params = dict(self._params)

            if params.get("running", True):
                waveform = self._generate_waveform(params)
                if waveform is not None:
                    with self._lock:
                        self._latest_waveform = waveform

            elapsed = time.perf_counter() - loop_start
            sleep_s = self._frame_interval - elapsed
            if sleep_s > 0.0:
                time.sleep(sleep_s)

    def _generate_waveform(self, params: dict[str, Any]) -> dict[str, Any] | None:
        timebase_label = str(params.get("timebase", "1ms/div"))
        timebase_s, sample_rate = timebase_info(timebase_label)
        vdiv_ch1 = vdiv_volts(str(params.get("ch1_vdiv", "1V")))
        vdiv_ch2 = vdiv_volts(str(params.get("ch2_vdiv", "1V")))

        ch1_enabled = bool(params.get("ch1_enabled", True))
        ch2_enabled = bool(params.get("ch2_enabled", True))
        ch1_coupling = str(params.get("ch1_coupling", "DC"))
        ch2_coupling = str(params.get("ch2_coupling", "DC"))

        trig_source = str(params.get("trigger_source", "CH1"))
        trig_mode = str(params.get("trigger_mode", "Auto"))
        trig_edge = str(params.get("trigger_edge", "Rising"))
        trig_level = float(params.get("trigger_level", 0.0))
        capture_label = str(params.get("capture_mode", "Auto"))

        is_roll = resolve_capture_mode(capture_label, timebase_s, trig_mode) == CaptureMode.ROLL
        if is_roll:
            return self._generate_roll_waveform(
                timebase_label=timebase_label,
                timebase_s=timebase_s,
                sample_rate=sample_rate,
                vdiv_ch1=vdiv_ch1,
                vdiv_ch2=vdiv_ch2,
                ch1_enabled=ch1_enabled,
                ch2_enabled=ch2_enabled,
                ch1_coupling=ch1_coupling,
                ch2_coupling=ch2_coupling,
                trig_mode=trig_mode,
                trig_level=trig_level,
            )

        self._reset_roll_state()

        # Check trigger condition against the active trigger channel's signal bounds.
        triggered, time_shift_s = self._compute_trigger_shift(
            trig_source=trig_source,
            trig_edge=trig_edge,
            trig_level=trig_level,
            ch1_coupling=ch1_coupling,
            ch2_coupling=ch2_coupling,
        )

        if not triggered:
            if trig_mode in ("Normal", "Single"):
                return None
            # Auto mode free-runs when trigger level is out of range.
            self._free_run_phase += 0.17e-3
            time_shift_s = self._free_run_phase
        elif trig_mode == "Single":
            with self._lock:
                if not self._single_armed:
                    return None
                self._single_armed = False

        n = self._num_samples
        # Place sample 0..n-1 with trigger crossing at center (n // 2).
        t = (np.arange(n, dtype=np.float64) - (n // 2)) / sample_rate + time_shift_s

        ch1_arr: np.ndarray | None = None
        if ch1_enabled:
            if ch1_coupling == "GND":
                ch1_arr = self._rng.normal(0.0, 0.002, size=n).astype(np.float64)
            else:
                # 1 kHz 3.3 Vpp square wave (-1.65 V to +1.65 V)
                sq = np.where(np.sin(2.0 * np.pi * 1000.0 * t) >= 0.0, 1.65, -1.65)
                ch1_arr = (sq + self._rng.normal(0.0, 0.005, size=n)).astype(np.float64)
                if ch1_coupling == "AC":
                    ch1_arr = ch1_arr - float(np.mean(ch1_arr))

        ch2_arr: np.ndarray | None = None
        if ch2_enabled:
            if ch2_coupling == "GND":
                ch2_arr = self._rng.normal(0.0, 0.002, size=n).astype(np.float64)
            else:
                # 2 kHz 2.0 Vpp sine wave (+/-1.0 V) with slight noise
                sine = 1.0 * np.sin(2.0 * np.pi * 2000.0 * t)
                ch2_arr = (sine + self._rng.normal(0.0, 0.015, size=n)).astype(np.float64)
                if ch2_coupling == "AC":
                    ch2_arr = ch2_arr - float(np.mean(ch2_arr))

        return {
            "ch1": ch1_arr,
            "ch2": ch2_arr,
            "sample_rate": float(sample_rate),
            "timebase_s": float(timebase_s),
            "vdiv_ch1": float(vdiv_ch1),
            "vdiv_ch2": float(vdiv_ch2),
            "trigger_level": float(trig_level),
            "timestamp": time.time(),
            "source": "Simulator",
            "capture_mode": "normal",
        }

    @staticmethod
    def _shift_append_float(buf: np.ndarray, chunk: np.ndarray) -> None:
        n_new = chunk.size
        cap = buf.size
        if n_new <= 0:
            return
        if n_new >= cap:
            buf[:] = chunk[-cap:]
            return
        buf[:-n_new] = buf[n_new:]
        buf[-n_new:] = chunk

    def _generate_roll_waveform(
        self,
        *,
        timebase_label: str,
        timebase_s: float,
        sample_rate: float,
        vdiv_ch1: float,
        vdiv_ch2: float,
        ch1_enabled: bool,
        ch2_enabled: bool,
        ch1_coupling: str,
        ch2_coupling: str,
        trig_mode: str,
        trig_level: float,
    ) -> dict[str, Any] | None:
        if not ch1_enabled and not ch2_enabled:
            return None

        if trig_mode == "Single":
            with self._lock:
                if not self._single_armed:
                    return None

        n = self._num_samples
        roll_key = (timebase_label, ch1_enabled, ch2_enabled, ch1_coupling, ch2_coupling)
        if roll_key != self._roll_key:
            self._roll_key = roll_key
            self._roll_filled = 0
            self._roll_phase_s = 0.0
            self._roll_last_tick = None
            self._roll_ch1 = np.zeros(n, dtype=np.float64) if ch1_enabled else None
            self._roll_ch2 = np.zeros(n, dtype=np.float64) if ch2_enabled else None

        now = time.perf_counter()
        if self._roll_last_tick is None:
            dt = self._frame_interval
        else:
            dt = max(1e-3, min(0.25, now - self._roll_last_tick))
        self._roll_last_tick = now

        n_new = max(1, min(n, int(round(dt * sample_rate))))
        t = self._roll_phase_s + (np.arange(n_new, dtype=np.float64) / sample_rate)
        self._roll_phase_s += n_new / sample_rate
        self._roll_filled = min(n, self._roll_filled + n_new)

        ch1_out: np.ndarray | None = None
        if ch1_enabled and self._roll_ch1 is not None:
            if ch1_coupling == "GND":
                chunk1 = self._rng.normal(0.0, 0.002, size=n_new).astype(np.float64)
            else:
                # Slow 2.0 Hz square wave avoids aliasing at <= 4 kSa/s slow timebases.
                sq = np.where(np.sin(2.0 * np.pi * 2.0 * t) >= 0.0, 1.65, -1.65)
                chunk1 = (sq + self._rng.normal(0.0, 0.005, size=n_new)).astype(np.float64)
            self._shift_append_float(self._roll_ch1, chunk1)
            ch1_out = self._roll_ch1.copy()
            if ch1_coupling == "AC" and self._roll_filled > 0:
                mean1 = float(np.mean(ch1_out[-self._roll_filled :]))
                ch1_out[-self._roll_filled :] -= mean1

        ch2_out: np.ndarray | None = None
        if ch2_enabled and self._roll_ch2 is not None:
            if ch2_coupling == "GND":
                chunk2 = self._rng.normal(0.0, 0.002, size=n_new).astype(np.float64)
            else:
                # Slow 0.5 Hz sine wave avoids aliasing at <= 4 kSa/s slow timebases.
                sine = 1.0 * np.sin(2.0 * np.pi * 0.5 * t)
                chunk2 = (sine + self._rng.normal(0.0, 0.015, size=n_new)).astype(np.float64)
            self._shift_append_float(self._roll_ch2, chunk2)
            ch2_out = self._roll_ch2.copy()
            if ch2_coupling == "AC" and self._roll_filled > 0:
                mean2 = float(np.mean(ch2_out[-self._roll_filled :]))
                ch2_out[-self._roll_filled :] -= mean2

        if trig_mode == "Single" and self._roll_filled >= n:
            with self._lock:
                self._single_armed = False

        return {
            "ch1": ch1_out,
            "ch2": ch2_out,
            "sample_rate": float(sample_rate),
            "timebase_s": float(timebase_s),
            "vdiv_ch1": float(vdiv_ch1),
            "vdiv_ch2": float(vdiv_ch2),
            "trigger_level": float(trig_level),
            "timestamp": time.time(),
            "source": "Simulator",
            "capture_mode": "roll",
            "roll_filled": int(self._roll_filled),
        }

    def _compute_trigger_shift(
        self,
        *,
        trig_source: str,
        trig_edge: str,
        trig_level: float,
        ch1_coupling: str,
        ch2_coupling: str,
    ) -> tuple[bool, float]:
        """Return ``(triggered, time_shift_s)`` for realistic edge locking."""
        jitter = float(self._rng.normal(0.0, 1e-6))
        if trig_source == "CH2":
            if ch2_coupling == "GND":
                return (abs(trig_level) <= 0.01), jitter
            if abs(trig_level) > 1.0:
                return False, 0.0
            theta = math.asin(trig_level)
            if trig_edge == "Falling":
                theta = math.pi - theta
            return True, (theta / (2.0 * math.pi * 2000.0)) + jitter

        # Default CH1 (or EXT) 1 kHz square wave in [-1.65, +1.65]
        if ch1_coupling == "GND":
            return (abs(trig_level) <= 0.01), jitter
        if not (-1.65 <= trig_level <= 1.65):
            return False, 0.0
        # Rising edge at t = 0, falling edge at t = 0.5 ms (half period of 1 kHz).
        edge_shift = 0.0 if trig_edge == "Rising" else 0.5e-3
        return True, edge_shift + jitter
