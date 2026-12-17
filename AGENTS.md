# AGENTS.md — DSO-VOLTCRAFT Developer & AI Agent Guide

## Architecture Overview

`DSO-VOLTCRAFT` is a cross-platform (Windows, Linux, macOS) modular Tkinter oscilloscope application for the Hantek iDSO1070 / iDSO1070A / Voltcraft DSO, built around a plugin-first architecture:

- **Application Shell (`src/gui/app.py`)**: `ScopeApp(tk.Tk)` initializes `AppContext`, builds the three dynamic layout zones (`left_sidebar`, `main_content`, `bottom_bar`), and mounts every registered `SystemComponent`.
- **Event-Driven Core (`src/core/events.py`)**: `EventBus` provides synchronous `subscribe`, `unsubscribe`, `publish`, and `pipeline` (sequential transform chain) primitives.
- **Pluggable Components (`src/core/plugin_base.py`)**: All built-in UI panels (`src/core/components/`) and external plugins (`plugins/`) implement `SystemComponent`:
  - `on_load(context)` — initialize state and subscribe to `context.event_bus`.
  - `get_ui(parent_widget, zone)` — return a widget for `'left_sidebar'`, `'main_content'`, or `'bottom_bar'`, or `None`.
  - `on_unload(context)` — unsubscribe and release resources on shutdown.
- **Transport Architecture (`src/core/device_manager.py`)**: Active transports are **WiFi TCP** (`'wifi'`, default) and **Simulator** (`'sim'`). The macOS-specific USB CDC backend (`src/core/device/platforms/macos_usb.py`) is intentionally retained for reference but **deactivated** in the application so that Windows, Linux, and macOS users need only `numpy` and standard-library `tkinter`/`socket` with zero USB driver dependencies.

## Folder Structure

```text
DSO-VOLTCRAFT/
├── main.py                                  # CLI entry point (--wifi, --sim, --debug)
├── requirements.txt                         # numpy>=2.0 (cross-platform, stdlib sockets/Tkinter)
├── VERSION                                  # Application version string
├── README.md                                # User-facing documentation & preview
├── AGENTS.md                                # This developer & AI agent guide
├── _ASSETS/
│   └── screenshot_01.png                    # Preview screenshot referenced by README.md
├── docs/
│   ├── HARDWARE.md                          # PCB teardown, IC map & bottleneck analysis
│   ├── PROTOCOL_OSCILLOSCOPE.md             # 4B/509B binary oscilloscope wire protocol
│   └── PROTOCOL_WIFI_MICO.md                # EMW3162-P WiFi TCP, Bonjour & MiCO HTTP API
├── plugins/
│   ├── __init__.py
│   ├── measurements/
│   │   └── __init__.py                      # MeasurementsPlugin (Vpp, Vrms, Vmin, Vmax, Freq)
│   └── trace_smoothing/
│       ├── __init__.py                      # TraceSmoothingPlugin (per-channel smoothing & CRT phosphor)
│       ├── algorithms.py                    # Moving Avg, Gaussian, Savitzky-Golay, Median, EMA
│       └── phosphor.py                      # CRT luminescent persistence buffer & canvas glow renderer
├── src/
│   ├── core/
│   │   ├── app_context.py                   # AppContext, service registry, plugin loader, 30 Hz update loop
│   │   ├── device_manager.py                # ScopeDeviceManager ('wifi' and 'sim' modes)
│   │   ├── events.py                        # EventBus (pub/sub + pipeline)
│   │   ├── plugin_base.py                   # SystemComponent ABC
│   │   ├── processor.py                     # Voltage scaling, trigger alignment & Lanczos-sinc resampling
│   │   ├── components/
│   │   │   ├── __init__.py
│   │   │   ├── device_controls.py           # DeviceControlsComponent ('left_sidebar')
│   │   │   ├── scope_renderer.py            # ScopeRendererComponent ('main_content')
│   │   │   └── status_console.py            # StatusConsoleComponent ('bottom_bar')
│   │   ├── device/
│   │   │   ├── __init__.py
│   │   │   ├── base.py                      # BaseDeviceBackend ABC
│   │   │   ├── battery.py                   # BatteryTracker & Li-ion voltage/ETA estimation
│   │   │   ├── idso1070_session.py          # Shared streaming session, ACK/retry & keepalive
│   │   │   ├── wifi_discovery.py            # Bonjour (_easylink._tcp), probing & MiCO provisioning
│   │   │   └── platforms/
│   │   │       ├── __init__.py
│   │   │       ├── wifi_tcp.py              # WiFiTCPBackend (primary hardware transport, port 8870)
│   │   │       ├── simulator.py             # SimulatorDeviceBackend (--sim mode)
│   │   │       └── macos_usb.py             # MacOSUSBBackend (macOS-specific, deactivated in app)
│   │   └── protocol/
│   │       ├── __init__.py
│   │       └── idso1070.py                  # Command encoder, 509B decoder, EEPROM cal & Roll buffer
│   ├── gui/
│   │   ├── app.py                           # ScopeApp window & zone mounting
│   │   ├── menu.py                          # File / View / Help menus
│   │   ├── about.py                         # About dialog
│   │   ├── wifi_setup.py                    # WiFi discovery & MiCO STA provisioning dialog
│   │   └── components/                      # Reusable ttk widget wrappers (containers, controls)
│   └── utils/
│       ├── constants.py                     # WiFi defaults, TIMEBASES, VOLT_DIVS, CAPTURE_MODES, DEFAULT_PARAMS
│       └── functions.py                     # compute_measurements, save/load NPZ, export CSV
└── tests/
    ├── __init__.py
    ├── test_battery.py
    ├── test_functions.py
    ├── test_processor.py
    ├── test_protocol.py
    ├── test_roll_capture.py
    ├── test_trace_smoothing.py
    └── test_wifi_backend.py
```

