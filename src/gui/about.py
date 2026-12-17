"""Modal About dialog for the Hantek IDSO1070 Viewer."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from src.gui.components import Button, Frame, Label


def show_about_dialog(parent: tk.Misc, version: str) -> None:
    """Display a modal About dialog for the Hantek IDSO1070 Viewer."""
    dialog = tk.Toplevel(parent)
    dialog.title("About Hantek IDSO1070 Viewer")
    dialog.resizable(False, False)
    dialog.transient(parent.winfo_toplevel())

    container = Frame(dialog, padding=20)
    container.pack(fill="both", expand=True)

    Label(
        container,
        text="Hantek IDSO1070 Viewer",
        font=("TkDefaultFont", 14, "bold"),
    ).pack(pady=(0, 6))
    Label(container, text=f"Version {version}").pack(pady=(0, 10))
    Label(
        container,
        text="Modular WiFi oscilloscope viewer and signal analyzer\nfor Hantek IDSO1070 / Voltcraft DSO devices.",
        justify="center",
    ).pack(pady=(0, 16))

    ttk.Separator(container, orient="horizontal").pack(fill="x", pady=(0, 12))
    Button(container, text="Close", command=dialog.destroy).pack()

    dialog.update_idletasks()
    parent_top = parent.winfo_toplevel()
    x = parent_top.winfo_rootx() + (parent_top.winfo_width() - dialog.winfo_width()) // 2
    y = parent_top.winfo_rooty() + (parent_top.winfo_height() - dialog.winfo_height()) // 2
    dialog.geometry(f"+{max(0, x)}+{max(0, y)}")

    dialog.grab_set()
    dialog.focus_set()
    dialog.wait_window()
