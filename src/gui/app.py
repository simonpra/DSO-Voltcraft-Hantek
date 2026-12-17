"""Main Tkinter application window and plugin host."""

from __future__ import annotations

import logging
import tkinter as tk
from pathlib import Path
from typing import Any

from src.core.app_context import AppContext
from src.gui.components import Frame, ScrollableFrame
from src.gui.menu import ApplicationMenu

logger = logging.getLogger(__name__)


class ScopeApp(tk.Tk):
    """Top-level oscilloscope window managing layout zones and plugin lifecycle."""

    def __init__(
        self,
        sim_mode: bool = False,
        mode: str | None = None,
        wifi_endpoint: str | None = None,
    ) -> None:
        super().__init__()
        self.version = self._load_version()
        self.title(f"Hantek IDSO1070 Viewer v{self.version}")
        self.geometry("1280x760")
        self.minsize(960, 600)

        self.context = AppContext(
            self,
            sim_mode=sim_mode,
            mode=mode,
            wifi_endpoint=wifi_endpoint,
        )
        self.menu = ApplicationMenu(self)

        self._build_dynamic_zones()
        self._mount_plugins()

        self.protocol("WM_DELETE_WINDOW", self._on_closing)

    def _load_version(self) -> str:
        """Read the application version string from the root ``VERSION`` file."""
        version_file = Path(__file__).resolve().parents[2] / "VERSION"
        try:
            return version_file.read_text(encoding="utf-8").strip() or "0.1.0"
        except OSError:
            return "0.1.0"

    def _build_dynamic_zones(self) -> None:
        """Create the sidebar, main canvas area, and bottom status/control bar."""
        self.left_sidebar = ScrollableFrame(self, width=310)
        self.left_sidebar.pack(side="left", fill="y")

        right_pane = Frame(self)
        right_pane.pack(side="right", fill="both", expand=True)

        self.main_content = Frame(right_pane)
        self.main_content.pack(side="top", fill="both", expand=True)

        self.bottom_bar = Frame(right_pane)
        self.bottom_bar.pack(side="bottom", fill="x")

    def _mount_plugins(self) -> None:
        """Initialize registered plugins and attach their UI widgets to layout zones."""
        zones: dict[str, tk.Misc] = {
            "left_sidebar": self.left_sidebar.scrollable_content,
            "main_content": self.main_content,
            "bottom_bar": self.bottom_bar,
        }
        plugins: list[Any] = getattr(self.context, "plugins", [])
        for plugin in plugins:
            for zone_name, parent_widget in zones.items():
                try:
                    widget = plugin.get_ui(parent_widget, zone_name)
                    if widget is not None and not widget.winfo_manager():
                        fill = "both" if zone_name == "main_content" else "x"
                        expand = zone_name == "main_content"
                        widget.pack(fill=fill, expand=expand, padx=4, pady=4)
                except Exception:
                    logger.exception("Failed to mount plugin %r in zone %r", plugin, zone_name)

    def _on_closing(self) -> None:
        """Unload all plugins, stop hardware/simulator acquisition, and exit."""
        for plugin in getattr(self.context, "plugins", []):
            try:
                plugin.on_unload(self.context)
            except Exception:
                logger.exception("Error unloading plugin %r", plugin)

        scope = getattr(self.context, "scope", None)
        if scope is not None:
            try:
                scope.stop()
            except Exception:
                logger.exception("Error stopping scope controller")

        self.destroy()
