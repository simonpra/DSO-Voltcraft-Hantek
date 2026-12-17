"""Application menu bar for the oscilloscope GUI."""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import TYPE_CHECKING, Any

from src.gui.about import show_about_dialog
from src.utils.functions import export_capture_csv, load_capture_npz, save_capture_npz

if TYPE_CHECKING:
    from src.gui.app import ScopeApp

logger = logging.getLogger(__name__)


class ApplicationMenu:
    """Builds and wires the top-level File, View, and Help menus."""

    def __init__(self, app: ScopeApp) -> None:
        self.app = app
        self.menubar = tk.Menu(app)

        self._build_file_menu()
        self._build_view_menu()
        self._build_help_menu()

        app.config(menu=self.menubar)

    def _build_file_menu(self) -> None:
        file_menu = tk.Menu(self.menubar, tearoff=False)
        file_menu.add_command(label="Open Capture...", command=self._on_open_capture)
        file_menu.add_command(label="Save NPZ...", command=self._on_save_npz)
        file_menu.add_command(label="Export CSV...", command=self._on_export_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Quit", command=self.app._on_closing)
        self.menubar.add_cascade(label="File", menu=file_menu)

    def _build_view_menu(self) -> None:
        view_menu = tk.Menu(self.menubar, tearoff=False)
        view_menu.add_command(label="Clear Frozen Capture", command=self._on_clear_frozen)
        view_menu.add_command(label="Toggle Simulator", command=self._on_toggle_simulator)
        self.menubar.add_cascade(label="View", menu=view_menu)

    def _build_help_menu(self) -> None:
        help_menu = tk.Menu(self.menubar, tearoff=False)
        help_menu.add_command(
            label="About",
            command=lambda: show_about_dialog(self.app, self.app.version),
        )
        self.menubar.add_cascade(label="Help", menu=help_menu)

    def _get_active_waveform(self) -> dict[str, Any] | None:
        ctx = self.app.context
        waveform = getattr(ctx, "frozen_waveform", None) or getattr(ctx, "latest_waveform", None)
        return waveform if isinstance(waveform, dict) else None

    def _on_open_capture(self) -> None:
        filepath = filedialog.askopenfilename(
            parent=self.app,
            title="Open Capture",
            filetypes=[("NumPy Capture", "*.npz"), ("All Files", "*.*")],
        )
        if not filepath:
            return
        try:
            waveform = load_capture_npz(filepath)
        except Exception as exc:
            logger.exception("Failed to load capture from %s", filepath)
            messagebox.showerror("Open Capture", f"Could not load capture:\n{exc}", parent=self.app)
            return

        events = getattr(self.app.context, "events", None)
        if events is not None:
            events.publish("capture_loaded", waveform)

    def _on_save_npz(self) -> None:
        waveform = self._get_active_waveform()
        if waveform is None:
            messagebox.showinfo("Save NPZ", "No waveform data available to save.", parent=self.app)
            return
        filepath = filedialog.asksaveasfilename(
            parent=self.app,
            title="Save Capture as NPZ",
            defaultextension=".npz",
            filetypes=[("NumPy Capture", "*.npz"), ("All Files", "*.*")],
        )
        if not filepath:
            return
        try:
            save_capture_npz(filepath, waveform)
        except Exception as exc:
            logger.exception("Failed to save capture to %s", filepath)
            messagebox.showerror("Save NPZ", f"Could not save capture:\n{exc}", parent=self.app)

    def _on_export_csv(self) -> None:
        waveform = self._get_active_waveform()
        if waveform is None:
            messagebox.showinfo("Export CSV", "No waveform data available to export.", parent=self.app)
            return
        filepath = filedialog.asksaveasfilename(
            parent=self.app,
            title="Export Capture as CSV",
            defaultextension=".csv",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")],
        )
        if not filepath:
            return
        try:
            export_capture_csv(filepath, waveform)
        except Exception as exc:
            logger.exception("Failed to export CSV to %s", filepath)
            messagebox.showerror("Export CSV", f"Could not export CSV:\n{exc}", parent=self.app)

    def _on_clear_frozen(self) -> None:
        events = getattr(self.app.context, "events", None)
        if events is not None:
            events.publish("clear_frozen_capture")

    def _on_toggle_simulator(self) -> None:
        events = getattr(self.app.context, "events", None)
        if events is not None:
            events.publish("toggle_simulator")
