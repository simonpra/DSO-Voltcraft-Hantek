"""Core application primitives: event bus and plugin base classes."""

from src.core.events import EventBus
from src.core.plugin_base import SystemComponent

__all__ = ["EventBus", "SystemComponent"]
