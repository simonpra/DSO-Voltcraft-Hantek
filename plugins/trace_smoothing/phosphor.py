"""CRT luminescent phosphor history buffer and Tkinter canvas renderer."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

BG_COLOR: str = "#0B0F14"
ROWS: int = 8
MAX_HISTORY: int = 24

PHOSPHOR_PALETTES: dict[str, dict[str, Any]] = {
    "channel": {
        "label": "Channel Colors",
        "ch1": ("#FFF9C4", "#FFD700", "#B8860B"),
        "ch2": ("#E0FFFF", "#00E5FF", "#007799"),
    },
    "p31_green": {
        "label": "P31 Green (Classic CRT)",
        "ch1": ("#E8FFE8", "#39FF14", "#0E6B24"),
        "ch2": ("#E0FFF8", "#00FFA8", "#0A5C48"),
    },
    "p3_amber": {
        "label": "P3 Amber (Vintage)",
        "ch1": ("#FFF3D1", "#FFB000", "#8A4B00"),
        "ch2": ("#FFFBE6", "#FFD966", "#7D6210"),
    },
}


def blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    """Linearly blend ``fg_hex`` over ``bg_hex`` using clamped ``alpha`` in ``[0, 1]``."""
    a = max(0.0, min(1.0, float(alpha)))
    fg = fg_hex.lstrip("#")
    bg = bg_hex.lstrip("#")
    fr, fg_c, fb = int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16)
    br, bg_c, bb = int(bg[0:2], 16), int(bg[2:4], 16), int(bg[4:6], 16)
    r = int(round(br + (fr - br) * a))
    g = int(round(bg_c + (fg_c - bg_c) * a))
    b = int(round(bb + (fb - bb) * a))
    return f"#{r:02X}{g:02X}{b:02X}"


@dataclass(frozen=True)
class PhosphorFrame:
    """Snapshot of a single channel trace and vertical scale for persistence rendering."""

    samples: np.ndarray
    vdiv: float
    offset: float
    timestamp: float | None


class PhosphorHistory:
    """Per-channel ring buffer of recent oscilloscope frames for CRT afterglow."""

    def __init__(self, maxlen: int = MAX_HISTORY) -> None:
        self._maxlen = max(1, int(maxlen))
        self._frames: dict[str, deque[PhosphorFrame]] = {}
        self._last_ts: dict[str, float | None] = {}
        self._last_meta: dict[str, tuple[Any, ...]] = {}

    def record(
        self,
        ch_key: str,
        samples: np.ndarray,
        vdiv: float,
        offset: float,
        timestamp: float | None,
        meta: tuple[Any, ...] = (),
    ) -> None:
        """Append a newly acquired trace frame, ignoring frozen duplicate timestamps."""
        arr = np.asarray(samples, dtype=np.float64).ravel()
        if arr.size < 2 or vdiv <= 0.0:
            return

        buf = self._frames.get(ch_key)
        prev_meta = self._last_meta.get(ch_key)
        if buf is None or prev_meta != meta:
            buf = deque(maxlen=self._maxlen)
            self._frames[ch_key] = buf
            self._last_ts[ch_key] = None
            self._last_meta[ch_key] = meta

        # Preserve current afterglow when paused/frozen frames re-emit identical timestamps.
        if timestamp is not None and self._last_ts.get(ch_key) == timestamp:
            return

        buf.append(
            PhosphorFrame(
                samples=arr.copy(),
                vdiv=float(vdiv),
                offset=float(offset),
                timestamp=timestamp,
            )
        )
        self._last_ts[ch_key] = timestamp

    def get_frames(self, ch_key: str, max_frames: int) -> list[PhosphorFrame]:
        """Return up to ``max_frames`` stored frames ordered oldest to newest."""
        buf = self._frames.get(ch_key)
        if not buf:
            return []
        limit = max(1, int(max_frames))
        if len(buf) <= limit:
            return list(buf)
        return list(buf)[-limit:]

    def reset(self, ch_key: str | None = None) -> None:
        """Clear stored persistence frames for one channel or all channels."""
        if ch_key is None:
            self._frames.clear()
            self._last_ts.clear()
            self._last_meta.clear()
            return
        self._frames.pop(ch_key, None)
        self._last_ts.pop(ch_key, None)
        self._last_meta.pop(ch_key, None)


def _decimate_mean(arr: np.ndarray, width: int, max_points: int) -> tuple[np.ndarray, np.ndarray]:
    """Bin-average all samples into at most ``max_points`` without horizontal truncation."""
    n = arr.size
    bins = max(2, int(max_points))
    if n <= bins:
        x_vals = np.linspace(0.0, float(width), n, dtype=np.float64)
        return x_vals, arr

    edges = np.floor(np.linspace(0, n, bins + 1)).astype(np.int64)
    counts = np.diff(edges)
    y_vals = np.add.reduceat(arr, edges[:-1]) / counts
    centers = (edges[:-1] + edges[1:] - 1) * 0.5
    x_vals = centers * (float(width) / float(n - 1))
    return x_vals, y_vals


def _project_to_coords(
    samples: np.ndarray,
    width: int,
    height: int,
    vdiv: float,
    offset: float,
    max_points: int,
    roll_filled: int | None = None,
) -> list[float]:
    """Project voltage samples into interleaved canvas ``[x0, y0, ...]`` coordinates."""
    arr = np.asarray(samples, dtype=np.float64).ravel()
    if arr.size < 2 or vdiv <= 0.0 or width <= 0 or height <= 0:
        return []

    if roll_filled is not None and 0 < roll_filled < arr.size:
        visible = arr[-roll_filled:]
        if visible.size < 2:
            return []
        x_start = float(width) * (1.0 - float(roll_filled) / float(arr.size))
        draw_w = max(1.0, float(width) - x_start)
        scaled_pts = max(2, int(round(max_points * (draw_w / float(width)))))
        x_local, y_samples = _decimate_mean(visible, max(1, int(round(draw_w))), scaled_pts)
        x_vals = x_start + (x_local / max(1.0, float(max(1, int(round(draw_w)))))) * draw_w
    else:
        x_vals, y_samples = _decimate_mean(arr, width, max_points)

    px_per_div = float(height) / float(ROWS)
    mid_y = float(height) / 2.0
    y_vals = mid_y - ((y_samples + float(offset)) / float(vdiv)) * px_per_div
    y_vals = np.clip(y_vals, -float(height), 2.0 * float(height))

    coords = np.empty(x_vals.size * 2, dtype=np.float64)
    coords[0::2] = x_vals
    coords[1::2] = y_vals
    return coords.tolist()


def draw_phosphor_channel(
    canvas: Any,
    ch_key: str,
    active_frame: PhosphorFrame,
    trail_frames: list[PhosphorFrame],
    width: int,
    height: int,
    palette_key: str,
    persistence_frames: int,
    glow_intensity: float,
    roll_filled: int | None = None,
) -> int:
    """Render CRT afterglow trails and a 4-pass luminous beam on ``canvas``.

    Hides the flat default ``trace_{ch_key}`` item and returns the number of
    canvas polyline items created.
    """
    palette = PHOSPHOR_PALETTES.get(palette_key, PHOSPHOR_PALETTES["channel"])
    core_hex, glow_hex, decay_hex = palette.get(ch_key, PHOSPHOR_PALETTES["channel"]["ch1"])

    try:
        canvas.itemconfigure(f"trace_{ch_key}", state="hidden")
    except Exception:
        pass

    glow = float(np.clip(glow_intensity, 0.2, 1.0))
    tau = max(1.0, float(persistence_frames) / 2.6)
    tags = ("phosphor_overlay", f"phosphor_{ch_key}")
    drawn = 0

    trail_points = max(64, int(width) // 2)
    beam_points = max(64, int(width))

    total_trails = len(trail_frames)
    for idx, frame in enumerate(trail_frames):
        age = total_trails - idx
        intensity = math.exp(-float(age) / tau)
        if intensity < 0.05:
            continue

        coords = _project_to_coords(
            frame.samples, width, height, frame.vdiv, frame.offset, trail_points
        )
        if len(coords) < 4:
            continue

        trail_base = blend_hex(glow_hex, decay_hex, intensity)
        trail_color = blend_hex(trail_base, BG_COLOR, intensity * 0.75 * glow)
        trail_width = 2.0 + 1.5 * (1.0 - intensity)
        canvas.create_line(*coords, fill=trail_color, width=trail_width, tags=tags)
        drawn += 1

    beam_coords = _project_to_coords(
        active_frame.samples,
        width,
        height,
        active_frame.vdiv,
        active_frame.offset,
        beam_points,
        roll_filled=roll_filled,
    )
    if len(beam_coords) < 4:
        return drawn

    # Outer soft bloom
    canvas.create_line(
        *beam_coords,
        fill=blend_hex(glow_hex, BG_COLOR, 0.22 * glow),
        width=8.0,
        tags=tags,
    )
    drawn += 1

    # Mid bloom
    canvas.create_line(
        *beam_coords,
        fill=blend_hex(glow_hex, BG_COLOR, 0.55 * glow),
        width=4.2,
        tags=tags,
    )
    drawn += 1

    # Bright phosphor beam
    canvas.create_line(
        *beam_coords,
        fill=blend_hex(glow_hex, BG_COLOR, max(0.65, glow)),
        width=2.0,
        tags=tags,
    )
    drawn += 1

    # Incandescent hot electron-beam core
    if glow >= 0.35:
        canvas.create_line(
            *beam_coords,
            fill=blend_hex(core_hex, glow_hex, glow),
            width=1.0,
            tags=tags,
        )
        drawn += 1

    return drawn
