"""macOS-specific pyserial USB CDC backend for the Hantek IDSO1070.

Note: USB transport is intentionally deactivated in the main application in
favor of cross-platform WiFi TCP (higher throughput and galvanic isolation).
This module is retained for macOS reference/experimentation and requires the
optional ``pyserial`` package if manually re-enabled.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import serial
import serial.tools.list_ports

from src.core.device.base import BaseDeviceBackend
from src.core.device.idso1070_session import IDSO1070StreamSession
from src.core.processor import WaveformProcessor
from src.core.protocol.idso1070 import (
    SERIAL_BAUDRATE,
    SERIAL_BYTESIZE,
    SERIAL_DSRDTR,
    SERIAL_FALLBACK_BAUDRATE,
    SERIAL_PARITY,
    SERIAL_RAW_BUFFER_LENGTH,
    SERIAL_RTSCTS,
    SERIAL_STOPBITS,
    SERIAL_TIMEOUT_S,
    SERIAL_WRITE_TIMEOUT_S,
    SERIAL_XONXOFF,
)
from src.utils.constants import USB_PID, USB_VID

logger = logging.getLogger(__name__)


class SerialTransport:
    """``ByteStreamTransport`` adapter around ``serial.Serial``."""

    def __init__(self, ser: serial.Serial) -> None:
        self._ser = ser

    @property
    def is_open(self) -> bool:
        return bool(self._ser.is_open)

    def write(self, data: bytes) -> None:
        self._ser.write(data)
        self._ser.flush()

    def read(self, max_bytes: int) -> bytes:
        waiting = self._ser.in_waiting
        size = min(max_bytes, waiting) if waiting > 0 else 1
        return bytes(self._ser.read(size))

    def bytes_available(self) -> int:
        try:
            return int(self._ser.in_waiting)
        except Exception:
            return 0

    def reset_buffers(self) -> None:
        self._ser.reset_input_buffer()
        self._ser.reset_output_buffer()

    def close(self) -> None:
        if self._ser.is_open:
            self._ser.close()


class MacOSUSBBackend(BaseDeviceBackend):
    """USB CDC serial backend for IDSO1070 (``VID=0x0483, PID=0x5740``)."""

    def __init__(self, processor: WaveformProcessor | None = None) -> None:
        self._lock = threading.Lock()
        self._devices: list[str] = []
        self._session = IDSO1070StreamSession(
            source_name="USB",
            processor=processor,
            read_chunk_size=SERIAL_RAW_BUFFER_LENGTH,
        )

    def get_device_names(self) -> list[str]:
        """Auto-discover IDSO1070 USB CDC serial ports via ``comports()``."""
        try:
            discovered: list[str] = []
            seen: set[str] = set()
            ports = list(serial.tools.list_ports.comports())
            # Prefer /dev/cu.* callout ports over /dev/tty.* on macOS.
            ports.sort(key=lambda p: (0 if "/cu." in p.device else 1, p.device))
            for port in ports:
                if port.vid == USB_VID and port.pid == USB_PID:
                    dev_path = port.device
                    if dev_path.startswith("/dev/tty."):
                        cu_candidate = "/dev/cu." + dev_path[len("/dev/tty.") :]
                        if cu_candidate in seen:
                            continue
                    if dev_path not in seen:
                        seen.add(dev_path)
                        discovered.append(dev_path)
            with self._lock:
                self._devices = list(discovered)
            return discovered
        except Exception as exc:
            logger.warning("USB port discovery failed: %s", exc)
            return []

    def start(self, device_id: str | int = 0) -> None:
        """Open the selected serial port and launch the background reader thread."""
        self.stop()

        port_path = self._resolve_device_id(device_id)
        if not port_path:
            logger.error("No matching IDSO1070 USB device found for %r", device_id)
            return

        try:
            ser = self._open_serial(port_path)
        except Exception as exc:
            logger.error("Failed to open USB serial port %s: %s", port_path, exc)
            return

        self._session.start(SerialTransport(ser))

    def stop(self) -> None:
        """Stop the reader thread and close the serial port cleanly."""
        self._session.stop()

    def configure(self, params: dict[str, Any]) -> None:
        """Update oscilloscope configuration parameters safely."""
        self._session.configure(params)

    def get_latest_waveform(self) -> dict[str, Any] | None:
        """Return the most recently decoded waveform dictionary, or ``None``."""
        return self._session.get_latest_waveform()

    def get_battery_info(self) -> dict[str, Any] | None:
        """Return the latest battery telemetry dictionary, or ``None``."""
        return self._session.get_battery_info()

    def set_auto_power_off(self, enabled: bool) -> None:
        """Enable or disable hardware auto power-off (``57 05`` / ``57 06``)."""
        self._session.set_auto_power_off(enabled)

    def get_device_info(self) -> dict[str, Any]:
        """Return firmware versions, product info, and auto power-off state."""
        return self._session.get_device_info()

    def _resolve_device_id(self, device_id: str | int) -> str | None:
        if isinstance(device_id, int):
            devices = self._devices or self.get_device_names()
            if 0 <= device_id < len(devices):
                return devices[device_id]
            return None
        if isinstance(device_id, str):
            stripped = device_id.strip()
            if stripped:
                return stripped
            devices = self._devices or self.get_device_names()
            return devices[0] if devices else None
        return None

    @staticmethod
    def _open_serial(port_path: str) -> serial.Serial:
        """Open ``port_path`` using USBConnector serial framing settings."""
        common_kwargs: dict[str, Any] = {
            "port": port_path,
            "bytesize": SERIAL_BYTESIZE,
            "parity": SERIAL_PARITY,
            "stopbits": SERIAL_STOPBITS,
            "timeout": SERIAL_TIMEOUT_S,
            "write_timeout": SERIAL_WRITE_TIMEOUT_S,
            "xonxoff": SERIAL_XONXOFF,
            "rtscts": SERIAL_RTSCTS,
            "dsrdtr": SERIAL_DSRDTR,
        }
        try:
            return serial.Serial(baudrate=SERIAL_BAUDRATE, **common_kwargs)
        except (serial.SerialException, ValueError, OSError):
            logger.debug(
                "Falling back from %d bps to %d bps on %s",
                SERIAL_BAUDRATE,
                SERIAL_FALLBACK_BAUDRATE,
                port_path,
            )
            return serial.Serial(baudrate=SERIAL_FALLBACK_BAUDRATE, **common_kwargs)
