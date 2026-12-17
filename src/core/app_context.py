"""Central application context, service registry, plugin loader, and update loop."""

from __future__ import annotations

import importlib
import inspect
import logging
import os
import pkgutil
import sys
from typing import Any

from src.core.device_manager import ScopeDeviceManager
from src.core.events import EventBus
from src.core.plugin_base import SystemComponent
from src.utils.constants import DEFAULT_PARAMS

logger = logging.getLogger(__name__)


class AppContext:
    """Central context manager for the DSO-VOLTCRAFT oscilloscope application.

    Holds global state, registered services, discovered ``SystemComponent``
    plugins, and the central ``EventBus`` for decoupled communication.
    """

    def __init__(
        self,
        root_window: Any,
        sim_mode: bool = False,
        mode: str | None = None,
        wifi_endpoint: str | None = None,
    ) -> None:
        self.root = root_window
        self.event_bus = EventBus()
        self.state: dict[str, Any] = {
            "params": DEFAULT_PARAMS.copy(),
            "devices": [],
            "frozen_waveform": None,
            "battery": None,
        }
        self.latest_waveform: dict[str, Any] | None = None
        self._last_battery_published: dict[str, Any] | None = None
        self.services: dict[str, Any] = {}
        self.plugins: list[SystemComponent] = []
        self._after_id: Any = None

        self.scope = ScopeDeviceManager(
            sim_mode=sim_mode,
            mode=mode,
            wifi_endpoint=wifi_endpoint,
        )
        self.scope.configure(self.state["params"])
        self.state["devices"] = self.scope.get_device_names()
        self.state["transport_mode"] = self.scope.mode
        self.register_service("scope", self.scope)

        if self.scope.sim_mode:
            self.scope.start(0)
            self.state["battery"] = self.scope.get_battery_info()

        self._bind_internal_events()
        self._load_core_components()
        self._load_external_plugins()

        self.update_interval: int = 33  # ~30 Hz UI/pipeline refresh
        if self.root is not None:
            self._after_id = self.root.after(self.update_interval, self._update_loop)

        self.event_bus.publish("LOG_MESSAGE", "System Started. Plugins Loaded.")

    @property
    def sim_mode(self) -> bool:
        """Return whether the scope manager is currently in simulator mode."""
        return self.scope.sim_mode

    @property
    def transport_mode(self) -> str:
        """Return the active transport mode (``'wifi'`` or ``'sim'``)."""
        return self.scope.mode

    @property
    def events(self) -> EventBus:
        """Alias for ``self.event_bus`` used by GUI menus and plugins."""
        return self.event_bus

    @property
    def frozen_waveform(self) -> dict[str, Any] | None:
        """Convenience accessor for ``self.state['frozen_waveform']``."""
        return self.state.get("frozen_waveform")

    @frozen_waveform.setter
    def frozen_waveform(self, waveform: dict[str, Any] | None) -> None:
        self.state["frozen_waveform"] = waveform

    def _bind_internal_events(self) -> None:
        self.event_bus.subscribe("capture_loaded", self._on_capture_loaded)
        self.event_bus.subscribe("clear_frozen_capture", self._on_clear_frozen)
        self.event_bus.subscribe("toggle_simulator", self._on_toggle_simulator)
        self.event_bus.subscribe("set_transport_mode", self._on_set_transport_mode)
        self.event_bus.subscribe("PARAMS_CHANGED", self._on_params_changed)

    def _on_capture_loaded(self, waveform: dict[str, Any] | None) -> None:
        self.state["frozen_waveform"] = waveform

    def _on_clear_frozen(self, _data: Any = None) -> None:
        self.state["frozen_waveform"] = None

    def _on_toggle_simulator(self, _data: Any = None) -> None:
        new_sim = not self.scope.sim_mode
        devices = self.scope.set_simulator(new_sim)
        self.scope.configure(self.state["params"])
        self.state["devices"] = devices
        self.state["transport_mode"] = self.scope.mode
        if new_sim:
            self.scope.start(0)
        self._publish_battery_if_changed()
        self.event_bus.publish("TRANSPORT_MODE_CHANGED", self.scope.mode)
        self.event_bus.publish("DEVICES_UPDATED", devices)
        mode_labels = {"sim": "Simulator", "wifi": "WiFi TCP"}
        self.event_bus.publish(
            "LOG_MESSAGE",
            f"Switched backend to {mode_labels.get(self.scope.mode, self.scope.mode)}.",
        )

    def _on_set_transport_mode(self, mode: Any) -> None:
        if not isinstance(mode, str):
            return
        devices = self.scope.set_mode(mode)
        self.scope.configure(self.state["params"])
        self.state["devices"] = devices
        self.state["transport_mode"] = self.scope.mode
        if self.scope.mode == "sim":
            self.scope.start(0)
        self._publish_battery_if_changed()
        self.event_bus.publish("TRANSPORT_MODE_CHANGED", self.scope.mode)
        self.event_bus.publish("DEVICES_UPDATED", devices)
        mode_labels = {"sim": "Simulator", "wifi": "WiFi TCP"}
        self.event_bus.publish(
            "LOG_MESSAGE",
            f"Switched backend to {mode_labels.get(self.scope.mode, self.scope.mode)}.",
        )

    def _on_params_changed(self, updates: dict[str, Any] | None) -> None:
        if isinstance(updates, dict):
            self.state["params"].update(updates)
        self.scope.configure(self.state["params"])

    def _publish_battery_if_changed(self) -> None:
        """Fetch latest battery telemetry and publish ``BATTERY_UPDATED`` on change."""
        battery = self.scope.get_battery_info()
        if battery != self._last_battery_published:
            snapshot = dict(battery) if isinstance(battery, dict) else None
            self._last_battery_published = snapshot
            self.state["battery"] = snapshot
            self.event_bus.publish("BATTERY_UPDATED", snapshot)

    def _update_loop(self) -> None:
        """Fetch latest or frozen waveform, run ``RAW_WAVEFORM_PIPELINE``, and publish."""
        self._publish_battery_if_changed()

        frozen = self.state.get("frozen_waveform")
        waveform = frozen if frozen is not None else self.scope.get_latest_waveform()

        if waveform is not None:
            raw_snapshot = waveform.copy()
            processed = self.event_bus.pipeline("RAW_WAVEFORM_PIPELINE", waveform, raw=raw_snapshot)
            if processed is not None:
                self.latest_waveform = processed
                self.event_bus.publish("WAVEFORM_READY", processed)

        if self.root is not None:
            try:
                self._after_id = self.root.after(self.update_interval, self._update_loop)
            except Exception:
                self._after_id = None

    def register_service(self, name: str, service: Any) -> None:
        """Register a global service instance by name."""
        self.services[name] = service
        self.event_bus.publish("LOG_MESSAGE", f"Registered Service: '{name}'")

    def get_service(self, name: str) -> Any:
        """Retrieve a registered global service by name."""
        return self.services.get(name)

    def _load_core_components(self) -> None:
        """Discover and load built-in components from ``src.core.components``."""
        try:
            import src.core.components as core_components
        except ImportError as exc:
            logger.debug("Core components package not available yet: %s", exc)
            return
        self._load_from_package(core_components)

    def _load_external_plugins(self) -> None:
        """Discover and load optional plugins from the project ``plugins/`` directory."""
        if getattr(sys, "frozen", False):
            base_dir = getattr(sys, "_MEIPASS", "")
        else:
            base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        plugins_dir = os.path.join(base_dir, "plugins")
        if not os.path.isdir(plugins_dir):
            return

        if base_dir not in sys.path:
            sys.path.insert(0, base_dir)

        try:
            plugins_pkg = importlib.import_module("plugins")
            self._load_from_package(plugins_pkg)
        except ImportError as exc:
            logger.warning("Failed to load external plugins directory: %s", exc)

    def _load_from_package(self, package: Any) -> None:
        """Inspect modules in ``package`` and instantiate ``SystemComponent`` subclasses."""
        if not hasattr(package, "__path__"):
            return

        for _, module_name, _is_pkg in pkgutil.iter_modules(package.__path__):
            full_module_name = f"{package.__name__}.{module_name}"
            try:
                module = importlib.import_module(full_module_name)
            except Exception as exc:
                logger.warning("Failed to import plugin module %s: %s", full_module_name, exc)
                continue

            component_classes = self._discover_component_classes(module, full_module_name)
            for cls in component_classes:
                if not getattr(cls, "enabled", True):
                    logger.info("Skipping disabled plugin: %s", cls.__name__)
                    continue

                try:
                    plugin_instance = cls()
                except Exception as exc:
                    logger.warning("Failed to instantiate plugin %s: %s", cls.__name__, exc)
                    continue

                try:
                    plugin_instance.on_load(self)
                    self.plugins.append(plugin_instance)
                    logger.info("Loaded plugin: %s (%s)", cls.__name__, module_name)
                except Exception as exc:
                    logger.warning("Failed to load plugin %s during on_load: %s", cls.__name__, exc)
                    try:
                        plugin_instance.on_unload(self)
                    except Exception as unload_exc:
                        logger.warning("Error cleaning up plugin %s: %s", cls.__name__, unload_exc)

    @staticmethod
    def _discover_component_classes(module: Any, full_module_name: str) -> list[type[SystemComponent]]:
        """Return ``PluginClass`` if declared, otherwise concrete ``SystemComponent`` subclasses."""
        explicit = getattr(module, "PluginClass", None)
        if inspect.isclass(explicit):
            return [explicit]

        discovered: list[type[SystemComponent]] = []
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, SystemComponent)
                and obj is not SystemComponent
                and not inspect.isabstract(obj)
                and obj.__module__.startswith(full_module_name)
            ):
                discovered.append(obj)
        return discovered
