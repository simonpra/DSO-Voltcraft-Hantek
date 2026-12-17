"""Bottom-bar scrollable status console subscribing to ``LOG_MESSAGE`` events."""

from __future__ import annotations

import threading
import tkinter as tk
from datetime import datetime
from tkinter import ttk
from typing import Any

from src.core.plugin_base import SystemComponent
from src.gui.components import Button, Frame, Label, Scrollbar


class StatusConsoleComponent(SystemComponent):
    """Compact dark-themed log console mounted in the ``bottom_bar`` zone."""

    MAX_LINES = 500

    def __init__(self) -> None:
        self.context: Any = None
        self._frame: Frame | None = None
        self._text: tk.Text | None = None
        self._on_log_cb = self._handle_log_message

    def on_load(self, context: Any) -> None:
        """Subscribe to ``LOG_MESSAGE`` events on the application event bus."""
        self.context = context
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.subscribe("LOG_MESSAGE", self._on_log_cb)

    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Build the console widget when ``zone == 'bottom_bar'``."""
        if zone != "bottom_bar":
            return None

        self._frame = Frame(parent_widget)

        header = Frame(self._frame)
        header.pack(fill="x", padx=2, pady=(0, 2))
        Label(header, text="Console", font=("TkDefaultFont", 9, "bold")).pack(side="left")
        Button(header, text="Clear", width=6, command=self.clear).pack(side="right")

        body = Frame(self._frame)
        body.pack(fill="both", expand=True)

        self._text = tk.Text(
            body,
            height=5,
            wrap="word",
            state="disabled",
            bg="#101418",
            fg="#D0D7DE",
            insertbackground="#D0D7DE",
            font=("Menlo", 10),
            relief="flat",
            borderwidth=1,
        )
        scrollbar = Scrollbar(body, orient="vertical", command=self._text.yview)
        self._text.configure(yscrollcommand=scrollbar.set)

        self._text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.append_line("Oscilloscope console ready.")
        return self._frame

    def on_unload(self, context: Any) -> None:
        """Unsubscribe from ``LOG_MESSAGE`` events."""
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.unsubscribe("LOG_MESSAGE", self._on_log_cb)

    def clear(self) -> None:
        """Clear all text from the console."""
        if self._text is None:
            return
        self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        self._text.configure(state="disabled")

    def append_line(self, message: str, level: str = "INFO") -> None:
        """Append a timestamped log line and trim excess history."""
        if self._text is None:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{level}] {message}\n"

        self._text.configure(state="normal")
        self._text.insert("end", line)
        line_count = int(self._text.index("end-1c").split(".")[0])
        if line_count > self.MAX_LINES:
            excess = line_count - self.MAX_LINES
            self._text.delete("1.0", f"{excess + 1}.0")
        self._text.see("end")
        self._text.configure(state="disabled")

    def _handle_log_message(self, payload: Any) -> None:
        """Handle incoming ``LOG_MESSAGE`` payloads from any thread."""
        if isinstance(payload, dict):
            level = str(payload.get("level", "INFO")).upper()
            message = str(payload.get("message", ""))
        else:
            level = "INFO"
            message = str(payload)

        if self._text is None:
            return
        if threading.current_thread() is threading.main_thread():
            self.append_line(message, level=level)
        else:
            self._text.after(0, lambda: self.append_line(message, level=level))
