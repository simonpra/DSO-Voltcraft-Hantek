"""Hardware (WiFi TCP) and simulator coordinator for oscilloscope backends."""

from __future__ import annotations

import logging
from typing import Any

from src.core.device.base import BaseDeviceBackend
from src.core.device.platforms.simulator import SimulatorDeviceBackend
from src.core.device.platforms.wifi_tcp import WiFiTCPBackend

logger = logging.getLogger(__name__)

# Note: USB serial transport (src/core/device/platforms/macos_usb.py) is kept
# macOS-specific and intentionally deactivated so the app runs cleanly across
# Windows, Linux, and macOS over WiFi TCP.
VALID_TRANSPORT_MODES: tuple[str, ...] = ("wifi", "sim")


class ScopeDeviceManager:
    """Coordinates oscilloscope discovery, capture lifecycle, and backend switching."""

    def __init__(
        self,
        sim_mode: bool = False,
        mode: str | None = None,
        wifi_endpoint: str | None = None,
    ) -> None:
        if mode is not None:
            normalized = mode.strip().lower()
            if normalized not in VALID_TRANSPORT_MODES:
                raise ValueError(
                    f"Unsupported transport mode: {mode!r} "
                    f"(supported: {', '.join(VALID_TRANSPORT_MODES)})"
                )
            self._mode: str = normalized
        else:
            self._mode = "sim" if sim_mode else "wifi"

        self._last_hw_mode: str = "wifi"
        self._wifi_endpoint: str | None = wifi_endpoint
        self._last_params: dict[str, Any] = {}
        self._backend: BaseDeviceBackend = self._init_backend()

    @property
    def mode(self) -> str:
        """Return the active transport mode: ``'wifi'`` or ``'sim'``."""
        return self._mode

    @property
    def sim_mode(self) -> bool:
        """Return ``True`` when the active backend is the waveform simulator."""
        return self._mode == "sim"

    def _init_backend(self) -> BaseDeviceBackend:
        if self._mode == "sim":
            logger.info("[DeviceManager] Loading Waveform Simulator Backend")
            backend: BaseDeviceBackend = SimulatorDeviceBackend()
        else:
            logger.info("[DeviceManager] Loading WiFi TCP Backend")
            backend = WiFiTCPBackend(default_endpoint=self._wifi_endpoint)

        if self._last_params:
            backend.configure(self._last_params)
        return backend

    def set_mode(self, mode: str) -> list[str]:
        """Switch active transport backend between ``'wifi'`` and ``'sim'``."""
        normalized = mode.strip().lower()
        if normalized not in VALID_TRANSPORT_MODES:
            raise ValueError(
                f"Unsupported transport mode: {mode!r} "
                f"(supported: {', '.join(VALID_TRANSPORT_MODES)})"
            )
        if normalized == self._mode:
            return self.get_device_names()

        self.stop()
        if normalized == "wifi":
            self._last_hw_mode = normalized
        self._mode = normalized
        self._backend = self._init_backend()
        return self.get_device_names()

    def set_simulator(self, enabled: bool) -> list[str]:
        """Switch between ``SimulatorDeviceBackend`` and the last hardware backend."""
        target_mode = "sim" if enabled else self._last_hw_mode
        return self.set_mode(target_mode)

    def add_wifi_endpoint(self, endpoint: str) -> str:
        """Remember a WiFi ``host:port`` endpoint on the WiFi backend."""
        self._wifi_endpoint = endpoint
        if isinstance(self._backend, WiFiTCPBackend):
            return self._backend.add_endpoint(endpoint)
        return endpoint

    def get_device_names(self) -> list[str]:
        """Return available device names/paths/endpoints from the active backend."""
        return self._backend.get_device_names()

    def start(self, device_id: str | int = 0) -> None:
        """Start acquisition on the selected device."""
        if self._mode == "wifi" and isinstance(device_id, str) and device_id.strip():
            self._wifi_endpoint = device_id.strip()
        self._backend.start(device_id)

    def stop(self) -> None:
        """Stop acquisition on the active backend."""
        self._backend.stop()

    def configure(self, params: dict[str, Any]) -> None:
        """Apply updated oscilloscope parameters and remember them across backend switches."""
        if params:
            self._last_params.update(params)
        self._backend.configure(params)

    def get_latest_waveform(self) -> dict[str, Any] | None:
        """Return the latest decoded waveform dict from the active backend, or ``None``."""
        return self._backend.get_latest_waveform()

    def get_battery_info(self) -> dict[str, Any] | None:
        """Return the latest battery telemetry dict from the active backend, or ``None``."""
        return self._backend.get_battery_info()

    def set_auto_power_off(self, enabled: bool) -> None:
        """Enable or disable hardware auto power-off when supported by the active backend."""
        setter = getattr(self._backend, "set_auto_power_off", None)
        if callable(setter):
            setter(bool(enabled))

    def get_device_info(self) -> dict[str, Any] | None:
        """Return firmware versions and device config metadata when available."""
        getter = getattr(self._backend, "get_device_info", None)
        if callable(getter):
            return getter()
        return None
