# DSO-VOLTCRAFT

Cross-platform, plugin-driven Python/Tkinter oscilloscope viewer for the **Hantek iDSO1070 / iDSO1070A / Voltcraft DSO** — running natively on **Windows, Linux, and macOS** over **WiFi TCP** (no proprietary drivers required).

![DSO-VOLTCRAFT Preview](_ASSETS/screenshot_01.png)

## Why WiFi Instead of USB?

WiFi TCP (`port 8870`) is the primary and recommended transport for the iDSO1070A, and USB features are intentionally deactivated in the application:

- **Faster, smoother transfer speed:** The scope's USB port is wired to the STM32F205's internal 12 Mbps Full-Speed (`USB_OTG_FS`) PHY behind a Virtual COM Port wrapper, which adds OS serial driver latency and bottlenecks waveform throughput. Over WiFi TCP, the `EMW3162-P` module streams raw 509-byte frames directly over a low-latency `TCP_NODELAY` socket with automatic reconnection.
- **Electrical (galvanic) isolation:** Running the oscilloscope from its internal 18650 Li-ion battery over WiFi completely decouples the probe ground from your computer's USB ground — eliminating ground loops and protecting your PC when probing floating or non-earth-referenced circuits.
- **Zero-driver cross-platform compatibility:** Pure Python standard-library sockets work identically on **Windows, Linux, and macOS** without `pyserial`, `pyusb`, `libusb`, or OS-specific CDC-ACM drivers.

> **Developer note:** The macOS-specific USB CDC backend is retained in [`src/core/device/platforms/macos_usb.py`](src/core/device/platforms/macos_usb.py) for reference, but is not loaded or imported by the application.

## Features

- **Dark 10×8 Graticule Canvas:** Live CH1 (yellow) and CH2 (cyan) traces, trigger level marker, HUD status bar, and battery indicator.
- **WiFi TCP & Discovery:** Connects in Direct AP mode (`192.168.1.1:8870`) or Router/Station mode (`<ip>:8870`), with built-in **WiFi Setup** dialog for Bonjour/mDNS discovery, subnet probing, and MXCHIP MiCO STA provisioning.
- **Full Oscilloscope Controls:** Per-channel enable, V/div, AC/DC/GND coupling, vertical offset, timebase selection, trigger source/mode/edge/level, and Run / Stop / Single acquisition.
- **Slow-Timebase Roll Capture:** `Auto` / `Normal` / `Roll` capture modes for smooth scrolling waveforms at slow timebases (`≥ 50 ms/div`).
- **Modular Plugin System:**
  - **Measurements (`plugins/measurements`):** Live CH1/CH2 `Vpp`, `Vrms`, `Vmin`, `Vmax`, and `Freq` readouts.
  - **Trace Smoothing & CRT Phosphor (`plugins/trace_smoothing`):** Per-channel Moving Average, Gaussian, Savitzky-Golay, Median, and EMA filters plus luminescent CRT persistence glow.
- **Built-in Waveform Simulator (`--sim`):** Develop, explore, and test without physical hardware attached.
- **Capture Export & Replay:** Save/reload raw captures in `.npz` format and export waveforms to `.csv`.

## Requirements

- **Python 3.10+** with **Tkinter** (included with standard Python installers on Windows and macOS; on Debian/Ubuntu install `python3-tk`)
- **`numpy>=2.0`** (the only third-party Python dependency)

## Quick Start

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Usage

```bash
# Launch in WiFi mode (default — use "WiFi Setup..." to discover or provision your scope)
python main.py

# Launch directly targeting a known WiFi endpoint (Direct AP or Router IP)
python main.py --wifi 192.168.1.1:8870

# Launch in simulator mode (no hardware required)
python main.py --sim

# Enable verbose debug logging
python main.py --sim --debug
```

*(On macOS/Linux, use `python3` if `python` is not aliased inside your virtual environment.)*

## Connecting Over WiFi

