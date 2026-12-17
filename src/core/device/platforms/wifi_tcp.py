"""WiFi TCP socket backend for the Hantek IDSO1070 / IDSO1070A."""

from __future__ import annotations

import logging
import socket
import threading
from typing import Any

from src.core.device.base import BaseDeviceBackend
from src.core.device.idso1070_session import IDSO1070StreamSession
from src.core.processor import WaveformProcessor
from src.utils.constants import (
    WIFI_CONNECT_TIMEOUT_S,
    WIFI_DEFAULT_HOST,
    WIFI_DEFAULT_PORT,
    WIFI_READ_TIMEOUT_S,
    WIFI_RECV_BUFFER_SIZE,
)

logger = logging.getLogger(__name__)


def parse_wifi_endpoint(
    endpoint: str | int,
    default_host: str = WIFI_DEFAULT_HOST,
    default_port: int = WIFI_DEFAULT_PORT,
) -> tuple[str, int]:
    """Parse a ``'host:port'`` or ``'host'`` string into ``(host, port)``."""
    if not isinstance(endpoint, str):
        return default_host, default_port
    cleaned = endpoint.strip()
    if not cleaned:
        return default_host, default_port
    if ":" in cleaned:
        host_part, port_part = cleaned.rsplit(":", 1)
        host = host_part.strip() or default_host
        try:
            port = int(port_part.strip())
            if 1 <= port <= 65535:
                return host, port
        except ValueError:
            pass
        return host, default_port
    return cleaned, default_port


def format_wifi_endpoint(host: str, port: int) -> str:
    """Format a ``(host, port)`` pair as ``'host:port'``."""
    return f"{host}:{port}"


class TCPTransport:
    """``ByteStreamTransport`` adapter around a blocking TCP ``socket.socket``."""

    def __init__(
        self,
        sock: socket.socket,
        read_timeout_s: float = WIFI_READ_TIMEOUT_S,
    ) -> None:
        self._sock = sock
        self._closed = False
        self._sock.settimeout(read_timeout_s)

    @property
    def is_open(self) -> bool:
        return not self._closed

    def write(self, data: bytes) -> None:
        if self._closed:
            raise OSError("TCP transport is closed")
        self._sock.sendall(data)

    def read(self, max_bytes: int) -> bytes:
        if self._closed:
            return b""
        try:
            chunk = self._sock.recv(max(1, max_bytes))
        except socket.timeout:
            return b""
        if chunk == b"":
            # Peer closed connection cleanly.
            self._closed = True
            raise OSError("Remote IDSO1070 closed TCP connection")
        return chunk

    def bytes_available(self) -> int:
        return 0

    def reset_buffers(self) -> None:
        """Drain any immediately queued bytes on a freshly opened socket."""
        if self._closed:
            return
        prev_timeout = self._sock.gettimeout()
        try:
            self._sock.settimeout(0.01)
            while True:
                data = self._sock.recv(4096)
                if not data:
                    break
        except (socket.timeout, BlockingIOError, OSError):
            pass
        finally:
            try:
                self._sock.settimeout(prev_timeout)
            except OSError:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class WiFiTCPBackend(BaseDeviceBackend):
    """TCP streaming backend for the Hantek IDSO1070A WiFi interface."""

    def __init__(
        self,
        processor: WaveformProcessor | None = None,
        default_endpoint: str | None = None,
        connect_timeout_s: float = WIFI_CONNECT_TIMEOUT_S,
        read_timeout_s: float = WIFI_READ_TIMEOUT_S,
    ) -> None:
        self._lock = threading.Lock()
        self._connect_timeout_s = float(connect_timeout_s)
        self._read_timeout_s = float(read_timeout_s)
        host, port = parse_wifi_endpoint(default_endpoint or "")
        self._known_endpoints: list[str] = [format_wifi_endpoint(host, port)]
        self._session = IDSO1070StreamSession(
            source_name="WiFi",
            processor=processor,
            read_chunk_size=WIFI_RECV_BUFFER_SIZE,
        )

    def add_endpoint(self, endpoint: str) -> str:
        """Normalize and remember ``endpoint`` at the front of the endpoint list."""
        host, port = parse_wifi_endpoint(endpoint)
        formatted = format_wifi_endpoint(host, port)
        with self._lock:
            self._known_endpoints = [formatted] + [
                ep for ep in self._known_endpoints if ep != formatted
            ]
        return formatted

    def get_device_names(self) -> list[str]:
        """Return known/configured WiFi endpoints (``host:port``)."""
        with self._lock:
            return list(self._known_endpoints)

    def _open_transport(self, host: str, port: int) -> TCPTransport:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(self._connect_timeout_s)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            # macOS TCP_KEEPALIVE (0x10) detects half-open WiFi drops quickly.
            if hasattr(socket, "TCP_KEEPALIVE"):
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, 10)
                except OSError:
                    pass
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, WIFI_RECV_BUFFER_SIZE)
            except OSError:
                pass
            sock.connect((host, port))
        except OSError:
            sock.close()
            raise
        return TCPTransport(sock, read_timeout_s=self._read_timeout_s)

    def start(self, device_id: str | int = 0) -> None:
        """Open a TCP socket to the target ``host:port`` and start acquisition."""
        self.stop()

        endpoint = self._resolve_endpoint(device_id)
        host, port = parse_wifi_endpoint(endpoint)
        formatted = self.add_endpoint(f"{host}:{port}")

        try:
            transport = self._open_transport(host, port)
        except OSError as exc:
            logger.error("Failed to connect to WiFi scope at %s: %s", formatted, exc)
            raise ConnectionError(f"Could not connect to WiFi scope at {formatted}: {exc}") from exc

        logger.info("Connected to IDSO1070 over WiFi TCP at %s", formatted)
        self._session.start(
            transport,
            reconnect_factory=lambda: self._open_transport(host, port),
            reconnect_delay_s=1.5,
        )

    def stop(self) -> None:
        """Stop acquisition and close the TCP socket cleanly."""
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

    def _resolve_endpoint(self, device_id: str | int) -> str:
        if isinstance(device_id, int):
            with self._lock:
                if 0 <= device_id < len(self._known_endpoints):
                    return self._known_endpoints[device_id]
                if self._known_endpoints:
                    return self._known_endpoints[0]
            return format_wifi_endpoint(WIFI_DEFAULT_HOST, WIFI_DEFAULT_PORT)
        if isinstance(device_id, str) and device_id.strip():
            return device_id.strip()
        with self._lock:
            if self._known_endpoints:
                return self._known_endpoints[0]
        return format_wifi_endpoint(WIFI_DEFAULT_HOST, WIFI_DEFAULT_PORT)
