# PROTOCOL_WIFI_MICO.md — Hantek iDSO1070A WiFi Transport, Bonjour & MiCO Provisioning Protocol

Networking, discovery, and provisioning protocol specification for the **MXCHIP `EMW3162-P`** WiFi daughterboard (`T77H497 REV.0`, Broadcom BCM43362 + STM32F205 running **`MICO_SPP_2_1`**) on the Hantek iDSO1070A / Voltcraft DSO.

- **Related documentation:**
  - [PROTOCOL_OSCILLOSCOPE.md](PROTOCOL_OSCILLOSCOPE.md) — Binary oscilloscope wire protocol carried inside TCP port `8870` (and USB CDC)
  - [HARDWARE.md](HARDWARE.md) — Daughterboard hardware details and internal 921.6 kbps UART link
- **Python implementation:**
  - [src/core/device/platforms/wifi_tcp.py](../src/core/device/platforms/wifi_tcp.py) — TCP SPP socket transport & auto-reconnect backend
  - [src/core/device/wifi_discovery.py](../src/core/device/wifi_discovery.py) — Bonjour discovery, handshake probing, and MiCO HTTP STA provisioning
  - [src/gui/wifi_setup.py](../src/gui/wifi_setup.py) — WiFi Setup & provisioning dialog

---

## 1. WiFi TCP SPP Streaming Transport (Port `8870`)

The `EMW3162-P` bridges raw bytes transparently between TCP port **`8870`** and the internal STM32F205/FPGA binary oscilloscope protocol ([PROTOCOL_OSCILLOSCOPE.md](PROTOCOL_OSCILLOSCOPE.md)).

- **Streaming Endpoint:**
  - Direct AP mode: `192.168.1.1:8870`
  - Station (Router) mode: `<dhcp-or-reserved-ip>:8870` (e.g. `192.168.0.175:8870`)
- **Recommended Socket Options (`wifi_tcp.py`):**
  - `TCP_NODELAY = 1` (disables Nagle buffering for 4-byte commands)
  - `SO_KEEPALIVE = 1`, `TCP_KEEPALIVE = 10` (macOS, detects half-open WiFi drops quickly)
  - `SO_RCVBUF = 65536`
  - `connect_timeout = 3.0 s`, `read_timeout = 0.2 s`
- **Keepalive & Auto-Reconnect (`idso1070_session.py`):**
  - While paused (`running = False`), sends `57 03 00 00` (battery read) every **4.0 s** to keep the TCP link and board idle timer alive.
  - While streaming, polls `57 03 00 00` every **10.0 s** mid-stream (~8.5 ms RTT, non-disruptive).
  - On any `OSError` / peer disconnect, closes the dead socket and transparently reconnects every **1.5 s**, re-running the full handshake + EEPROM read + FPGA configuration automatically.
- **LwIP Concurrency Caution:** The STM32F205 LwIP stack has a small TCP PCB table and effectively serves a single active oscilloscope streaming client at a time. Avoid high-concurrency port scans against the scope IP; keep probe concurrency low (`<= 8` workers) and avoid rapid connect/close bursts right before starting a stream.

---

## 2. Bonjour / mDNS Service Discovery (`_easylink._tcp.local.`)

When `"Bonjour": true` is enabled on the EMW3162, the scope advertises its streaming endpoint automatically in both Direct (AP) and Station (Router) modes:

- **Service Type:** `_easylink._tcp.local.`
- **Instance Name:** `EMW3162 Module#<LAST6MAC>` (e.g., `EMW3162 Module#777C11`)
- **Resolved SRV Record:** `EMW3162 Module#777C11.local.:8870`
- **TXT Record:**
  ```text
  MAC=C8:93:46:77:7C:11
  Firmware Rev=MICO_SPP_2_1
  Hardware Rev=3162
  MICO OS Rev=31620002.017
  Model=EMW3162
  Protocol=com.mxchip.spp
  Manufacturer=MXCHIP.160106
  Seed=0
  ```
- **macOS CLI equivalents:**
  ```bash
  dns-sd -B _easylink._tcp local.
  dns-sd -L "EMW3162 Module#777C11" _easylink._tcp local.
  ```