1. **Direct AP Mode:** Power on the iDSO1070A, connect your computer to the scope's WiFi hotspot, and connect to `192.168.1.1:8870`.
2. **Router (Station) Mode:** Click **WiFi Setup...** in the Device panel while connected to the scope's AP to provision your router SSID/password via the MiCO HTTP API (`port 8000`). Once rebooted onto your LAN, use **WiFi Setup...** to discover the scope's IP automatically or enter `<ip>:8870` directly.

## Project Structure

```text
DSO-VOLTCRAFT/
├── main.py                              # CLI entry point (--wifi, --sim, --debug)
├── requirements.txt                     # Cross-platform dependencies (numpy)
├── VERSION                              # Application version
├── LICENSE                              # MIT License
├── AGENTS.md                            # Developer & AI agent architecture guide
├── _ASSETS/
│   ├── screenshot_01.png                # Application preview screenshot
│   └── circuit_board_50MP.jpg           # High-resolution iDSO1070A PCB teardown photo
├── docs/
│   ├── PROTOCOL_OSCILLOSCOPE.md         # 4B/509B binary oscilloscope wire protocol
│   ├── PROTOCOL_WIFI_MICO.md            # EMW3162-P WiFi TCP, Bonjour & MiCO HTTP API
│   └── HARDWARE.md                      # PCB teardown, IC map & hardware notes
├── plugins/
│   ├── measurements/                    # Automated CH1/CH2 waveform measurements
│   └── trace_smoothing/                 # Per-channel smoothing filters & CRT phosphor
├── src/
│   ├── core/                            # EventBus, AppContext, protocol, device backends & UI components
│   ├── gui/                             # ScopeApp shell, menus, WiFi setup & ttk widgets
│   └── utils/                           # Constants, measurements math & NPZ/CSV I/O
└── tests/                               # Unit test suite (protocol, WiFi, roll, battery, smoothing)
```

## Documentation

- [**AGENTS.md**](AGENTS.md) — Architecture overview, plugin contracts, event topics, and AI agent guidelines
- [**docs/PROTOCOL_OSCILLOSCOPE.md**](docs/PROTOCOL_OSCILLOSCOPE.md) — Binary command & 509-byte response framing specification
- [**docs/PROTOCOL_WIFI_MICO.md**](docs/PROTOCOL_WIFI_MICO.md) — WiFi TCP SPP transport, Bonjour discovery, and MiCO provisioning
- [**docs/HARDWARE.md**](docs/HARDWARE.md) — iDSO1070A PCB teardown, IC map, and hardware bottlenecks

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## References & Acknowledgments

- **[hhornbacher/idso1070-protocol](https://github.com/hhornbacher/idso1070-protocol)** — Primary reference for the Hantek iDSO1070 wire protocol (`Packet.h`, `IDSO1070.h`, `enums.h`, and `USBConnector.h`/`USBConnector.cxx`), framing constants, and command enums.
- **Live Hardware Verification (`IDS01070A V1.08`)** — Extended register bitmasks, EEPROM calibration layout, roll-mode timing, and ACK/retry behavior independently verified against live hardware captures and documented in [`docs/PROTOCOL_OSCILLOSCOPE.md`](docs/PROTOCOL_OSCILLOSCOPE.md).
- **MXCHIP `EMW3162-P` / `MICO_SPP_2_1` (MiCO OS)** — WiFi TCP SPP bridge (`port 8870`), `_easylink._tcp` Bonjour/mDNS discovery, and HTTP/JSON STA provisioning API (`port 8000`) documented in [`docs/PROTOCOL_WIFI_MICO.md`](docs/PROTOCOL_WIFI_MICO.md).
- **[NumPy](https://numpy.org/)** — Core numerical processing for voltage scaling, Lanczos-sinc resampling, automated waveform measurements, and trace smoothing filters.

## License

This project is licensed under the [MIT License](LICENSE).

