"""Unit tests for WiFi TCP backend, discovery/probing, and multi-mode manager."""

from __future__ import annotations

import socket
import threading
import time
import unittest

import numpy as np

from src.core.device.platforms.wifi_tcp import (
    WiFiTCPBackend,
    format_wifi_endpoint,
    parse_wifi_endpoint,
)
from src.core.device.wifi_discovery import (
    probe_endpoint,
    probe_idso_handshake,
    provision_wifi_sta,
    read_mico_config,
)
from src.core.device_manager import ScopeDeviceManager
from src.core.protocol.idso1070 import (
    END_MAGIC,
    HEADER_MAGIC,
    PAYLOAD_SIZE,
    CommandType,
    ControlSubCode,
    StateSubCode,
)


def _make_packet(
    cmd_type: int,
    cmd_code: int,
    param1: int = 0,
    param2: int = 0,
    payload: bytes = b"",
    counter: int = 1,
) -> bytes:
    padded = payload.ljust(PAYLOAD_SIZE, b"\x00")[:PAYLOAD_SIZE]
    return (
        HEADER_MAGIC
        + bytes([counter & 0xFF, cmd_type, cmd_code, param1, param2])
        + padded
        + bytes([END_MAGIC])
    )


class MockIDSO1070TCPServer:
    """Minimal localhost TCP server speaking the IDSO1070 4B/509B binary protocol."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self._sock.settimeout(0.2)
        self.port: int = int(self._sock.getsockname()[1])
        self._running = True
        self.received_commands: list[bytes] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while self._running:
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve_client, args=(conn,), daemon=True).start()

    def _serve_client(self, conn: socket.socket) -> None:
        conn.settimeout(0.2)
        counter = 0
        try:
            while self._running:
                try:
                    data = conn.recv(4)
                except socket.timeout:
                    continue
                if not data or len(data) < 4:
                    break
                cmd = data[:4]
                self.received_commands.append(cmd)
                cmd_type, cmd_code, p1, p2 = cmd[0], cmd[1], cmd[2], cmd[3]
                counter = (counter + 1) & 0xFF

                if cmd_type == CommandType.CONTROL and cmd_code == ControlSubCode.START_SAMPLING:
                    # Emit 8 packets (2 channels x 4 packets x 500 samples = 2000 samples/ch).
                    for idx in range(8):
                        samples = bytes([128 + ((i + idx * 5) % 30) for i in range(500)])
                        pkt = _make_packet(
                            cmd_type,
                            cmd_code,
                            payload=bytes([0x20 | idx]) + samples,
                            counter=(counter + idx) & 0xFF,
                        )
                        conn.sendall(pkt)
                elif cmd_type == CommandType.CONTROL and cmd_code == ControlSubCode.READ_FPGA_VERSION:
                    conn.sendall(
                        _make_packet(cmd_type, cmd_code, payload=b"FPGA-1.08\x00", counter=counter)
                    )
                elif cmd_type == CommandType.STATE and cmd_code == StateSubCode.READ_ARM_VERSION:
                    conn.sendall(
                        _make_packet(cmd_type, cmd_code, payload=b"ARM-2.01\x00", counter=counter)
                    )
                else:
                    conn.sendall(_make_packet(cmd_type, cmd_code, p1, p2, counter=counter))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)


class TestWiFiTCPBackend(unittest.TestCase):
    def test_endpoint_parsing_and_formatting(self) -> None:
        self.assertEqual(parse_wifi_endpoint("192.168.1.42:9000"), ("192.168.1.42", 9000))
        self.assertEqual(parse_wifi_endpoint("192.168.1.42"), ("192.168.1.42", 8870))
        self.assertEqual(parse_wifi_endpoint(""), ("192.168.1.1", 8870))
        self.assertEqual(format_wifi_endpoint("10.0.0.5", 8870), "10.0.0.5:8870")

    def test_wifi_streaming_end_to_end_against_mock_server(self) -> None:
        server = MockIDSO1070TCPServer()
        backend = WiFiTCPBackend(connect_timeout_s=1.0, read_timeout_s=0.2)
        try:
            endpoint = f"127.0.0.1:{server.port}"
            backend.start(endpoint)

            waveform = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                waveform = backend.get_latest_waveform()
                if waveform is not None:
                    break
                time.sleep(0.02)

            self.assertIsNotNone(waveform, "Expected waveform over WiFi TCP")
            assert waveform is not None
            self.assertEqual(waveform["source"], "WiFi")
            self.assertIsInstance(waveform["ch1"], np.ndarray)
            self.assertIsInstance(waveform["ch2"], np.ndarray)
            self.assertEqual(len(waveform["ch1"]), 2000)
            self.assertEqual(len(waveform["ch2"]), 2000)
            self.assertIn(endpoint, backend.get_device_names())
        finally:
            backend.stop()
            server.close()

        # Verify stop-sampling command (0x57 0x04 0x00 0x00) was transmitted on stop.
        self.assertIn(b"\x57\x04\x00\x00", server.received_commands)

    def test_probe_idso_handshake_distinguishes_scope_from_plain_server(self) -> None:
        scope_server = MockIDSO1070TCPServer()
        plain_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        plain_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        plain_sock.bind(("127.0.0.1", 0))
        plain_sock.listen(2)
        plain_port = int(plain_sock.getsockname()[1])

        def _plain_worker() -> None:
            try:
                plain_sock.settimeout(1.5)
                conn, _ = plain_sock.accept()
                conn.sendall(b"NOT_AN_IDSO_DEVICE\r\n")
                conn.close()
            except OSError:
                pass

        plain_thread = threading.Thread(target=_plain_worker, daemon=True)
        plain_thread.start()

        try:
            self.assertTrue(probe_endpoint("127.0.0.1", scope_server.port, timeout_s=0.5))
            ok_res = probe_idso_handshake("127.0.0.1", scope_server.port, timeout_s=1.0)
            self.assertTrue(ok_res.tcp_open)
            self.assertTrue(ok_res.is_idso1070)

            bad_res = probe_idso_handshake("127.0.0.1", plain_port, timeout_s=0.5)
            self.assertTrue(bad_res.tcp_open)
            self.assertFalse(bad_res.is_idso1070)
        finally:
            scope_server.close()
            plain_sock.close()
            plain_thread.join(timeout=1.0)

    def test_device_manager_mode_switching_and_compat(self) -> None:
        mgr = ScopeDeviceManager(mode="wifi", wifi_endpoint="192.168.1.50:8080")
        try:
            self.assertEqual(mgr.mode, "wifi")
            self.assertFalse(mgr.sim_mode)
            self.assertEqual(mgr.get_device_names(), ["192.168.1.50:8080"])

            # Toggling simulator on and back off should restore WiFi mode.
            mgr.set_simulator(True)
            self.assertEqual(mgr.mode, "sim")
            self.assertTrue(mgr.sim_mode)

            mgr.set_simulator(False)
            self.assertEqual(mgr.mode, "wifi")
            self.assertFalse(mgr.sim_mode)

            # USB transport is deactivated for cross-platform WiFi-first operation.
            with self.assertRaises(ValueError):
                mgr.set_mode("usb")
        finally:
            mgr.stop()

        default_mgr = ScopeDeviceManager()
        try:
            self.assertEqual(default_mgr.mode, "wifi")
            self.assertFalse(default_mgr.sim_mode)
        finally:
            default_mgr.stop()

    def test_mico_config_read_and_sta_provisioning(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = int(srv.getsockname()[1])
        received_requests: list[bytes] = []
        running = True

        def _worker() -> None:
            srv.settimeout(0.2)
            while running:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                data = conn.recv(4096)
                received_requests.append(data)
                if data.startswith(b"GET /config-read"):
                    body = b'{"N":"EMW3162(TEST)","FW":"MICO_SPP_2_1"}'
                    resp = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    conn.sendall(resp)
                elif data.startswith(b"POST /config-write"):
                    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                conn.close()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        try:
            cfg = read_mico_config("127.0.0.1", port=port, timeout_s=1.0)
            self.assertIsNotNone(cfg)
            assert cfg is not None
            self.assertEqual(cfg["FW"], "MICO_SPP_2_1")

            res = provision_wifi_sta("MyHomeWiFi", "secret123", scope_host="127.0.0.1", config_port=port)
            self.assertTrue(res.success)
            self.assertTrue(any(b'"Wi-Fi": "MyHomeWiFi"' in r for r in received_requests))
            self.assertTrue(any(b'"Password": "secret123"' in r for r in received_requests))
            self.assertTrue(any(b'"Connect SPP Server": false' in r for r in received_requests))
            self.assertTrue(any(b'"RF power save": false' in r for r in received_requests))
        finally:
            running = False
            srv.close()
            t.join(timeout=1.0)

    def test_wifi_auto_reconnects_after_connection_drop(self) -> None:
        server = MockIDSO1070TCPServer()
        backend = WiFiTCPBackend(connect_timeout_s=1.0, read_timeout_s=0.15)
        try:
            endpoint = f"127.0.0.1:{server.port}"
            backend._session._reconnect_delay_s = 0.2
            backend.start(endpoint)
            # Speed up reconnect delay for test determinism.
            backend._session._reconnect_delay_s = 0.2

            deadline = time.monotonic() + 2.5
            first_ts = None
            while time.monotonic() < deadline:
                wf = backend.get_latest_waveform()
                if wf is not None:
                    first_ts = wf["timestamp"]
                    break
                time.sleep(0.02)
            self.assertIsNotNone(first_ts)

            # Simulate an abrupt WiFi drop by closing the active client socket.
            with backend._session._lock:
                tr = backend._session._transport
            assert tr is not None
            tr.close()

            # Backend should auto-reconnect and deliver a fresh waveform.
            deadline = time.monotonic() + 3.0
            resumed_ts = None
            while time.monotonic() < deadline:
                wf = backend.get_latest_waveform()
                if wf is not None and wf["timestamp"] != first_ts:
                    resumed_ts = wf["timestamp"]
                    break
                time.sleep(0.02)
            self.assertIsNotNone(resumed_ts, "Expected WiFiTCPBackend to auto-reconnect")
        finally:
            backend.stop()
            server.close()


if __name__ == "__main__":
    unittest.main()
