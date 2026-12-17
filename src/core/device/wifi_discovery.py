"""Network discovery, Bonjour (_easylink._tcp), IDSO1070 probing, and MiCO STA provisioning."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from src.core.protocol.idso1070 import (
    cmd_read_arm_version,
    cmd_read_fpga_version,
    extract_packets,
)
from src.utils.constants import (
    WIFI_CANDIDATE_HOSTS,
    WIFI_CANDIDATE_PORTS,
    WIFI_CONFIG_PORT,
    WIFI_DEFAULT_HOST,
    WIFI_DEFAULT_PORT,
)

logger = logging.getLogger(__name__)


@dataclass
class ScopeProbeResult:
    """Result of probing a single ``host:port`` for an IDSO1070 scope."""

    host: str
    port: int
    tcp_open: bool = False
    is_idso1070: bool = False
    arm_version: str = ""
    fpga_version: str = ""
    http_detected: bool = False
    http_title: str = ""
    mico_config_detected: bool = False
    device_name: str = ""

    @property
    def endpoint(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass
class ProvisioningResult:
    """Outcome of attempting to configure the scope to join a WiFi SSID."""

    success: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def get_local_ipv4() -> str | None:
    """Return the primary local LAN IPv4 address of this machine, or ``None``."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return str(ip)
    except OSError:
        return None
    finally:
        sock.close()
    return None