## Contracts

### `AppContext`
- `context.event_bus` (aliased as `context.events`): `EventBus` instance (`subscribe`, `unsubscribe`, `publish`, `pipeline`).
- `context.get_service('scope')`: `ScopeDeviceManager` exposing `mode`, `sim_mode`, `set_mode(mode)`, `set_simulator(enabled)`, `add_wifi_endpoint(endpoint)`, `get_device_names()`, `start(device_id)`, `stop()`, `configure(params)`, `get_latest_waveform()`, `get_battery_info()`, `set_auto_power_off(enabled)`, and `get_device_info()`.
- `context.state['params']`: mutable `dict` initialized from `DEFAULT_PARAMS` (`src.utils.constants`).
- `context.state['frozen_waveform']`: `dict | None` for paused/loaded captures.
- `context.state['battery']`: `dict | None` with latest battery telemetry (`level`, `voltage_est`, `status`, `eta_minutes`).
- `context.state['transport_mode']`: active transport mode string (`'wifi'` or `'sim'`).

### Key Event Topics
- `'RAW_WAVEFORM_PIPELINE'`: sequential transform chain run by `AppContext._update_loop()` (`event_bus.pipeline('RAW_WAVEFORM_PIPELINE', waveform, raw=raw_snapshot)`) before publishing `'WAVEFORM_READY'`. Stages must treat the input dict and arrays as immutable (return a shallow copy with new arrays when transforming).
- `'WAVEFORM_READY'`: payload dict:
  ```python
  {
      "ch1": np.ndarray | None,
      "ch2": np.ndarray | None,
      "sample_rate": float,
      "timebase_s": float,
      "vdiv_ch1": float,
      "vdiv_ch2": float,
      "trigger_level": float,
      "timestamp": float,
      "source": str,
  }
  ```
- `'OVERLAY_DRAW'`: published by `ScopeRendererComponent` after drawing traces (`{"canvas": tk.Canvas, "width": int, "height": int, "waveform": dict | None}`) so plugins can draw custom canvas overlays.
- `'PARAMS_CHANGED'`: published by `DeviceControlsComponent` with the updated `params` dict after calling `scope.configure(params)`.
- `'BATTERY_UPDATED'`: published by `AppContext` when battery telemetry changes (`dict | None`).
- `'TRANSPORT_MODE_CHANGED'` / `'DEVICES_UPDATED'`: published by `AppContext` when switching between `'wifi'` and `'sim'`.
- `'LOG_MESSAGE'`: string or `{"level": str, "message": str}` consumed by `StatusConsoleComponent`.

## Hardware & Transport Notes

- **WiFi TCP (Primary, Cross-Platform):** Streams the binary iDSO1070A protocol over TCP port `8870` (`192.168.1.1:8870` in Direct AP mode, or `<lan-ip>:8870` in Router/Station mode). MiCO HTTP configuration runs on TCP port `8000`. See [`docs/PROTOCOL_WIFI_MICO.md`](docs/PROTOCOL_WIFI_MICO.md) and [`docs/PROTOCOL_OSCILLOSCOPE.md`](docs/PROTOCOL_OSCILLOSCOPE.md).
- **USB Serial (Deactivated, macOS-Specific Reference):** `src/core/device/platforms/macos_usb.py` targets `VID = 0x0483, PID = 0x5740` (`/dev/cu.usbmodem*`) via `pyserial`. Do not import it from core startup paths so the app remains dependency-free and portable across Windows, Linux, and macOS.
- **Simulator Mode:** Always use `--sim` when developing or verifying UI/DSP changes without physical hardware attached.

## Running & Testing

```bash
# Run in simulator mode (no hardware required)
.venv/bin/python3 main.py --sim

# Run in WiFi mode (default)
.venv/bin/python3 main.py --wifi 192.168.1.1:8870

# Run full unit test suite
.venv/bin/python3 -m unittest discover -s tests -v
```