---

## 3. MXCHIP MiCO HTTP/JSON Configuration API (Port `8000`)

The EMW3162 runs MXCHIP **`MICO_SPP_2_1`** with an embedded HTTP/JSON configuration server on **TCP port `8000`**.

> **Availability note:** In Direct AP mode (`192.168.1.1`), port `8000` stays open continuously. In Station (Router) mode, port `8000` is typically only open for **~10–15 seconds immediately after boot**, while streaming port `8870` remains open continuously. `GET /` closes the socket with 0 bytes—only `/config-read` and `/config-write` are handled.

### 3.1 Reading Configuration (`GET /config-read`)

```http
GET /config-read HTTP/1.1
Host: 192.168.1.1:8000
Connection: close
```

Returns `HTTP/1.1 200 OK` (`Content-Type: application/json`) with the full MiCO config tree. *(Uninitialized flash strings may contain raw `0xFF` bytes; decode with `errors="replace"` before `json.loads()`.)*

Key configuration groups:
- **`MICO SYSTEM`:** `Device Name` (RW), `Bonjour` (RW), `RF power save` (RW), `MCU power save` (RW), `Detail` (RO: `Firmware Rev.`, `Hardware Rev.`, `MICO OS Rev.`, `RF Driver Rev.`, `BSSID`, `Channel`, `Security`, `PMK`)
- **`WLAN`:** `Wi-Fi` (RW, target STA SSID), `Password` (RW), `DHCP` (RW), `IP address` (RW), `Net Mask` (RW), `Gateway` (RW), `DNS Server` (RW)
- **`SPP Remote Server`:** `Connect SPP Server` (RW), `SPP Server` (RW, factory default `192.168.2.254`), `SPP Server Port` (RW, `8080`)
- **`MCU IOs`:** `Baurdrate` (RW, `921600`, options `[9600, 19200, 38400, 57600, 115200, 921600]`)

### 3.2 Writing Station-Mode Config (`POST /config-write`)

```http
POST /config-write HTTP/1.1
Host: 192.168.1.1:8000
Content-Type: application/json
Content-Length: <len>
Connection: close

{
  "Wi-Fi": "<TARGET_SSID>",
  "Password": "<TARGET_PASSWORD>",
  "DHCP": true,
  "Bonjour": true,
  "RF power save": false,
  "MCU power save": false,
  "Connect SPP Server": false
}
```

- **Response:** `HTTP/1.1 200 OK` (empty body), followed by an **automatic EMW3162 reboot** (~11 seconds until it joins the target router via DHCP).
- **Critical Stability Flag:** Always set **`"Connect SPP Server": false`**. Leaving it `true` causes the EMW3162 to continuously attempt outbound TCP connections to the factory default `192.168.2.254:8080`, exhausting LwIP sockets and destabilizing Station-mode connections.

---

## 4. AP & Router (Station-Mode) Stability Checklist

- **Default Direct AP:** SSID `IDSO_<LAST6MAC>` (e.g. `IDSO_777C11`), password `1234567890`, scope IP `192.168.1.1`, client IP `192.168.1.2`.
- **2.4 GHz Only:** The BCM43362 (`RF Driver 5.90.230.10`) supports 2.4 GHz 802.11 b/g/n only.
- **WPA2 Security:** Prefer **WPA2 (CCMP/AES)** without PMF (802.11w) or WPA3-transition if an older driver rejects the 4-way handshake.
- **Fixed Channel & DHCP Reservation:** Pin a fixed 2.4 GHz channel (`1`, `6`, or `11`) and reserve the scope's IPv4 address in the router (e.g. `192.168.0.175`) so `.venv/bin/python3 main.py --wifi 192.168.0.175:8870` connects directly every time.
- **Battery Power Save:** Keep `"RF power save": false` and `"MCU power save": false` for low-latency waveform streaming; use the oscilloscope's `57 06 00 00` command ([PROTOCOL_OSCILLOSCOPE.md](PROTOCOL_OSCILLOSCOPE.md) §4) to disable hardware auto power-off during unattended WiFi captures.