def probe_endpoint(host: str, port: int, timeout_s: float = 0.4) -> bool:
    """Return ``True`` if ``(host, port)`` accepts a TCP connection."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        return sock.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        sock.close()


def probe_idso_handshake(
    host: str,
    port: int,
    timeout_s: float = 1.0,
) -> ScopeProbeResult:
    """Connect to ``(host, port)`` and verify IDSO1070 binary packet framing."""
    result = ScopeProbeResult(host=host, port=int(port))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.connect((host, int(port)))
        result.tcp_open = True

        rx_buf = bytearray()
        for cmd in (cmd_read_fpga_version(), cmd_read_arm_version()):
            sock.sendall(cmd)
            deadline = time.monotonic() + min(0.5, timeout_s)
            while time.monotonic() < deadline:
                try:
                    chunk = sock.recv(2048)
                except socket.timeout:
                    break
                if not chunk:
                    break
                rx_buf.extend(chunk)
                for pkt in extract_packets(rx_buf):
                    result.is_idso1070 = True
                    if pkt.kind == "fpga_version":
                        result.fpga_version = str(pkt.data.get("fpga_version", ""))
                    elif pkt.kind == "arm_version":
                        result.arm_version = str(pkt.data.get("arm_version", ""))
                if result.is_idso1070 and (
                    (cmd == cmd_read_fpga_version() and result.fpga_version)
                    or (cmd == cmd_read_arm_version() and result.arm_version)
                ):
                    break
    except OSError:
        pass
    finally:
        sock.close()
    return result


def read_mico_config(
    host: str,
    port: int = WIFI_CONFIG_PORT,
    timeout_s: float = 1.5,
) -> dict[str, Any] | None:
    """Read MXCHIP MiCO JSON configuration via ``GET /config-read`` on port 8000."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        sock.connect((host, int(port)))
        req = (
            f"GET /config-read HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        chunks: list[bytes] = []
        while sum(len(c) for c in chunks) < 16384:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
        raw = b"".join(chunks)
        if not raw.startswith(b"HTTP/"):
            return None
        header, _, body = raw.partition(b"\r\n\r\n")
        if b"200" not in header.splitlines()[0]:
            return None
        # EMW3162 uninitialized flash fields may contain raw 0xFF bytes; replace for JSON parsing.
        text = body.decode("utf-8", errors="replace")
        return dict(json.loads(text))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    finally:
        sock.close()


def probe_http_config_page(
    host: str,
    port: int = 80,
    timeout_s: float = 0.8,
) -> dict[str, Any] | None:
    """Check whether ``host`` serves an embedded HTTP configuration page on port 80."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        sock.connect((host, int(port)))
        req = f"GET / HTTP/1.0\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii")
        sock.sendall(req)
        chunks: list[bytes] = []
        while sum(len(c) for c in chunks) < 8192:
            try:
                data = sock.recv(2048)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
        raw = b"".join(chunks)
        if not raw.startswith(b"HTTP/"):
            return None
        text = raw.decode("utf-8", errors="replace")
        status_line = text.splitlines()[0] if text else ""
        title_match = re.search(r"<title>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        title = title_match.group(1).strip() if title_match else ""
        return {
            "host": host,
            "port": port,
            "status_line": status_line,
            "title": title,
            "preview": text[:400],
        }
    except OSError:
        return None
    finally:
        sock.close()


def discover_bonjour_scopes(timeout_s: float = 1.6) -> list[tuple[str, int, str]]:
    """Discover MXCHIP ``_easylink._tcp`` scopes via macOS ``dns-sd``.

    Returns a list of ``(ip_or_host, port, instance_name)`` tuples.
    """
    if shutil.which("dns-sd") is None:
        return []

    instances: list[str] = []
    proc = subprocess.Popen(
        ["dns-sd", "-B", "_easylink._tcp", "local."],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(max(0.5, min(timeout_s, 3.0)))
        proc.terminate()
        out, _ = proc.communicate(timeout=1.5)
    except Exception:
        proc.kill()
        return []

    for line in out.splitlines():
        if " Add " in line and "_easylink._tcp." in line:
            parts = line.split("_easylink._tcp.", 1)
            if len(parts) == 2:
                name = parts[1].strip()
                if name and name not in instances:
                    instances.append(name)

    discovered: list[tuple[str, int, str]] = []
    for inst in instances:
        lproc = subprocess.Popen(
            ["dns-sd", "-L", inst, "_easylink._tcp", "local."],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.8)
            lproc.terminate()
            lout, _ = lproc.communicate(timeout=1.5)
        except Exception:
            lproc.kill()
            continue

        match = re.search(r"can be reached at\s+([^\s:]+):(\d+)", lout)
        if not match:
            continue
        raw_host = match.group(1).replace("\\032", " ").rstrip(".")
        port = int(match.group(2))
        resolved_host = raw_host
        try:
            resolved_host = socket.gethostbyname(raw_host)
        except OSError:
            pass
        discovered.append((resolved_host, port, inst))

    return discovered


def scan_candidate_hosts(
    hosts: tuple[str, ...] = WIFI_CANDIDATE_HOSTS,
    ports: tuple[int, ...] = WIFI_CANDIDATE_PORTS,
    timeout_s: float = 0.4,
    verify_handshake: bool = True,
    use_bonjour: bool = True,
) -> list[ScopeProbeResult]:
    """Probe Bonjour ``_easylink._tcp`` + candidate hosts/ports gently."""
    open_targets: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()

    if use_bonjour:
        for b_host, b_port, b_name in discover_bonjour_scopes():
            if (b_host, b_port) not in seen and probe_endpoint(b_host, b_port, timeout_s=0.6):
                seen.add((b_host, b_port))
                open_targets.append((b_host, b_port, b_name))

    # Keep concurrency modest so the STM32 LwIP TCP backlog is never flooded.
    targets = [(h, p) for h in hosts for p in ports if (h, p) not in seen]
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(targets)))) as pool:
        future_map = {
            pool.submit(probe_endpoint, host, port, timeout_s): (host, port)
            for host, port in targets
        }
        for fut in as_completed(future_map):
            host, port = future_map[fut]
            try:
                if fut.result() and (host, port) not in seen:
                    seen.add((host, port))
                    open_targets.append((host, port, ""))
            except Exception:
                continue

    results: list[ScopeProbeResult] = []
    for host, port, dev_name in sorted(open_targets, key=lambda x: (x[0], x[1])):
        if verify_handshake:
            res = probe_idso_handshake(host, port, timeout_s=max(0.8, timeout_s * 2))
        else:
            res = ScopeProbeResult(host=host, port=port, tcp_open=True)
        res.device_name = dev_name
        mico_cfg = read_mico_config(host, port=WIFI_CONFIG_PORT, timeout_s=0.6)
        if mico_cfg is not None:
            res.mico_config_detected = True
            if not res.device_name:
                res.device_name = str(mico_cfg.get("N", ""))
        results.append(res)

    results.sort(key=lambda r: (not r.is_idso1070, r.host, r.port))
    return results


def scan_subnet_for_scope(
    ports: tuple[int, ...] = (WIFI_DEFAULT_PORT,),
    timeout_s: float = 0.25,
    local_ip: str | None = None,
) -> list[ScopeProbeResult]:
    """Discover scopes on the local LAN via Bonjour first, then ``/24`` port 8870 scan."""
    bonjour_hits = scan_candidate_hosts(
        hosts=(),
        ports=(),
        timeout_s=0.5,
        verify_handshake=True,
        use_bonjour=True,
    )
    if bonjour_hits:
        return bonjour_hits

    ip = local_ip or get_local_ipv4()
    if not ip:
        return []
    try:
        net = ipaddress.ip_network(f"{ip}/24", strict=False)
    except ValueError:
        return []

    hosts = tuple(str(h) for h in net.hosts() if str(h) != ip)
    # Scan port 8870 across the /24 subnet with bounded parallelism.
    open_targets: list[tuple[str, int]] = []
    with ThreadPoolExecutor(max_workers=32) as pool:
        future_map = {
            pool.submit(probe_endpoint, host, port, timeout_s): (host, port)
            for host in hosts
            for port in ports
        }
        for fut in as_completed(future_map):
            host, port = future_map[fut]
            try:
                if fut.result():
                    open_targets.append((host, port))
            except Exception:
                continue

    results: list[ScopeProbeResult] = []
    for host, port in sorted(open_targets):
        res = probe_idso_handshake(host, port, timeout_s=0.8)
        mico_cfg = read_mico_config(host, port=WIFI_CONFIG_PORT, timeout_s=0.6)
        if mico_cfg is not None:
            res.mico_config_detected = True
            res.device_name = str(mico_cfg.get("N", ""))
        results.append(res)
    results.sort(key=lambda r: (not r.is_idso1070, r.host, r.port))
    return results


def provision_wifi_sta(
    ssid: str,
    password: str,
    scope_host: str = WIFI_DEFAULT_HOST,
    config_port: int = WIFI_CONFIG_PORT,
    dhcp: bool = True,
    timeout_s: float = 2.0,
) -> ProvisioningResult:
    """Configure the iDSO1070A EMW3162 (``MICO_SPP_2_1``) to join ``ssid`` (Station mode).

    Uses the verified MXCHIP MiCO HTTP JSON endpoint ``POST /config-write`` on
    port ``8000`` with keys ``"Wi-Fi"``, ``"Password"``, and ``"DHCP"``.
    """
    clean_ssid = ssid.strip()
    if not clean_ssid:
        return ProvisioningResult(success=False, message="Target WiFi SSID cannot be empty.")

    payload = json.dumps(
        {
            "Wi-Fi": clean_ssid,
            "Password": password,
            "DHCP": bool(dhcp),
            "Bonjour": True,
            "RF power save": False,
            "MCU power save": False,
            "Connect SPP Server": False,
        }
    ).encode("utf-8")

    req = (
        f"POST /config-write HTTP/1.1\r\n"
        f"Host: {scope_host}:{config_port}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + payload

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout_s)
        sock.connect((scope_host, int(config_port)))
        sock.sendall(req)
        chunks: list[bytes] = []
        while sum(len(c) for c in chunks) < 4096:
            try:
                data = sock.recv(1024)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
    except OSError as exc:
        return ProvisioningResult(
            success=False,
            message=(
                f"Could not reach MiCO config server at {scope_host}:{config_port} ({exc}). "
                "Make sure your Mac is connected to the scope's WiFi AP."
            ),
            details={"host": scope_host, "port": config_port},
        )
    finally:
        sock.close()

    raw = b"".join(chunks)
    status_line = raw.decode("utf-8", errors="replace").splitlines()[0] if raw else ""
    if "200" in status_line or "202" in status_line:
        return ProvisioningResult(
            success=True,
            message=(
                f"Saved WiFi credentials for '{clean_ssid}' on {scope_host}:{config_port} "
                f"({status_line}). Power-cycle the board (or hold its EasyLink button) "
                "so it joins your router, then reconnect your Mac to your router and click "
                "'Scan Local LAN (/24)' to auto-discover its new IP on port 8870!"
            ),
            details={"host": scope_host, "port": config_port, "ssid": clean_ssid, "status": status_line},
        )

    return ProvisioningResult(
        success=False,
        message=f"Unexpected response from {scope_host}:{config_port}: {status_line or '(empty)'}",
        details={"host": scope_host, "port": config_port, "status": status_line},
    )
