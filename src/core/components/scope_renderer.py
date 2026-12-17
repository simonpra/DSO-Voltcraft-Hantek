"""High-speed dark-themed Tkinter oscilloscope canvas component."""

from __future__ import annotations

import threading
import tkinter as tk
from typing import Any

import numpy as np

from src.core.plugin_base import SystemComponent
from src.core.protocol.idso1070 import CaptureMode, resolve_capture_mode
from src.utils.constants import DEFAULT_PARAMS, TIMEBASES, VOLT_DIVS

BG_COLOR = "#0B0F14"
GRID_COLOR = "#1E2A38"
CROSSHAIR_COLOR = "#34495E"
CH1_COLOR = "#FFD700"
CH2_COLOR = "#00E5FF"
TRIGGER_COLOR = "#FF6B6B"
HUD_COLOR = "#E6EDF3"
BAT_GOOD_COLOR = "#2ECC71"
BAT_WARN_COLOR = "#F39C12"
BAT_CRIT_COLOR = "#FF5252"
BAT_CHARGE_COLOR = "#38BDF8"
BAT_BORDER_COLOR = "#9FB1C1"
ROLL_BADGE_BG = "#0F2933"
ROLL_BADGE_FG = "#38BDF8"

COLS = 10
ROWS = 8

_TIMEBASE_MAP: dict[str, float] = {label: sec for label, sec, _ in TIMEBASES}
_VDIV_MAP: dict[str, float] = {label: volts for label, volts in VOLT_DIVS}


def _format_si(value: float, unit: str) -> str:
    """Format a positive engineering quantity with SI prefix."""
    abs_v = abs(value)
    if abs_v >= 1.0:
        return f"{value:.3g}{unit}"
    if abs_v >= 1e-3:
        return f"{value * 1e3:.3g}m{unit}"
    if abs_v >= 1e-6:
        return f"{value * 1e6:.3g}u{unit}"
    return f"{value * 1e9:.3g}n{unit}"


