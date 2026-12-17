"""Automated waveform measurements plugin (Vpp, Vrms, Vmin, Vmax, Freq)."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk
from typing import Any

from src.core.plugin_base import SystemComponent
from src.gui.components import Frame, Label
from src.utils.functions import compute_measurements

_EMPTY_METRICS: dict[str, float | None] = {
    "vpp": None,
    "vrms": None,
    "vmin": None,
    "vmax": None,
    "freq_hz": None,
}


def _fmt_volts(val: float | None) -> str:
    if val is None:
        return "---"
    abs_v = abs(val)
    if abs_v >= 1.0 or abs_v == 0.0:
        return f"{val:.3f} V"
    return f"{val * 1e3:.1f} mV"


def _fmt_freq(val: float | None) -> str:
    if val is None or val <= 0.0:
        return "---"
    if val >= 1e6:
        return f"{val / 1e6:.3f} MHz"
    if val >= 1e3:
        return f"{val / 1e3:.3f} kHz"
    return f"{val:.2f} Hz"


class MeasurementsPlugin(SystemComponent):
    """Computes and displays CH1/CH2 voltage and frequency measurements."""

    def __init__(self) -> None:
        self.context: Any = None
        self._metrics: dict[str, dict[str, float | None]] = {
            "ch1": dict(_EMPTY_METRICS),
            "ch2": dict(_EMPTY_METRICS),
        }
        self._labels: dict[str, dict[str, Label]] = {}
        self._card: ttk.LabelFrame | None = None
        self._on_waveform_cb = self._handle_waveform_ready
        self._on_overlay_cb = self._handle_overlay_draw

    def on_load(self, context: Any) -> None:
        """Subscribe to ``WAVEFORM_READY`` and ``OVERLAY_DRAW``."""
        self.context = context
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.subscribe("WAVEFORM_READY", self._on_waveform_cb)
            bus.subscribe("OVERLAY_DRAW", self._on_overlay_cb)

    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Build the measurements sidebar card when ``zone == 'left_sidebar'``."""
        if zone != "left_sidebar":
            return None

        self._card = ttk.LabelFrame(parent_widget, text="Measurements", padding=6)
        for ch_key, title in (("ch1", "CH1"), ("ch2", "CH2")):
            sub = Frame(self._card)
            sub.pack(fill="x", pady=(0, 4))
            Label(sub, text=title, font=("TkDefaultFont", 9, "bold")).pack(anchor="w")

            self._labels[ch_key] = {}
            for metric_key, metric_label in (
                ("vpp", "Vpp"),
                ("vrms", "Vrms"),
                ("vmin", "Vmin"),
                ("vmax", "Vmax"),
                ("freq_hz", "Freq"),
            ):
                row = Frame(sub)
                row.pack(fill="x")
                Label(row, text=f"{metric_label}:", width=6).pack(side="left")
                val_lbl = Label(row, text="---", anchor="e")
                val_lbl.pack(side="right")
                self._labels[ch_key][metric_key] = val_lbl

        return self._card

    def on_unload(self, context: Any) -> None:
        """Unsubscribe from event bus topics."""
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.unsubscribe("WAVEFORM_READY", self._on_waveform_cb)
            bus.unsubscribe("OVERLAY_DRAW", self._on_overlay_cb)

    def get_metrics(self) -> dict[str, dict[str, float | None]]:
        """Return the most recently computed CH1/CH2 measurement dictionaries."""
        return {ch: dict(vals) for ch, vals in self._metrics.items()}

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _handle_waveform_ready(self, waveform: dict[str, Any] | None) -> None:
        if not isinstance(waveform, dict):
            return

        sample_rate = float(waveform.get("sample_rate", 0.0) or 0.0)
        for ch_key in ("ch1", "ch2"):
            samples = waveform.get(ch_key)
            if samples is not None:
                self._metrics[ch_key] = compute_measurements(samples, sample_rate)
            else:
                self._metrics[ch_key] = dict(_EMPTY_METRICS)

        if self._card is None:
            return
        if threading.current_thread() is threading.main_thread():
            self._refresh_sidebar()
        else:
            self._card.after(0, self._refresh_sidebar)

    def _refresh_sidebar(self) -> None:
        for ch_key, metric_labels in self._labels.items():
            vals = self._metrics[ch_key]
            for metric_key, lbl in metric_labels.items():
                text = _fmt_freq(vals.get(metric_key)) if metric_key == "freq_hz" else _fmt_volts(vals.get(metric_key))
                lbl.configure(text=text)

    def _handle_overlay_draw(self, payload: Any) -> None:
        """Draw a compact measurement HUD at the bottom-left of the scope canvas."""
        if not isinstance(payload, dict):
            return
        canvas = payload.get("canvas")
        height = payload.get("height")
        if canvas is None or height is None:
            return

        lines: list[tuple[str, str]] = []
        for ch_key, label, color in (
            ("ch1", "CH1", "#FFD700"),
            ("ch2", "CH2", "#00E5FF"),
        ):
            m = self._metrics[ch_key]
            if m["vpp"] is not None:
                lines.append(
                    (
                        f"{label}  Vpp:{_fmt_volts(m['vpp'])}  Vrms:{_fmt_volts(m['vrms'])}  "
                        f"Min:{_fmt_volts(m['vmin'])}  Max:{_fmt_volts(m['vmax'])}  "
                        f"f:{_fmt_freq(m['freq_hz'])}",
                        color,
                    )
                )

        if not lines:
            return

        canvas.delete("measurements_hud")
        y_start = max(int(height) - 14 * len(lines) - 8, 24)
        for idx, (text, color) in enumerate(lines):
            canvas.create_text(
                12,
                y_start + idx * 14,
                anchor="nw",
                text=text,
                fill=color,
                font=("Menlo", 9),
                tags="measurements_hud",
            )
