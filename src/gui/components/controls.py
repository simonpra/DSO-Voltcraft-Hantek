"""Input and display widget wrappers built on ``tkinter.ttk``."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable


class Button(ttk.Button):
    """Thin wrapper around ``ttk.Button``."""


class Label(ttk.Label):
    """Thin wrapper around ``ttk.Label``."""


class Combobox(ttk.Combobox):
    """Thin wrapper around ``ttk.Combobox``."""


class Slider(ttk.Scale):
    """Thin wrapper around ``ttk.Scale``."""


class Spinbox(ttk.Spinbox):
    """Thin wrapper around ``ttk.Spinbox``."""


class Checkbox(ttk.Checkbutton):
    """Wrapper around ``ttk.Checkbutton`` with convenient ``get()``/``set()``."""

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.BooleanVar | None = None,
        **kwargs: Any,
    ) -> None:
        self.variable = variable if variable is not None else tk.BooleanVar(value=False)
        super().__init__(parent, variable=self.variable, **kwargs)

    def get(self) -> bool:
        """Return the current boolean state."""
        return bool(self.variable.get())

    def set(self, value: bool) -> None:
        """Set the boolean state."""
        self.variable.set(bool(value))


class LabelSlider(ttk.Frame):
    """Composite widget pairing a text label, a ``Slider``, and a value readout."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str = "",
        from_: float = 0.0,
        to: float = 1.0,
        variable: tk.DoubleVar | None = None,
        command: Callable[[float], Any] | None = None,
        fmt: str = "{:.2f}",
        **kwargs: Any,
    ) -> None:
        super().__init__(parent, **kwargs)
        self._fmt = fmt
        self._user_command = command
        self.variable = variable if variable is not None else tk.DoubleVar(value=from_)

        header = ttk.Frame(self)
        header.pack(fill="x")
        self.title_label = Label(header, text=text)
        self.title_label.pack(side="left")
        self.value_label = Label(header, text=self._fmt.format(self.variable.get()))
        self.value_label.pack(side="right")

        self.slider = Slider(
            self,
            from_=from_,
            to=to,
            orient="horizontal",
            variable=self.variable,
            command=self._on_slide,
        )
        self.slider.pack(fill="x", pady=(2, 0))

    def _on_slide(self, raw_value: str) -> None:
        val = float(raw_value)
        self.value_label.configure(text=self._fmt.format(val))
        if self._user_command is not None:
            self._user_command(val)

    def get(self) -> float:
        """Return the current slider value."""
        return float(self.variable.get())

    def set(self, value: float) -> None:
        """Set the slider value and update the readout label."""
        val = float(value)
        self.variable.set(val)
        self.value_label.configure(text=self._fmt.format(val))
