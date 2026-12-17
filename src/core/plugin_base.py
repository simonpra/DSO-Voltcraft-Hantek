"""Abstract base class for modular UI/logic plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class SystemComponent(ABC):
    """Base contract for pluggable oscilloscope UI and processing components."""

    @abstractmethod
    def on_load(self, context: Any) -> None:
        """Initialize component state and subscribe to ``context.events``."""

    @abstractmethod
    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Build and return a widget for ``zone``, or ``None`` if unused."""

    @abstractmethod
    def on_unload(self, context: Any) -> None:
        """Clean up resources and unsubscribe from events on shutdown."""
