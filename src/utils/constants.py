"""Hardware constants, oscilloscope scale tables, and default parameters."""

from __future__ import annotations

USB_VID: int = 0x0483
USB_PID: int = 0x5740

# WiFi TCP transport defaults (Hantek iDSO1070 / iDSO1070A MXCHIP EMW3162 MICO_SPP_2_1)
WIFI_DEFAULT_HOST: str = "192.168.1.1"
WIFI_DEFAULT_PORT: int = 8870
WIFI_CONFIG_PORT: int = 8000
WIFI_CANDIDATE_HOSTS: tuple[str, ...] = (
    "192.168.1.1",
    "10.10.100.254",
    "192.168.10.1",
)
WIFI_CANDIDATE_PORTS: tuple[int, ...] = (
    8870,
    8080,
    8899,
    5000,
    6000,
)
WIFI_CONNECT_TIMEOUT_S: float = 3.0
WIFI_READ_TIMEOUT_S: float = 0.2
WIFI_RECV_BUFFER_SIZE: int = 65536

# (label, seconds_per_div, dual_channel_sample_rate_hz)
# Hardware ADC clock is 100 MHz / (freq_div + 1) for >= 500ns/div and 125 MHz
# (SAMPLE_RATE bit 0 = 1) for <= 200ns/div. Single-channel <= 1us/div doubles
# the rate via interleaved ADC mode (200 MSa/s at 500ns..1us, 250 MSa/s <= 200ns).
TIMEBASES: list[tuple[str, float, float]] = [
    ("5ns/div", 5e-9, 125e6),
    ("10ns/div", 10e-9, 125e6),
    ("20ns/div", 20e-9, 125e6),
    ("50ns/div", 50e-9, 125e6),
    ("100ns/div", 100e-9, 125e6),
    ("200ns/div", 200e-9, 125e6),
    ("500ns/div", 500e-9, 100e6),
    ("1us/div", 1e-6, 100e6),
    ("2us/div", 2e-6, 100e6),
    ("5us/div", 5e-6, 50e6),
    ("10us/div", 10e-6, 20e6),
    ("20us/div", 20e-6, 10e6),
    ("50us/div", 50e-6, 4e6),
    ("100us/div", 100e-6, 2e6),
    ("200us/div", 200e-6, 1e6),
    ("500us/div", 500e-6, 400e3),
    ("1ms/div", 1e-3, 200e3),
    ("2ms/div", 2e-3, 100e3),
    ("5ms/div", 5e-3, 40e3),
    ("10ms/div", 10e-3, 20e3),
    ("20ms/div", 20e-3, 10e3),
    ("50ms/div", 50e-3, 4e3),
    ("100ms/div", 100e-3, 2e3),
    ("200ms/div", 200e-3, 1e3),
    ("500ms/div", 500e-3, 400.0),
    ("1s/div", 1.0, 200.0),
    ("2s/div", 2.0, 100.0),
]

# (label, volts_per_div)
VOLT_DIVS: list[tuple[str, float]] = [
    ("10mV", 0.01),
    ("20mV", 0.02),
    ("50mV", 0.05),
    ("100mV", 0.1),
    ("200mV", 0.2),
    ("500mV", 0.5),
    ("1V", 1.0),
    ("2V", 2.0),
    ("5V", 5.0),
]

COUPLING_MODES: list[str] = ["DC", "AC", "GND"]
TRIGGER_MODES: list[str] = ["Auto", "Normal", "Single"]
TRIGGER_EDGES: list[str] = ["Rising", "Falling"]
CAPTURE_MODES: list[str] = ["Auto", "Normal", "Roll"]
ROLL_AUTO_THRESHOLD_S: float = 0.05  # >= 50 ms/div auto-enters Roll in "Auto" mode

DEFAULT_PARAMS: dict[str, object] = {
    "timebase": "1ms/div",
    "capture_mode": "Auto",
    "ch1_enabled": True,
    "ch1_vdiv": "1V",
    "ch1_coupling": "DC",
    "ch1_offset": 0.0,
    "ch2_enabled": True,
    "ch2_vdiv": "1V",
    "ch2_coupling": "DC",
    "ch2_offset": 0.0,
    "trigger_source": "CH1",
    "trigger_mode": "Auto",
    "trigger_edge": "Rising",
    "trigger_level": 0.0,
    "running": True,
}
