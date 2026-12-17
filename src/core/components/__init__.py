"""Built-in oscilloscope ``SystemComponent`` implementations."""

from __future__ import annotations

from src.core.components.device_controls import DeviceControlsComponent
from src.core.components.scope_renderer import ScopeRendererComponent
from src.core.components.status_console import StatusConsoleComponent

__all__ = [
    "DeviceControlsComponent",
    "ScopeRendererComponent",
    "StatusConsoleComponent",
]
