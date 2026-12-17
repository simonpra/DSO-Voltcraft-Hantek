"""Trace smoothing and CRT luminescent phosphor plugin for CH1 / CH2."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

import numpy as np

from plugins.trace_smoothing.algorithms import (
    ALGORITHM_OPTIONS,
    SPATIAL_ALGORITHMS,
    ChannelEMAFilter,
    apply_spatial_smoothing,
    normalize_window,
)
from plugins.trace_smoothing.phosphor import (
    PHOSPHOR_PALETTES,
    PhosphorFrame,
    PhosphorHistory,
    draw_phosphor_channel,
)
from src.core.plugin_base import SystemComponent
from src.gui.components import Button, Checkbox, Combobox, Frame, Label, LabelSlider
from src.utils.constants import DEFAULT_PARAMS, VOLT_DIVS

_ALGO_LABEL_TO_KEY: dict[str, str] = {label: key for key, label in ALGORITHM_OPTIONS}
_ALGO_KEY_TO_LABEL: dict[str, str] = {key: label for key, label in ALGORITHM_OPTIONS}

_PALETTE_OPTIONS: list[tuple[str, str]] = [
    (key, str(cfg["label"])) for key, cfg in PHOSPHOR_PALETTES.items()
]
_PALETTE_LABEL_TO_KEY: dict[str, str] = {label: key for key, label in _PALETTE_OPTIONS}
_PALETTE_KEY_TO_LABEL: dict[str, str] = {key: label for key, label in _PALETTE_OPTIONS}

_VDIV_MAP: dict[str, float] = {label: volts for label, volts in VOLT_DIVS}


class TraceSmoothingPlugin(SystemComponent):
    """Smooths CH1/CH2 traces and optionally renders CRT luminescent phosphor trails."""

    def __init__(self) -> None:
        self.context: Any = None

        # Channel targets
        self.ch1_enabled: bool = True
        self.ch2_enabled: bool = True

        # Signal smoothing configuration
        self.smooth_enabled: bool = False
        self.algorithm: str = "gaussian"
        self.window_size: int = 9
        self.ema_smoothing: float = 0.70

        # Independent CRT phosphor configuration
        self.phosphor_enabled: bool = False
        self.phosphor_persistence: int = 10
        self.phosphor_glow: float = 0.80
        self.phosphor_palette: str = "channel"

        self._ema_filter = ChannelEMAFilter()
        self._phosphor_history = PhosphorHistory()
        self._last_params_snapshot: dict[str, Any] = {}

        # Bound callbacks for clean subscribe/unsubscribe
        self._on_pipeline_cb = self.process_waveform
        self._on_overlay_cb = self._handle_overlay_draw
        self._on_params_cb = self._handle_params_changed
        self._on_transport_cb = self._handle_transport_changed

        # Tk UI references
        self._card: ttk.LabelFrame | None = None
        self._spatial_frame: Frame | None = None
        self._ema_frame: Frame | None = None
        self._phosphor_frame: Frame | None = None

        self._ch1_var: tk.BooleanVar | None = None
        self._ch2_var: tk.BooleanVar | None = None
        self._smooth_var: tk.BooleanVar | None = None
        self._algo_var: tk.StringVar | None = None
        self._window_var: tk.DoubleVar | None = None
        self._window_slider: LabelSlider | None = None
        self._ema_var: tk.DoubleVar | None = None
        self._ema_slider: LabelSlider | None = None

        self._phosphor_var: tk.BooleanVar | None = None
        self._persist_var: tk.DoubleVar | None = None
        self._persist_slider: LabelSlider | None = None
        self._glow_var: tk.DoubleVar | None = None
        self._glow_slider: LabelSlider | None = None
        self._palette_var: tk.StringVar | None = None

    # ------------------------------------------------------------------
    # SystemComponent lifecycle
    # ------------------------------------------------------------------

    def on_load(self, context: Any) -> None:
        """Subscribe to waveform pipeline, overlay draw, and state change events."""
        self.context = context
        self._last_params_snapshot = dict(self._get_params())
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.subscribe("RAW_WAVEFORM_PIPELINE", self._on_pipeline_cb)
            bus.subscribe("OVERLAY_DRAW", self._on_overlay_cb)
            bus.subscribe("PARAMS_CHANGED", self._on_params_cb)
            bus.subscribe("TRANSPORT_MODE_CHANGED", self._on_transport_cb)

    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Build the Trace Smoothing sidebar card when ``zone == 'left_sidebar'``."""
        if zone != "left_sidebar":
            return None

        self._card = ttk.LabelFrame(parent_widget, text="Trace Smoothing", padding=6)

        # Row 1: Channel selection
        ch_row = Frame(self._card)
        ch_row.pack(fill="x", pady=(0, 4))
        Label(ch_row, text="Apply to:").pack(side="left", padx=(0, 6))

        self._ch1_var = tk.BooleanVar(value=self.ch1_enabled)
        self._ch2_var = tk.BooleanVar(value=self.ch2_enabled)
        Checkbox(
            ch_row,
            text="CH1",
            variable=self._ch1_var,
            command=self._sync_from_ui,
        ).pack(side="left", padx=(0, 8))
        Checkbox(
            ch_row,
            text="CH2",
            variable=self._ch2_var,
            command=self._sync_from_ui,
        ).pack(side="left")

        # Row 2: Smoothing toggle + Algorithm dropdown
        algo_row = Frame(self._card)
        algo_row.pack(fill="x", pady=(0, 4))

        self._smooth_var = tk.BooleanVar(value=self.smooth_enabled)
        Checkbox(
            algo_row,
            text="Smooth",
            variable=self._smooth_var,
            command=self._sync_from_ui,
        ).pack(side="left", padx=(0, 6))

        self._algo_var = tk.StringVar(
            value=_ALGO_KEY_TO_LABEL.get(self.algorithm, "Gaussian")
        )
        algo_combo = Combobox(
            algo_row,
            textvariable=self._algo_var,
            values=[label for _, label in ALGORITHM_OPTIONS],
            state="readonly",
        )
        algo_combo.pack(side="right", fill="x", expand=True)
        algo_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_algorithm_changed())

        # Fixed slot keeps contextual smoothing controls above the CRT separator
        algo_params_slot = Frame(self._card)
        algo_params_slot.pack(fill="x")

        # Contextual spatial smoothing parameters
        self._spatial_frame = Frame(algo_params_slot)
        self._window_var = tk.DoubleVar(value=float(self.window_size))
        self._window_slider = LabelSlider(
            self._spatial_frame,
            text="Window:",
            from_=3.0,
            to=51.0,
            variable=self._window_var,
            command=self._on_window_slide,
            fmt="{:.0f} pts",
        )
        self._window_slider.pack(fill="x", pady=(0, 4))

        # Contextual EMA smoothing parameters
        self._ema_frame = Frame(algo_params_slot)
        self._ema_var = tk.DoubleVar(value=float(self.ema_smoothing))
        self._ema_slider = LabelSlider(
            self._ema_frame,
            text="Smoothing:",
            from_=0.10,
            to=0.95,
            variable=self._ema_var,
            command=self._on_ema_slide,
            fmt="{:.2f}",
        )
        self._ema_slider.pack(fill="x", pady=(0, 4))
        Button(
            self._ema_frame,
            text="Reset Avg",
            command=self._on_reset_ema,
        ).pack(fill="x", pady=(0, 4))

        ttk.Separator(self._card, orient="horizontal").pack(fill="x", pady=(2, 4))

        # Independent CRT Phosphor toggle + contextual settings
        self._phosphor_var = tk.BooleanVar(value=self.phosphor_enabled)
        Checkbox(
            self._card,
            text="CRT Phosphor (Luminescent)",
            variable=self._phosphor_var,
            command=self._on_phosphor_toggled,
        ).pack(anchor="w", pady=(0, 4))

        self._phosphor_frame = Frame(self._card)
        self._persist_var = tk.DoubleVar(value=float(self.phosphor_persistence))
        self._persist_slider = LabelSlider(
            self._phosphor_frame,
            text="Persistence:",
            from_=2.0,
            to=24.0,
            variable=self._persist_var,
            command=self._on_persist_slide,
            fmt="{:.0f} frames",
        )
        self._persist_slider.pack(fill="x", pady=(0, 4))

        self._glow_var = tk.DoubleVar(value=float(self.phosphor_glow))
        self._glow_slider = LabelSlider(
            self._phosphor_frame,
            text="Glow:",
            from_=0.30,
            to=1.00,
            variable=self._glow_var,
            command=self._on_glow_slide,
            fmt="{:.2f}",
        )
        self._glow_slider.pack(fill="x", pady=(0, 4))

        pal_row = Frame(self._phosphor_frame)
        pal_row.pack(fill="x", pady=(0, 4))
        Label(pal_row, text="Palette:").pack(side="left", padx=(0, 6))
        self._palette_var = tk.StringVar(
            value=_PALETTE_KEY_TO_LABEL.get(self.phosphor_palette, "Channel Colors")
        )
        pal_combo = Combobox(
            pal_row,
            textvariable=self._palette_var,
            values=[label for _, label in _PALETTE_OPTIONS],
            state="readonly",
        )
        pal_combo.pack(side="right", fill="x", expand=True)
        pal_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_from_ui())

        Button(
            self._phosphor_frame,
            text="Clear Trails",
            command=self._on_clear_trails,
        ).pack(fill="x")

        self._update_contextual_panels()
        return self._card

    def on_unload(self, context: Any) -> None:
        """Unsubscribe from all events and release buffered frame history."""
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.unsubscribe("RAW_WAVEFORM_PIPELINE", self._on_pipeline_cb)
            bus.unsubscribe("OVERLAY_DRAW", self._on_overlay_cb)
            bus.unsubscribe("PARAMS_CHANGED", self._on_params_cb)
            bus.unsubscribe("TRANSPORT_MODE_CHANGED", self._on_transport_cb)
        self.reset_history()

    # ------------------------------------------------------------------
    # Public programmatic API
    # ------------------------------------------------------------------

    def configure(self, **kwargs: Any) -> None:
        """Update plugin options programmatically and sync UI variables if mounted."""
        if "ch1_enabled" in kwargs:
            self.ch1_enabled = bool(kwargs["ch1_enabled"])
        if "ch2_enabled" in kwargs:
            self.ch2_enabled = bool(kwargs["ch2_enabled"])
        if "smooth_enabled" in kwargs:
            self.smooth_enabled = bool(kwargs["smooth_enabled"])
        if "algorithm" in kwargs:
            algo = str(kwargs["algorithm"])
            if algo not in _ALGO_KEY_TO_LABEL:
                raise ValueError(f"Unsupported smoothing algorithm: {algo!r}")
            self.algorithm = algo
        if "window_size" in kwargs:
            self.window_size = max(3, normalize_window(int(kwargs["window_size"]), 51))
        if "ema_smoothing" in kwargs:
            self.ema_smoothing = float(np.clip(float(kwargs["ema_smoothing"]), 0.10, 0.95))
        if "phosphor_enabled" in kwargs:
            self.phosphor_enabled = bool(kwargs["phosphor_enabled"])
        if "phosphor_persistence" in kwargs:
            self.phosphor_persistence = max(2, min(24, int(kwargs["phosphor_persistence"])))
        if "phosphor_glow" in kwargs:
            self.phosphor_glow = float(np.clip(float(kwargs["phosphor_glow"]), 0.30, 1.00))
        if "phosphor_palette" in kwargs:
            palette = str(kwargs["phosphor_palette"])
            if palette not in PHOSPHOR_PALETTES:
                raise ValueError(f"Unsupported phosphor palette: {palette!r}")
            self.phosphor_palette = palette

        self._sync_to_ui()

    def reset_history(self, ch_key: str | None = None) -> None:
        """Clear EMA accumulators and CRT phosphor trails."""
        self._ema_filter.reset(ch_key)
        self._phosphor_history.reset(ch_key)

    def process_waveform(
        self, waveform: dict[str, Any] | None, _raw: Any = None
    ) -> dict[str, Any] | None:
        """Pipeline stage on ``RAW_WAVEFORM_PIPELINE``.

        Returns a shallow copy with newly allocated smoothed channel arrays so
        caller/frozen waveform data is never mutated in place.
        """
        if not isinstance(waveform, dict):
            return waveform

        active_channels = [
            ch
            for ch, enabled in (("ch1", self.ch1_enabled), ("ch2", self.ch2_enabled))
            if enabled
        ]
        if not active_channels or (not self.smooth_enabled and not self.phosphor_enabled):
            return waveform

        is_roll = waveform.get("capture_mode") == "roll"
        apply_smooth = self.smooth_enabled and not (is_roll and self.algorithm == "ema")
        out = dict(waveform) if apply_smooth else waveform
        params = self._get_params()
        timestamp = waveform.get("timestamp")
        timebase_s = waveform.get("timebase_s")

        for ch_key in active_channels:
            samples = waveform.get(ch_key)
            if samples is None:
                continue

            processed_arr: np.ndarray
            if apply_smooth:
                if self.algorithm == "ema":
                    alpha = max(0.05, min(1.0, 1.0 - self.ema_smoothing))
                    meta = (
                        timebase_s,
                        waveform.get(f"vdiv_{ch_key}"),
                        params.get(f"{ch_key}_coupling"),
                    )
                    processed_arr = self._ema_filter.update(
                        ch_key,
                        samples,
                        alpha=alpha,
                        timestamp=timestamp,
                        meta=meta,
                    )
                else:
                    processed_arr = apply_spatial_smoothing(
                        self.algorithm, samples, self.window_size
                    )
                out[ch_key] = processed_arr
            else:
                processed_arr = np.asarray(samples, dtype=np.float64).ravel()

            if self.phosphor_enabled and not is_roll:
                vdiv = self._resolve_vdiv(waveform, params, ch_key)
                offset = float(params.get(f"{ch_key}_offset", 0.0))
                self._phosphor_history.record(
                    ch_key,
                    processed_arr,
                    vdiv=vdiv,
                    offset=offset,
                    timestamp=timestamp,
                    meta=(timebase_s, int(processed_arr.size)),
                )

        return out

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _handle_overlay_draw(self, payload: Any) -> None:
        """Render CRT phosphor beam & trails over ``graticule`` when enabled."""
        if not self.phosphor_enabled or not isinstance(payload, dict):
            return
        canvas = payload.get("canvas")
        if canvas is None:
            return

        width = max(int(payload.get("width", 640)), 1)
        height = max(int(payload.get("height", 400)), 1)
        waveform = payload.get("waveform")
        params = self._get_params()
        is_roll = isinstance(waveform, dict) and waveform.get("capture_mode") == "roll"
        roll_filled = (
            int(waveform["roll_filled"])
            if (is_roll and isinstance(waveform, dict) and waveform.get("roll_filled") is not None)
            else None
        )

        canvas.delete("phosphor_overlay")

        for ch_key, plugin_enabled in (
            ("ch1", self.ch1_enabled),
            ("ch2", self.ch2_enabled),
        ):
            if not plugin_enabled or not params.get(f"{ch_key}_enabled", True):
                continue

            frames = self._phosphor_history.get_frames(ch_key, self.phosphor_persistence)
            vdiv = self._resolve_vdiv(waveform, params, ch_key)
            offset = float(params.get(f"{ch_key}_offset", 0.0))

            active_frame: PhosphorFrame | None = None
            trail_frames: list[PhosphorFrame] = []

            if isinstance(waveform, dict) and waveform.get(ch_key) is not None:
                wf_ts = waveform.get("timestamp")
                active_frame = PhosphorFrame(
                    samples=np.asarray(waveform[ch_key], dtype=np.float64).ravel(),
                    vdiv=vdiv,
                    offset=offset,
                    timestamp=wf_ts,
                )
                if frames and wf_ts is not None and frames[-1].timestamp == wf_ts:
                    trail_frames = frames[:-1]
                else:
                    limit = max(0, self.phosphor_persistence - 1)
                    trail_frames = frames[-limit:] if limit > 0 else []
            elif frames:
                active_frame = frames[-1]
                trail_frames = frames[:-1]

            if active_frame is None:
                continue

            if is_roll:
                trail_frames = []

            draw_phosphor_channel(
                canvas=canvas,
                ch_key=ch_key,
                active_frame=active_frame,
                trail_frames=trail_frames,
                width=width,
                height=height,
                palette_key=self.phosphor_palette,
                persistence_frames=self.phosphor_persistence,
                glow_intensity=self.phosphor_glow,
                roll_filled=roll_filled,
            )

        if canvas.find_withtag("phosphor_overlay"):
            if canvas.find_withtag("graticule"):
                canvas.tag_raise("phosphor_overlay", "graticule")
            if canvas.find_withtag("trigger_marker"):
                canvas.tag_lower("phosphor_overlay", "trigger_marker")
            elif canvas.find_withtag("hud"):
                canvas.tag_lower("phosphor_overlay", "hud")

    def _handle_params_changed(self, params: Any) -> None:
        if not isinstance(params, dict):
            return
        prev = self._last_params_snapshot
        if (
            prev.get("timebase") != params.get("timebase")
            or prev.get("capture_mode") != params.get("capture_mode")
        ):
            self.reset_history()
        else:
            for ch_key in ("ch1", "ch2"):
                if (
                    prev.get(f"{ch_key}_vdiv") != params.get(f"{ch_key}_vdiv")
                    or prev.get(f"{ch_key}_coupling") != params.get(f"{ch_key}_coupling")
                ):
                    self._ema_filter.reset(ch_key)
        self._last_params_snapshot = dict(params)

    def _handle_transport_changed(self, _mode: Any = None) -> None:
        self.reset_history()

    # ------------------------------------------------------------------
    # UI helpers & callbacks
    # ------------------------------------------------------------------

    def _get_params(self) -> dict[str, Any]:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict) and isinstance(state.get("params"), dict):
            return state["params"]
        return dict(DEFAULT_PARAMS)

    @staticmethod
    def _resolve_vdiv(
        waveform: dict[str, Any] | None, params: dict[str, Any], ch_key: str
    ) -> float:
        if isinstance(waveform, dict) and waveform.get(f"vdiv_{ch_key}"):
            return float(waveform[f"vdiv_{ch_key}"])
        return float(_VDIV_MAP.get(str(params.get(f"{ch_key}_vdiv", "1V")), 1.0))

    def _sync_from_ui(self) -> None:
        if self._ch1_var is not None:
            self.ch1_enabled = bool(self._ch1_var.get())
        if self._ch2_var is not None:
            self.ch2_enabled = bool(self._ch2_var.get())
        if self._smooth_var is not None:
            self.smooth_enabled = bool(self._smooth_var.get())
        if self._algo_var is not None:
            self.algorithm = _ALGO_LABEL_TO_KEY.get(self._algo_var.get(), self.algorithm)
        if self._phosphor_var is not None:
            self.phosphor_enabled = bool(self._phosphor_var.get())
        if self._palette_var is not None:
            self.phosphor_palette = _PALETTE_LABEL_TO_KEY.get(
                self._palette_var.get(), self.phosphor_palette
            )

    def _sync_to_ui(self) -> None:
        if self._ch1_var is not None:
            self._ch1_var.set(self.ch1_enabled)
        if self._ch2_var is not None:
            self._ch2_var.set(self.ch2_enabled)
        if self._smooth_var is not None:
            self._smooth_var.set(self.smooth_enabled)
        if self._algo_var is not None:
            self._algo_var.set(_ALGO_KEY_TO_LABEL.get(self.algorithm, "Gaussian"))
        if self._window_slider is not None:
            self._window_slider.set(float(self.window_size))
        if self._ema_slider is not None:
            self._ema_slider.set(float(self.ema_smoothing))
        if self._phosphor_var is not None:
            self._phosphor_var.set(self.phosphor_enabled)
        if self._persist_slider is not None:
            self._persist_slider.set(float(self.phosphor_persistence))
        if self._glow_slider is not None:
            self._glow_slider.set(float(self.phosphor_glow))
        if self._palette_var is not None:
            self._palette_var.set(
                _PALETTE_KEY_TO_LABEL.get(self.phosphor_palette, "Channel Colors")
            )
        self._update_contextual_panels()

    def _update_contextual_panels(self) -> None:
        if self._spatial_frame is not None:
            if self.algorithm in SPATIAL_ALGORITHMS:
                if not self._spatial_frame.winfo_manager():
                    self._spatial_frame.pack(fill="x")
            else:
                if self._spatial_frame.winfo_manager():
                    self._spatial_frame.pack_forget()

        if self._ema_frame is not None:
            if self.algorithm == "ema":
                if not self._ema_frame.winfo_manager():
                    self._ema_frame.pack(fill="x")
            else:
                if self._ema_frame.winfo_manager():
                    self._ema_frame.pack_forget()

        if self._phosphor_frame is not None:
            if self.phosphor_enabled:
                if not self._phosphor_frame.winfo_manager():
                    self._phosphor_frame.pack(fill="x", pady=(2, 0))
            else:
                if self._phosphor_frame.winfo_manager():
                    self._phosphor_frame.pack_forget()

    def _on_algorithm_changed(self) -> None:
        self._sync_from_ui()
        self._ema_filter.reset()
        self._update_contextual_panels()

    def _on_window_slide(self, raw_val: float) -> None:
        odd_val = max(3, normalize_window(int(round(raw_val)), 51))
        self.window_size = odd_val
        if self._window_slider is not None and self._window_var is not None:
            if int(round(self._window_var.get())) != odd_val:
                self._window_slider.set(float(odd_val))

    def _on_ema_slide(self, raw_val: float) -> None:
        self.ema_smoothing = float(np.clip(raw_val, 0.10, 0.95))

    def _on_reset_ema(self) -> None:
        self._ema_filter.reset()

    def _on_phosphor_toggled(self) -> None:
        self._sync_from_ui()
        if not self.phosphor_enabled:
            self._phosphor_history.reset()
        self._update_contextual_panels()

    def _on_persist_slide(self, raw_val: float) -> None:
        self.phosphor_persistence = max(2, min(24, int(round(raw_val))))

    def _on_glow_slide(self, raw_val: float) -> None:
        self.phosphor_glow = float(np.clip(raw_val, 0.30, 1.00))

    def _on_clear_trails(self) -> None:
        self._phosphor_history.reset()


PluginClass = TraceSmoothingPlugin
