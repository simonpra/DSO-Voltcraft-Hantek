"""Abstract base class for oscilloscope capture device backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseDeviceBackend(ABC):
    """Platform/transport backend contract used by ``ScopeDeviceManager``."""

    @abstractmethod
    def get_device_names(self) -> list[str]:
        """Discover and return available device identifiers or port paths."""

    @abstractmethod
    def start(self, device_id: str | int) -> None:
        """Start background acquisition on the selected device."""

    @abstractmethod
    def stop(self) -> None:
        """Stop background acquisition and release device resources."""

    @abstractmethod
    def configure(self, params: dict[str, Any]) -> None:
        """Apply updated oscilloscope parameters to the backend."""

    @abstractmethod
    def get_latest_waveform(self) -> dict[str, Any] | None:
        """Return the most recent decoded waveform dictionary, or ``None``.

        Returned dictionaries follow the contract::

            {
                "ch1": np.ndarray | None,   # float64 volts
                "ch2": np.ndarray | None,   # float64 volts
                "sample_rate": float,       # Hz
                "timebase_s": float,        # seconds per division
                "vdiv_ch1": float,          # volts per division
                "vdiv_ch2": float,          # volts per division
                "trigger_level": float,     # volts
                "timestamp": float,         # time.time()
                "source": str,              # e.g. "USB" or "Simulator"
            }
        """

    def get_battery_info(self) -> dict[str, Any] | None:
        """Return latest battery telemetry dictionary, or ``None`` if unavailable."""
        return None
