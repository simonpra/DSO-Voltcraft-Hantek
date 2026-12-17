"""Platform-specific oscilloscope capture backends."""

# from src.core.device.platforms.macos_usb import MacOSUSBBackend
from src.core.device.platforms.simulator import SimulatorDeviceBackend
from src.core.device.platforms.wifi_tcp import WiFiTCPBackend

__all__ = [
    # "MacOSUSBBackend",
    "SimulatorDeviceBackend",
    "WiFiTCPBackend"
    ]