class ScopeRendererComponent(SystemComponent):
    """Oscilloscope graticule and trace renderer mounted in ``main_content``."""

    def __init__(self) -> None:
        self.context: Any = None
        self.canvas: tk.Canvas | None = None
        self._last_waveform: dict[str, Any] | None = None
        self._battery_info: dict[str, Any] | None = None
        self._on_waveform_cb = self._handle_waveform_ready
        self._on_overlay_cb = self._handle_overlay_draw
        self._on_params_cb = self._handle_params_changed
        self._on_battery_cb = self._handle_battery_updated

    def on_load(self, context: Any) -> None:
        """Subscribe to ``WAVEFORM_READY``, ``OVERLAY_DRAW``, ``PARAMS_CHANGED``, and ``BATTERY_UPDATED``."""
        self.context = context
        state = getattr(context, "state", None)
        if isinstance(state, dict) and isinstance(state.get("battery"), dict):
            self._battery_info = dict(state["battery"])
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.subscribe("WAVEFORM_READY", self._on_waveform_cb)
            bus.subscribe("OVERLAY_DRAW", self._on_overlay_cb)
            bus.subscribe("PARAMS_CHANGED", self._on_params_cb)
            bus.subscribe("BATTERY_UPDATED", self._on_battery_cb)

    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Create the oscilloscope ``tk.Canvas`` when ``zone == 'main_content'``."""
        if zone != "main_content":
            return None

        self.canvas = tk.Canvas(
            parent_widget,
            bg=BG_COLOR,
            highlightthickness=0,
            borderwidth=0,
        )
        self.canvas.bind("<Configure>", self._on_resize)
        self.render(None)
        return self.canvas

    def on_unload(self, context: Any) -> None:
        """Unsubscribe from all event bus topics."""
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.unsubscribe("WAVEFORM_READY", self._on_waveform_cb)
            bus.unsubscribe("OVERLAY_DRAW", self._on_overlay_cb)
            bus.unsubscribe("PARAMS_CHANGED", self._on_params_cb)
            bus.unsubscribe("BATTERY_UPDATED", self._on_battery_cb)

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _handle_waveform_ready(self, waveform: dict[str, Any] | None) -> None:
        if not isinstance(waveform, dict):
            return
        self._last_waveform = waveform
        if self.canvas is None:
            return
        if threading.current_thread() is threading.main_thread():
            self.render(waveform)
        else:
            self.canvas.after(0, lambda wf=waveform: self.render(wf))

    def _handle_params_changed(self, _params: Any) -> None:
        if self.canvas is None:
            return
        wf = self._get_display_waveform()
        if threading.current_thread() is threading.main_thread():
            self.render(wf)
        else:
            self.canvas.after(0, lambda: self.render(wf))

    def _handle_battery_updated(self, battery: dict[str, Any] | None) -> None:
        self._battery_info = dict(battery) if isinstance(battery, dict) else None
        if self.canvas is None:
            return
        if threading.current_thread() is threading.main_thread():
            self._redraw_battery_only()
        else:
            self.canvas.after(0, self._redraw_battery_only)

    def _redraw_battery_only(self) -> None:
        if self.canvas is None:
            return
        width = max(int(self.canvas.winfo_width()), 640)
        self.canvas.delete("battery_hud")
        self._draw_battery_hud(width)

    def _handle_overlay_draw(self, payload: Any) -> None:
        """Allow external callers to pass a custom draw callback via ``OVERLAY_DRAW``."""
        if self.canvas is None or not isinstance(payload, dict):
            return
        callback = payload.get("callback")
        if callable(callback):
            width = max(int(self.canvas.winfo_width()), 1)
            height = max(int(self.canvas.winfo_height()), 1)
            callback(self.canvas, width, height, self._last_waveform)

    def _on_resize(self, _event: tk.Event[Any]) -> None:
        self.render(self._get_display_waveform())

    def _get_display_waveform(self) -> dict[str, Any] | None:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict) and isinstance(state.get("frozen_waveform"), dict):
            return state["frozen_waveform"]
        return self._last_waveform

    def _get_params(self) -> dict[str, Any]:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict) and isinstance(state.get("params"), dict):
            return state["params"]
        return dict(DEFAULT_PARAMS)

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, waveform: dict[str, Any] | None) -> None:
        """Redraw graticule, traces, trigger marker, HUD, and notify overlay plugins."""
        if self.canvas is None:
            return

        width = max(int(self.canvas.winfo_width()), 640)
        height = max(int(self.canvas.winfo_height()), 400)
        self.canvas.delete("all")

        self._draw_graticule(width, height)

        params = self._get_params()
        vdiv_ch1 = float(
            waveform["vdiv_ch1"]
            if waveform and waveform.get("vdiv_ch1")
            else _VDIV_MAP.get(str(params.get("ch1_vdiv", "1V")), 1.0)
        )
        vdiv_ch2 = float(
            waveform["vdiv_ch2"]
            if waveform and waveform.get("vdiv_ch2")
            else _VDIV_MAP.get(str(params.get("ch2_vdiv", "1V")), 1.0)
        )
        timebase_s = float(
            waveform["timebase_s"]
            if waveform and waveform.get("timebase_s")
            else _TIMEBASE_MAP.get(str(params.get("timebase", "1ms/div")), 1e-3)
        )
        trigger_level = float(
            waveform["trigger_level"]
            if waveform and waveform.get("trigger_level") is not None
            else params.get("trigger_level", 0.0)
        )

        if isinstance(waveform, dict) and "capture_mode" in waveform:
            is_roll = waveform.get("capture_mode") == "roll"
        else:
            is_roll = (
                resolve_capture_mode(
                    str(params.get("capture_mode", "Auto")),
                    timebase_s,
                    str(params.get("trigger_mode", "Auto")),
                )
                == CaptureMode.ROLL
            )
        roll_filled: int | None = None
        if is_roll and isinstance(waveform, dict) and waveform.get("roll_filled") is not None:
            roll_filled = int(waveform["roll_filled"])

        if waveform is not None:
            if params.get("ch1_enabled", True) and waveform.get("ch1") is not None:
                self._draw_trace(
                    waveform["ch1"],
                    width,
                    height,
                    vdiv=vdiv_ch1,
                    offset=float(params.get("ch1_offset", 0.0)),
                    color=CH1_COLOR,
                    tag="trace_ch1",
                    roll_filled=roll_filled,
                )
            if params.get("ch2_enabled", True) and waveform.get("ch2") is not None:
                self._draw_trace(
                    waveform["ch2"],
                    width,
                    height,
                    vdiv=vdiv_ch2,
                    offset=float(params.get("ch2_offset", 0.0)),
                    color=CH2_COLOR,
                    tag="trace_ch2",
                    roll_filled=roll_filled,
                )

        if not is_roll:
            trig_src = str(params.get("trigger_source", "CH1"))
            if trig_src == "CH1":
                trig_vdiv = vdiv_ch1
                trig_offset = float(params.get("ch1_offset", 0.0))
            elif trig_src == "CH2":
                trig_vdiv = vdiv_ch2
                trig_offset = float(params.get("ch2_offset", 0.0))
            else:
                trig_vdiv = 10.0 if trig_src == "EXT10" else 1.0
                trig_offset = 0.0
            self._draw_trigger_marker(width, height, trigger_level, trig_vdiv, trig_offset)
        self._draw_hud(
            width,
            params,
            timebase_s,
            vdiv_ch1,
            vdiv_ch2,
            trigger_level,
            waveform,
            is_roll=is_roll,
        )
        self._draw_battery_hud(width)

        bus = getattr(self.context, "event_bus", None)
        if bus is not None:
            bus.publish(
                "OVERLAY_DRAW",
                {
                    "canvas": self.canvas,
                    "width": width,
                    "height": height,
                    "waveform": waveform,
                },
            )

    def _draw_graticule(self, width: int, height: int) -> None:
        assert self.canvas is not None
        dx = width / COLS
        dy = height / ROWS

        for col in range(1, COLS):
            x = col * dx
            color = CROSSHAIR_COLOR if col == COLS // 2 else GRID_COLOR
            self.canvas.create_line(x, 0, x, height, fill=color, tags="graticule")

        for row in range(1, ROWS):
            y = row * dy
            color = CROSSHAIR_COLOR if row == ROWS // 2 else GRID_COLOR
            self.canvas.create_line(0, y, width, y, fill=color, tags="graticule")

        # Sub-division ticks along center axes
        mid_x = width / 2.0
        mid_y = height / 2.0
        for step in range(COLS * 5 + 1):
            tx = step * (dx / 5.0)
            self.canvas.create_line(tx, mid_y - 3, tx, mid_y + 3, fill=CROSSHAIR_COLOR, tags="graticule")
        for step in range(ROWS * 5 + 1):
            ty = step * (dy / 5.0)
            self.canvas.create_line(mid_x - 3, ty, mid_x + 3, ty, fill=CROSSHAIR_COLOR, tags="graticule")

    def _draw_trace(
        self,
        samples: np.ndarray,
        width: int,
        height: int,
        vdiv: float,
        offset: float,
        color: str,
        tag: str,
        roll_filled: int | None = None,
    ) -> None:
        assert self.canvas is not None
        arr = np.asarray(samples, dtype=np.float64).ravel()
        if arr.size < 2 or vdiv <= 0.0:
            return

        x_vals, y_samples = self._project_trace_points(arr, width, roll_filled=roll_filled)
        if x_vals.size < 2:
            return
        px_per_div = height / ROWS
        mid_y = height / 2.0
        y_vals = mid_y - ((y_samples + offset) / vdiv) * px_per_div
        y_vals = np.clip(y_vals, -height, 2 * height)

        coords = np.empty(x_vals.size * 2, dtype=np.float64)
        coords[0::2] = x_vals
        coords[1::2] = y_vals
        self.canvas.create_line(*coords.tolist(), fill=color, width=1.6, tags=("trace", tag))

    @classmethod
    def _project_trace_points(
        cls,
        arr: np.ndarray,
        width: int,
        roll_filled: int | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Project trace samples onto canvas x-coordinates (supporting Roll right-edge emerge)."""
        if roll_filled is not None and 0 < roll_filled < arr.size:
            visible = arr[-roll_filled:]
            if visible.size < 2:
                return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
            x_start = float(width) * (1.0 - float(roll_filled) / float(arr.size))
            draw_w = max(1.0, float(width) - x_start)
            x_local, y_samples = cls._decimate_for_width(visible, max(2, int(round(draw_w))))
            x_vals = x_start + (x_local / max(1.0, float(max(2, int(round(draw_w)))))) * draw_w
            return x_vals, y_samples
        return cls._decimate_for_width(arr, width)

    @staticmethod
    def _decimate_for_width(arr: np.ndarray, width: int) -> tuple[np.ndarray, np.ndarray]:
        n = arr.size
        if n <= width * 2:
            x_vals = np.linspace(0.0, float(width), n, dtype=np.float64)
            return x_vals, arr

        bins = max(width, 1)
        usable = (n // bins) * bins
        reshaped = arr[:usable].reshape(bins, -1)
        mins = reshaped.min(axis=1)
        maxs = reshaped.max(axis=1)

        y_out = np.empty(bins * 2, dtype=np.float64)
        y_out[0::2] = mins
        y_out[1::2] = maxs

        x_centers = np.linspace(0.0, float(width), bins, dtype=np.float64)
        x_out = np.repeat(x_centers, 2)
        return x_out, y_out

    def _draw_trigger_marker(
        self,
        width: int,
        height: int,
        trigger_level: float,
        vdiv: float,
        offset: float,
    ) -> None:
        assert self.canvas is not None
        if vdiv <= 0.0:
            return
        px_per_div = height / ROWS
        trig_y = (height / 2.0) - ((trigger_level + offset) / vdiv) * px_per_div
        trig_y = max(6.0, min(height - 6.0, trig_y))

        self.canvas.create_polygon(
            0,
            trig_y - 5,
            10,
            trig_y,
            0,
            trig_y + 5,
            fill=TRIGGER_COLOR,
            outline="",
            tags="trigger_marker",
        )
        self.canvas.create_line(
            10,
            trig_y,
            width,
            trig_y,
            fill=TRIGGER_COLOR,
            dash=(4, 6),
            tags="trigger_marker",
        )

    def _draw_hud(
        self,
        width: int,
        params: dict[str, Any],
        timebase_s: float,
        vdiv_ch1: float,
        vdiv_ch2: float,
        trigger_level: float,
        waveform: dict[str, Any] | None,
        *,
        is_roll: bool = False,
    ) -> None:
        assert self.canvas is not None
        state = getattr(self.context, "state", None)
        is_frozen = isinstance(state, dict) and state.get("frozen_waveform") is not None
        status = "FROZEN" if is_frozen else ("RUN" if params.get("running", True) else "STOP")
        src = waveform.get("source", "") if isinstance(waveform, dict) else ""
        trig_text = (
            "TRIG: OFF (ROLL)"
            if is_roll
            else f"TRIG: {params.get('trigger_source', 'CH1')} {trigger_level:+.2f}V"
        )

        hud_parts = [
            f"[{status}]",
            f"TB: {_format_si(timebase_s, 's/div')}",
            f"CH1: {_format_si(vdiv_ch1, 'V/div')}",
            f"CH2: {_format_si(vdiv_ch2, 'V/div')}",
            trig_text,
        ]
        if src:
            hud_parts.append(f"({src})")

        self.canvas.create_text(
            12,
            10,
            anchor="nw",
            text="   ".join(hud_parts),
            fill=HUD_COLOR,
            font=("Menlo", 10, "bold"),
            tags="hud",
        )

        if is_roll:
            x_right = width - 12
            y_top = 30
            badge_w = 44
            badge_h = 16
            self.canvas.create_rectangle(
                x_right - badge_w,
                y_top,
                x_right,
                y_top + badge_h,
                fill=ROLL_BADGE_BG,
                outline=ROLL_BADGE_FG,
                width=1.0,
                tags=("hud", "roll_badge"),
            )
            self.canvas.create_text(
                x_right - badge_w / 2.0,
                y_top + badge_h / 2.0,
                anchor="center",
                text="ROLL",
                fill=ROLL_BADGE_FG,
                font=("Menlo", 9, "bold"),
                tags=("hud", "roll_badge"),
            )

    def _draw_battery_hud(self, width: int) -> None:
        """Draw a top-right battery icon, percentage, estimated voltage, and charge state."""
        assert self.canvas is not None
        info = self._battery_info
        if not isinstance(info, dict):
            state = getattr(self.context, "state", None)
            if isinstance(state, dict) and isinstance(state.get("battery"), dict):
                info = state["battery"]
        if not isinstance(info, dict):
            return

        level = max(0, min(100, int(info.get("level", 0))))
        voltage_est = float(info.get("voltage_est", 0.0))
        status = str(info.get("status", ""))
        is_charging = bool(info.get("is_charging", False))

        if is_charging:
            fill_color = BAT_CHARGE_COLOR
        elif level <= 10:
            fill_color = BAT_CRIT_COLOR
        elif level <= 30:
            fill_color = BAT_WARN_COLOR
        else:
            fill_color = BAT_GOOD_COLOR

        # Battery body geometry (top-right corner)
        body_w = 28
        body_h = 13
        nub_w = 3
        nub_h = 7
        margin_r = 12
        y_top = 10
        x_body_right = width - margin_r - nub_w
        x_body_left = x_body_right - body_w

        # Outer shell + positive terminal nub
        self.canvas.create_rectangle(
            x_body_left,
            y_top,
            x_body_right,
            y_top + body_h,
            outline=BAT_BORDER_COLOR,
            fill="#141C24",
            width=1.4,
            tags="battery_hud",
        )
        nub_top = y_top + (body_h - nub_h) / 2.0
        self.canvas.create_rectangle(
            x_body_right,
            nub_top,
            x_body_right + nub_w,
            nub_top + nub_h,
            outline=BAT_BORDER_COLOR,
            fill=BAT_BORDER_COLOR,
            tags="battery_hud",
        )

        # Proportional inner charge bar
        inner_pad = 2
        inner_max_w = body_w - 2 * inner_pad
        fill_w = max(1.0, inner_max_w * (level / 100.0)) if level > 0 else 0.0
        if fill_w > 0.0:
            self.canvas.create_rectangle(
                x_body_left + inner_pad,
                y_top + inner_pad,
                x_body_left + inner_pad + fill_w,
                y_top + body_h - inner_pad,
                outline="",
                fill=fill_color,
                tags="battery_hud",
            )

        # Compact label to the left of the battery icon
        prefix = "⚡ " if is_charging else ("SIM " if status == "simulated" else "")
        parts = [f"{prefix}{level}%"]
        if voltage_est > 0.0:
            parts.append(f"(~{voltage_est:.2f}V)")
        if status == "usb_full":
            parts.append("USB")
        eta_min = info.get("eta_minutes")
        if isinstance(eta_min, (int, float)) and eta_min > 0:
            hrs = int(eta_min // 60)
            mins = int(eta_min % 60)
            parts.append(f"~{hrs}h{mins:02d}m" if hrs > 0 else f"~{mins}m")

        text_color = BAT_CRIT_COLOR if (level <= 10 and not is_charging) else HUD_COLOR
        self.canvas.create_text(
            x_body_left - 8,
            y_top + body_h / 2.0,
            anchor="e",
            text=" ".join(parts),
            fill=text_color,
            font=("Menlo", 10, "bold"),
            tags="battery_hud",
        )
