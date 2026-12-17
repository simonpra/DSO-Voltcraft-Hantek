"""Container widget wrappers built on ``tkinter.ttk``."""

from __future__ import annotations

import platform
import tkinter as tk
from tkinter import ttk
from typing import Any


class Frame(ttk.Frame):
    """Thin wrapper around ``ttk.Frame``."""


class PanedWindow(ttk.Panedwindow):
    """Thin wrapper around ``ttk.Panedwindow``."""


class Scrollbar(ttk.Scrollbar):
    """Thin wrapper around ``ttk.Scrollbar``."""


class ScrollableFrame(ttk.Frame):
    """Vertically scrollable frame exposing ``.scrollable_content``.

    Supports mousewheel scrolling on macOS, Windows, and X11 when hovered.
    """

    def __init__(self, parent: tk.Misc, width: int | None = None, **kwargs: Any) -> None:
        super().__init__(parent, **kwargs)
        canvas_kwargs: dict[str, Any] = {"highlightthickness": 0, "borderwidth": 0}
        if width is not None:
            canvas_kwargs["width"] = width

        self.canvas = tk.Canvas(self, **canvas_kwargs)
        self.scrollbar = Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.scrollable_content = Frame(self.canvas)

        self._window_id = self.canvas.create_window((0, 0), window=self.scrollable_content, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")

        self.scrollable_content.bind("<Configure>", self._on_content_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

    def _on_content_configure(self, _event: tk.Event[Any]) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event: tk.Event[Any]) -> None:
        self.canvas.itemconfigure(self._window_id, width=event.width)

    def _bind_mousewheel(self, _event: tk.Event[Any]) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_all("<Button-4>", self._on_mousewheel)
        self.canvas.bind_all("<Button-5>", self._on_mousewheel)

    def _unbind_mousewheel(self, _event: tk.Event[Any]) -> None:
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_mousewheel(self, event: tk.Event[Any]) -> None:
        if event.num == 4:
            delta = -1
        elif event.num == 5:
            delta = 1
        elif platform.system() == "Darwin":
            delta = -int(event.delta)
        else:
            delta = -int(event.delta / 120) if event.delta else 0
        if delta != 0:
            self.canvas.yview_scroll(delta, "units")
