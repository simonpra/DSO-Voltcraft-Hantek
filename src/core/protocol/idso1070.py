"""Hantek IDSO1070 / iDSO1070A / Voltcraft DSO wire protocol encoder and decoder.

Matches the official iDSO1070A binary protocol (see ``docs/PROTOCOL_OSCILLOSCOPE.md``) verified
against the decompiled Android APK (``v0.56.9``) and live hardware probing over
USB VCP and WiFi TCP.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

import numpy as np

from src.utils.constants import ROLL_AUTO_THRESHOLD_S, TIMEBASES, USB_PID, USB_VID, VOLT_DIVS

# ---------------------------------------------------------------------------
# Serial port parameters (from USBConnector.h / USBConnector.cxx)
# ---------------------------------------------------------------------------
SERIAL_BAUDRATE: int = 4_000_000  # USBConnector::USBSerialSpeed = B4000000
SERIAL_FALLBACK_BAUDRATE: int = 115_200
SERIAL_BYTESIZE: int = 8  # CS8
SERIAL_PARITY: str = "N"  # ~(PARENB | PARODD)
SERIAL_STOPBITS: int = 1  # ~CSTOPB
SERIAL_TIMEOUT_S: float = 0.5  # VMIN = 0, VTIME = 5 (0.5 s)
SERIAL_WRITE_TIMEOUT_S: float = 0.5
SERIAL_XONXOFF: bool = False  # ~(IXON | IXOFF | IXANY)
SERIAL_RTSCTS: bool = False  # ~CRTSCTS
SERIAL_DSRDTR: bool = False
SERIAL_RAW_BUFFER_LENGTH: int = 64 * 1024  # Connector::RawBufferLength

SERIAL_SETTINGS: dict[str, Any] = {
    "baudrate": SERIAL_BAUDRATE,
    "bytesize": SERIAL_BYTESIZE,
    "parity": SERIAL_PARITY,
    "stopbits": SERIAL_STOPBITS,
    "timeout": SERIAL_TIMEOUT_S,
    "write_timeout": SERIAL_WRITE_TIMEOUT_S,
    "xonxoff": SERIAL_XONXOFF,
    "rtscts": SERIAL_RTSCTS,
    "dsrdtr": SERIAL_DSRDTR,
}

# ---------------------------------------------------------------------------
# Framing and ADC geometry constants (from Packet.h / IDSO1070.h)
# ---------------------------------------------------------------------------
COMMAND_SIZE: int = 4
PACKET_SIZE: int = 509
HEADER_SIZE: int = 7
PAYLOAD_SIZE: int = 501  # bytes[7:508]; byte[508] is END_MAGIC (0xCE)
HEADER_MAGIC: bytes = b"\xff\x01"
END_MAGIC: int = 0xCE

SAMPLES_PER_PACKET: int = 500
DEFAULT_MEMORY_DEPTH: int = 2000
HDIV_5US_MEMORY_DEPTH: int = 2500
DEVICE_MEMORY_DEPTH: int = 6 * 1024

EEPROM_MIN_PAGE: int = 0
EEPROM_MAX_PAGE: int = 77
EEPROM_DATA_SIZE: int = 100
EEPROM_STARTUP_PAGES: tuple[int, ...] = (0, 4, 5, 7, 8, 9, 10, 11, 12, 16)

MIN_SAMPLE: int = 8
MAX_SAMPLE: int = 248
CENTER_SAMPLE: int = 128
ADC_ACTIVE_SPAN: int = MAX_SAMPLE - MIN_SAMPLE  # 240 counts across 8 divs
VERTICAL_DIVISIONS: int = 8
HORIZONTAL_DIVISIONS: int = 10
COUNTS_PER_DIV: float = ADC_ACTIVE_SPAN / VERTICAL_DIVISIONS  # 30.0 counts/div
MAX_PWM: int = 4095


# ---------------------------------------------------------------------------
# Protocol enums (from enums.h)
# ---------------------------------------------------------------------------
class CommandType(IntEnum):
    """Top-level IDSO1070 command category byte (byte 0 of 4-byte command)."""

    FPGA = 0x55
    STATE = 0x57
    CONTROL = 0xAA
    EEPROM = 0xEE


class CommandCode(IntEnum):
    """FPGA command codes used with ``CommandType.FPGA`` (0x55)."""

    FORCE_TRIGGER = 0x01
    TRIGGER_MODE = 0x02
    SET_RELAY = 0x03
    CHANNEL_SELECTION = 0x04
    TRIGGER_SOURCE = 0x05
    CHANNEL_VOLTS_DIV_125 = 0x06
    PRE_TRIGGER_LENGTH = 0x07
    POST_TRIGGER_LENGTH = 0x08
    RAM_START_POSITION = 0x09
    RESERVED_DATA_OUTPUT = 0x0A
    CH1_PWM = 0x0B
    CH2_PWM = 0x0C
    TRIGGER_PWM = 0x0D
    LOGIC_ANALYZER_1 = 0x0E
    LOGIC_ANALYZER_2 = 0x0F
    LOGIC_ANALYZER_3 = 0x10
    SAMPLE_RATE = 0x11
    FREQ_DIV_LOW = 0x12
    FREQ_DIV_HIGH = 0x13
    SERIAL_BAUD_RATE = 0x14
    RAM_CHANNEL_SELECTION = 0x15
    READ_RAM_COUNT = 0x16


class ControlSubCode(IntEnum):
    """Sub-commands used with ``CommandType.CONTROL`` (0xAA)."""

    READ_FPGA_VERSION = 0x02
    START_SAMPLING = 0x04


class StateSubCode(IntEnum):
    """Sub-commands used with ``CommandType.STATE`` (0x57)."""

    READ_BATTERY_LEVEL = 0x03
    READ_ARM_VERSION = 0x04
    ENABLE_AUTO_POWER_OFF = 0x05
    DISABLE_AUTO_POWER_OFF = 0x06


class TimeBase(IntEnum):
    """Hardware frequency-divider codes for horizontal timebase."""

    HDIV_2uS = 0
    HDIV_5uS = 1
    HDIV_10uS = 4
    HDIV_20uS = 9
    HDIV_50uS = 24
    HDIV_100uS = 49
    HDIV_200uS = 99
    HDIV_500uS = 249
    HDIV_1mS = 499
    HDIV_2mS = 999
    HDIV_5mS = 2499
    HDIV_10mS = 4999
    HDIV_20mS = 9999
    HDIV_50mS = 24999
    HDIV_100mS = 49999
    HDIV_200mS = 99999
    HDIV_500mS = 249999
    HDIV_1S = 499999
    HDIV_2S = 999999
    HDIV_5S = 2499999
    HDIV_10S = 4999999
    HDIV_20S = 9999999
    HDIV_50S = 24999999
    HDIV_100S = 49999999
    HDIV_200S = 99999999
    HDIV_500S = 249999999


class VoltageDiv(IntEnum):
    """Vertical sensitivity indices matching EEPROM calibration table."""

    VDIV_10mV = 0
    VDIV_20mV = 1
    VDIV_50mV = 2
    VDIV_100mV = 3
    VDIV_200mV = 4
    VDIV_500mV = 5
    VDIV_1V = 6
    VDIV_2V = 7
    VDIV_5V = 8


class InputCoupling(IntEnum):
    """Channel input coupling selection."""

    AC = 0
    DC = 1
    GND = 2


class CaptureMode(IntEnum):
    """Acquisition mode."""

    ROLL = 0
    SCAN = 1
    NORMAL = 2


class ScopeMode(IntEnum):
    """Analog oscilloscope vs. digital logic analyzer mode."""

    ANALOG = 0
    DIGITAL = 1


class ChannelSelector(IntEnum):
    """Analog input channel identifier."""

    CH1 = 0
    CH2 = 1


class TriggerChannel(IntEnum):
    """Trigger source selection."""

    CH1 = 0
    CH2 = 1
    EXT = 2
    EXT10 = 3
    ALT = 4


class TriggerMode(IntEnum):
    """Trigger sweep mode."""

    AUTO = 0
    NORMAL = 1
    SINGLE = 2


class TriggerSlope(IntEnum):
    """Trigger edge polarity."""

    RISING = 0
    FALLING = 1


# ---------------------------------------------------------------------------
# UI label <-> enum mapping tables
# ---------------------------------------------------------------------------
TIMEBASE_LABEL_TO_ENUM: dict[str, TimeBase] = {
    "5ns/div": TimeBase.HDIV_2uS,
    "10ns/div": TimeBase.HDIV_2uS,
    "20ns/div": TimeBase.HDIV_2uS,
    "50ns/div": TimeBase.HDIV_2uS,
    "100ns/div": TimeBase.HDIV_2uS,
    "200ns/div": TimeBase.HDIV_2uS,
    "500ns/div": TimeBase.HDIV_2uS,
    "1us/div": TimeBase.HDIV_2uS,
    "2us/div": TimeBase.HDIV_2uS,
    "5us/div": TimeBase.HDIV_5uS,
    "10us/div": TimeBase.HDIV_10uS,
    "20us/div": TimeBase.HDIV_20uS,
    "50us/div": TimeBase.HDIV_50uS,
    "100us/div": TimeBase.HDIV_100uS,
    "200us/div": TimeBase.HDIV_200uS,
    "500us/div": TimeBase.HDIV_500uS,
    "1ms/div": TimeBase.HDIV_1mS,
    "2ms/div": TimeBase.HDIV_2mS,
    "5ms/div": TimeBase.HDIV_5mS,
    "10ms/div": TimeBase.HDIV_10mS,
    "20ms/div": TimeBase.HDIV_20mS,
    "50ms/div": TimeBase.HDIV_50mS,
    "100ms/div": TimeBase.HDIV_100mS,
    "200ms/div": TimeBase.HDIV_200mS,
    "500ms/div": TimeBase.HDIV_500mS,
    "1s/div": TimeBase.HDIV_1S,
    "2s/div": TimeBase.HDIV_2S,
    "5s/div": TimeBase.HDIV_5S,
    "10s/div": TimeBase.HDIV_10S,
    "20s/div": TimeBase.HDIV_20S,
    "50s/div": TimeBase.HDIV_50S,
    "100s/div": TimeBase.HDIV_100S,
    "200s/div": TimeBase.HDIV_200S,
    "500s/div": TimeBase.HDIV_500S,
}

TIMEBASE_META: dict[str, tuple[float, float]] = {
    label: (sec_per_div, sample_rate) for label, sec_per_div, sample_rate in TIMEBASES
}

TIMEBASE_LABEL_TO_SECONDS: dict[str, float] = {
    **{label: sec_per_div for label, sec_per_div, _ in TIMEBASES},
    "1s/div": 1.0,
    "2s/div": 2.0,
    "5s/div": 5.0,
    "10s/div": 10.0,
    "20s/div": 20.0,
    "50s/div": 50.0,
    "100s/div": 100.0,
    "200s/div": 200.0,
    "500s/div": 500.0,
}

TIMEBASE_ENUM_TO_SECONDS: dict[TimeBase, float] = {
    TimeBase.HDIV_2uS: 2e-6,
    TimeBase.HDIV_5uS: 5e-6,
    TimeBase.HDIV_10uS: 10e-6,
    TimeBase.HDIV_20uS: 20e-6,
    TimeBase.HDIV_50uS: 50e-6,
    TimeBase.HDIV_100uS: 100e-6,
    TimeBase.HDIV_200uS: 200e-6,
    TimeBase.HDIV_500uS: 500e-6,
    TimeBase.HDIV_1mS: 1e-3,
    TimeBase.HDIV_2mS: 2e-3,
    TimeBase.HDIV_5mS: 5e-3,
    TimeBase.HDIV_10mS: 10e-3,
    TimeBase.HDIV_20mS: 20e-3,
    TimeBase.HDIV_50mS: 50e-3,
    TimeBase.HDIV_100mS: 100e-3,
    TimeBase.HDIV_200mS: 200e-3,
    TimeBase.HDIV_500mS: 500e-3,
    TimeBase.HDIV_1S: 1.0,
    TimeBase.HDIV_2S: 2.0,
    TimeBase.HDIV_5S: 5.0,
    TimeBase.HDIV_10S: 10.0,
    TimeBase.HDIV_20S: 20.0,
    TimeBase.HDIV_50S: 50.0,
    TimeBase.HDIV_100S: 100.0,
    TimeBase.HDIV_200S: 200.0,
    TimeBase.HDIV_500S: 500.0,
}

VDIV_LABEL_TO_ENUM: dict[str, VoltageDiv] = {
    label: VoltageDiv(idx) for idx, (label, _) in enumerate(VOLT_DIVS)
}

VDIV_ENUM_TO_VOLTS: dict[VoltageDiv, float] = {
    VoltageDiv(idx): volts for idx, (_, volts) in enumerate(VOLT_DIVS)
}

COUPLING_LABEL_TO_ENUM: dict[str, InputCoupling] = {
    "AC": InputCoupling.AC,
    "DC": InputCoupling.DC,
    "GND": InputCoupling.GND,
}

TRIGGER_MODE_LABEL_TO_ENUM: dict[str, TriggerMode] = {
    "Auto": TriggerMode.AUTO,
    "Normal": TriggerMode.NORMAL,
    "Single": TriggerMode.SINGLE,
}

TRIGGER_SLOPE_LABEL_TO_ENUM: dict[str, TriggerSlope] = {
    "Rising": TriggerSlope.RISING,
    "Falling": TriggerSlope.FALLING,
}

TRIGGER_SOURCE_LABEL_TO_ENUM: dict[str, TriggerChannel] = {
    "CH1": TriggerChannel.CH1,
    "CH2": TriggerChannel.CH2,
    "EXT": TriggerChannel.EXT,
    "EXT10": TriggerChannel.EXT10,
    "ALT": TriggerChannel.ALT,
}

_DEFAULT_PWM_PAIR: tuple[int, int] = (1048, 3048)


# ---------------------------------------------------------------------------
# Dataclasses for device calibration, configuration, and decoded packets
# ---------------------------------------------------------------------------
@dataclass
class DeviceCalibration:
    """Calibration PWM tables, interleaved LUTs, and metadata from device EEPROM/state."""

    ch1_pwm: list[tuple[int, int]] = field(default_factory=lambda: [_DEFAULT_PWM_PAIR] * 9)
    ch2_pwm: list[tuple[int, int]] = field(default_factory=lambda: [_DEFAULT_PWM_PAIR] * 9)
    trigger_inner_pwm: tuple[int, int, int, int] = (1048, 3048, 1048, 3048)
    trigger_ext_pwm: tuple[int, int] = _DEFAULT_PWM_PAIR
    ch1_interleave_swap_flag: int = 0
    ch2_interleave_swap_flag: int = 0
    ch1_interleave_lut: np.ndarray = field(default_factory=lambda: np.zeros(256, dtype=np.int8))
    ch2_interleave_lut: np.ndarray = field(default_factory=lambda: np.zeros(256, dtype=np.int8))
    auto_power_off: bool | None = None
    arm_version: str = ""
    fpga_version: str = ""
    user_name: str = ""
    product_name: str = ""
    battery_level: int = 0

    def trigger_bounds(self, channel: TriggerChannel) -> tuple[int, int]:
        """Return ``(bottom_pwm, top_pwm)`` for ``channel``."""
        if channel == TriggerChannel.CH2:
            return self.trigger_inner_pwm[2], self.trigger_inner_pwm[3]
        if channel in (TriggerChannel.EXT, TriggerChannel.EXT10):
            lo, hi = self.trigger_ext_pwm
            if 0 <= lo <= MAX_PWM and 0 <= hi <= MAX_PWM and lo != hi:
                return lo, hi
        return self.trigger_inner_pwm[0], self.trigger_inner_pwm[1]

    def apply_eeprom_packet(self, pkt: ParsedPacket) -> None:
        """Merge a decoded EEPROM read packet into this calibration table in-place."""
        if pkt.kind != "eeprom":
            return
        page = int(pkt.data.get("page", -1))
        if page == 0 and "calibration" in pkt.data:
            cal0: DeviceCalibration = pkt.data["calibration"]
            self.ch1_pwm = list(cal0.ch1_pwm)
            self.ch2_pwm = list(cal0.ch2_pwm)
            self.trigger_inner_pwm = cal0.trigger_inner_pwm
            self.trigger_ext_pwm = cal0.trigger_ext_pwm
        elif page == 4 and "ch1_interleave_swap_flag" in pkt.data:
            self.ch1_interleave_swap_flag = int(pkt.data["ch1_interleave_swap_flag"])
            self.ch2_interleave_swap_flag = int(pkt.data["ch2_interleave_swap_flag"])
        elif page == 5:
            if "user_name" in pkt.data:
                self.user_name = str(pkt.data["user_name"])
            if "product_name" in pkt.data:
                self.product_name = str(pkt.data["product_name"])
        elif page in (7, 8, 9) and "lut_chunk" in pkt.data:
            chunk = np.asarray(pkt.data["lut_chunk"], dtype=np.int8)
            offset = (page - 7) * 100
            self.ch1_interleave_lut[offset : offset + chunk.size] = chunk
        elif page in (10, 11, 12) and "lut_chunk" in pkt.data:
            # Note: Fixes APK v0.56.9 u.java copy-paste bug where pages 11-12 overwrote CH1.
            chunk = np.asarray(pkt.data["lut_chunk"], dtype=np.int8)
            offset = (page - 10) * 100
            self.ch2_interleave_lut[offset : offset + chunk.size] = chunk
        elif page == 16 and "auto_power_off" in pkt.data:
            self.auto_power_off = bool(pkt.data["auto_power_off"])


@dataclass
class ChannelConfig:
    """Configuration for one analog oscilloscope channel."""

    enabled: bool = True
    vdiv: VoltageDiv = VoltageDiv.VDIV_1V
    coupling: InputCoupling = InputCoupling.DC
    vertical_position: int = CENTER_SAMPLE

    def __post_init__(self) -> None:
        self.vertical_position = clamp_sample_pos(self.vertical_position)


@dataclass
class ScopeConfig:
    """Complete oscilloscope configuration mirrored to hardware commands."""

    timebase: TimeBase = TimeBase.HDIV_1mS
    ch1: ChannelConfig = field(default_factory=ChannelConfig)
    ch2: ChannelConfig = field(default_factory=ChannelConfig)
    trigger_source: TriggerChannel = TriggerChannel.CH1
    trigger_mode: TriggerMode = TriggerMode.AUTO
    trigger_slope: TriggerSlope = TriggerSlope.RISING
    trigger_level: int = CENTER_SAMPLE
    trigger_x_position: float = 0.5
    capture_mode: CaptureMode = CaptureMode.NORMAL
    scope_mode: ScopeMode = ScopeMode.ANALOG
    timebase_s: float | None = None

    def __post_init__(self) -> None:
        self.trigger_level = clamp_sample_pos(self.trigger_level)
        self.trigger_x_position = float(min(1.0, max(0.0, self.trigger_x_position)))
        if self.timebase_s is None:
            if isinstance(self.timebase, TimeBase):
                self.timebase_s = TIMEBASE_ENUM_TO_SECONDS.get(self.timebase, 1e-3)
            elif isinstance(self.timebase, float) and self.timebase > 0.0:
                self.timebase_s = float(self.timebase)
            else:
                try:
                    self.timebase_s = TIMEBASE_ENUM_TO_SECONDS.get(TimeBase(int(self.timebase)), 1e-3)
                except ValueError:
                    self.timebase_s = 1e-3

    @property
    def effective_timebase_s(self) -> float:
        return float(self.timebase_s if self.timebase_s is not None else 1e-3)

    @property
    def enabled_channels_count(self) -> int:
        return int(self.ch1.enabled) + int(self.ch2.enabled)

    @property
    def is_125mhz_pll(self) -> bool:
        """True for ``5ns/div .. 200ns/div`` where ``SAMPLE_RATE`` bit 0 selects 125 MHz."""
        return self.effective_timebase_s <= 200e-9 + 1e-15

    @property
    def is_roll_mode(self) -> bool:
        """True when configured for continuous slow-timebase Roll capture."""
        return self.capture_mode == CaptureMode.ROLL

    @property
    def roll_slice_samples(self) -> int:
        """Samples per channel in a single 509-byte Roll fast-slice packet."""
        n_ch = self.enabled_channels_count
        if n_ch <= 0:
            return 0
        return SAMPLES_PER_PACKET // n_ch

    @property
    def is_fast_single(self) -> bool:
        """True for single-channel ``<= 1us/div`` interleaved ADC mode (200/250 MSa/s)."""
        if self.is_roll_mode:
            return False
        return self.enabled_channels_count == 1 and self.effective_timebase_s <= 1e-6 + 1e-12

    @property
    def hardware_sample_rate_hz(self) -> float:
        """True ADC sampling rate in Hz matching FPGA PLL and interleaving state."""
        if self.is_fast_single:
            return 250_000_000.0 if self.is_125mhz_pll else 200_000_000.0
        if self.is_125mhz_pll:
            return 125_000_000.0
        return 100_000_000.0 / (int(self.timebase) + 1)

    @property
    def samples_per_frame(self) -> int:
        return HDIV_5US_MEMORY_DEPTH if self.timebase == TimeBase.HDIV_5uS else DEFAULT_MEMORY_DEPTH

    @property
    def packets_per_frame(self) -> int:
        n_ch = self.enabled_channels_count
        if n_ch == 0:
            return 0
        return (n_ch * self.samples_per_frame) // SAMPLES_PER_PACKET

    @classmethod
    def from_params(cls, params: dict[str, Any]) -> ScopeConfig:
        """Build a ``ScopeConfig`` from a GUI/AppContext ``params`` dictionary."""
        tb_label = str(params.get("timebase", "1ms/div"))
        timebase = TIMEBASE_LABEL_TO_ENUM.get(tb_label, TimeBase.HDIV_1mS)
        tb_seconds = TIMEBASE_LABEL_TO_SECONDS.get(
            tb_label,
            TIMEBASE_ENUM_TO_SECONDS.get(timebase, 1e-3),
        )

        def _make_channel(prefix: str) -> ChannelConfig:
            enabled = bool(params.get(f"{prefix}_enabled", True))
            vdiv_label = str(params.get(f"{prefix}_vdiv", "1V"))
            vdiv = VDIV_LABEL_TO_ENUM.get(vdiv_label, VoltageDiv.VDIV_1V)
            coupling_label = str(params.get(f"{prefix}_coupling", "DC"))
            coupling = COUPLING_LABEL_TO_ENUM.get(coupling_label, InputCoupling.DC)
            offset_v = float(params.get(f"{prefix}_offset", 0.0))
            volts_per_div = VDIV_ENUM_TO_VOLTS[vdiv]
            pos = round(CENTER_SAMPLE + (offset_v / volts_per_div) * COUNTS_PER_DIV)
            return ChannelConfig(
                enabled=enabled,
                vdiv=vdiv,
                coupling=coupling,
                vertical_position=clamp_sample_pos(pos),
            )

        ch1 = _make_channel("ch1")
        ch2 = _make_channel("ch2")

        trig_src_label = str(params.get("trigger_source", "CH1"))
        trig_src = TRIGGER_SOURCE_LABEL_TO_ENUM.get(trig_src_label, TriggerChannel.CH1)
        trig_mode = TRIGGER_MODE_LABEL_TO_ENUM.get(str(params.get("trigger_mode", "Auto")), TriggerMode.AUTO)
        trig_slope = TRIGGER_SLOPE_LABEL_TO_ENUM.get(str(params.get("trigger_edge", "Rising")), TriggerSlope.RISING)

        trig_level_v = float(params.get("trigger_level", 0.0))
        if trig_src in (TriggerChannel.EXT, TriggerChannel.EXT10):
            # External trigger spans full vertical range around center (nominal ~1V/div scale).
            ext_vdiv = 10.0 if trig_src == TriggerChannel.EXT10 else 1.0
            trig_pos = round(CENTER_SAMPLE + (trig_level_v / ext_vdiv) * COUNTS_PER_DIV)
        else:
            ref_ch = ch2 if trig_src == TriggerChannel.CH2 else ch1
            ref_vdiv = VDIV_ENUM_TO_VOLTS[ref_ch.vdiv]
            trig_pos = round(ref_ch.vertical_position + (trig_level_v / ref_vdiv) * COUNTS_PER_DIV)

        capture_mode = resolve_capture_mode(
            str(params.get("capture_mode", "Auto")),
            tb_seconds,
            trig_mode,
        )

        return cls(
            timebase=timebase,
            ch1=ch1,
            ch2=ch2,
            trigger_source=trig_src,
            trigger_mode=trig_mode,
            trigger_slope=trig_slope,
            trigger_level=clamp_sample_pos(trig_pos),
            capture_mode=capture_mode,
            timebase_s=tb_seconds,
        )


@dataclass
class ParsedPacket:
    """Decoded 509-byte IDSO1070 response or sample packet."""

    counter: int
    cmd_type: int
    cmd_code: int
    param1: int
    param2: int
    payload: bytes
    end_byte: int
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class SampleFrame:
    """Complete assembled waveform frame across all sub-packets."""

    counter: int
    ch1_raw: np.ndarray | None
    ch2_raw: np.ndarray | None
    trigger_compared: bool
    wave_found: bool
    roll_filled: int | None = None


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------
def resolve_capture_mode(
    capture_mode_label: str,
    timebase_s: float,
    trigger_mode: TriggerMode | str = TriggerMode.AUTO,
) -> CaptureMode:
    """Resolve UI capture selector + timebase + trigger mode into ``CaptureMode``."""
    norm = str(capture_mode_label or "Auto").strip().lower()
    if norm == "roll":
        return CaptureMode.ROLL
    if norm == "normal":
        return CaptureMode.NORMAL
    is_single = (
        trigger_mode == TriggerMode.SINGLE
        if isinstance(trigger_mode, TriggerMode)
        else str(trigger_mode).strip().lower() == "single"
    )
    if not is_single and float(timebase_s) >= ROLL_AUTO_THRESHOLD_S - 1e-12:
        return CaptureMode.ROLL
    return CaptureMode.NORMAL


def clamp_sample_pos(pos: int) -> int:
    """Clamp vertical/trigger sample position to hardware bounds ``[8, 248]``."""
    return max(MIN_SAMPLE, min(MAX_SAMPLE, int(pos)))


def map_value(value: float, in_min: float, in_max: float, out_min: float, out_max: float) -> float:
    """Linearly map ``value`` from ``[in_min, in_max]`` to ``[out_min, out_max]``."""
    span = in_max - in_min
    if span == 0.0:
        return float(out_min)
    return (((float(value) - in_min) / span) * (out_max - out_min)) + out_min


def timebase_info(label: str) -> tuple[float, float]:
    """Return ``(seconds_per_div, sample_rate_hz)`` for a ``TIMEBASES`` label."""
    return TIMEBASE_META.get(label, (1e-3, 200e3))


def vdiv_volts(label: str) -> float:
    """Return volts-per-division float for a ``VOLT_DIVS`` label."""
    vdiv_enum = VDIV_LABEL_TO_ENUM.get(label, VoltageDiv.VDIV_1V)
    return VDIV_ENUM_TO_VOLTS[vdiv_enum]


# ---------------------------------------------------------------------------
# Command packet encoding (4-byte commands)
# ---------------------------------------------------------------------------
def build_command(
    cmd_type: int | CommandType,
    cmd_code: int | CommandCode,
    param1: int = 0,
    param2: int = 0,
) -> bytes:
    """Encode a 4-byte IDSO1070 command packet ``[type, code, param1, param2]``."""
    return bytes((int(cmd_type) & 0xFF, int(cmd_code) & 0xFF, int(param1) & 0xFF, int(param2) & 0xFF))


def cmd_read_eeprom(address: int) -> bytes:
    if not (EEPROM_MIN_PAGE <= int(address) <= EEPROM_MAX_PAGE):
        raise ValueError(f"EEPROM page out of range ({EEPROM_MIN_PAGE}..{EEPROM_MAX_PAGE}): {address}")
    return build_command(CommandType.EEPROM, 0xAA, int(address) & 0xFF, 0x00)


def cmd_write_eeprom(page: int, data: bytes | bytearray) -> bytes:
    """Encode a 509-byte EEPROM write command ``[0xEE, 0xCC, page, 0x00, data(100), 0*404, 0xCE]``."""
    page_int = int(page)
    if not (EEPROM_MIN_PAGE <= page_int <= EEPROM_MAX_PAGE):
        raise ValueError(f"EEPROM page out of range ({EEPROM_MIN_PAGE}..{EEPROM_MAX_PAGE}): {page}")
    payload = bytes(data)
    if len(payload) != EEPROM_DATA_SIZE:
        raise ValueError(f"EEPROM write payload must be exactly {EEPROM_DATA_SIZE} bytes, got {len(payload)}")
    return (
        bytes((CommandType.EEPROM, 0xCC, page_int & 0xFF, 0x00))
        + payload
        + (b"\x00" * (PACKET_SIZE - 4 - EEPROM_DATA_SIZE - 1))
        + bytes((END_MAGIC,))
    )


def cmd_read_arm_version() -> bytes:
    return build_command(CommandType.STATE, StateSubCode.READ_ARM_VERSION, 0x00, 0x00)


def cmd_read_fpga_version() -> bytes:
    return build_command(CommandType.CONTROL, ControlSubCode.READ_FPGA_VERSION, 0x00, 0x00)


def cmd_read_battery_level() -> bytes:
    return build_command(CommandType.STATE, StateSubCode.READ_BATTERY_LEVEL, 0x00, 0x00)


def cmd_set_auto_power_off(enabled: bool) -> bytes:
    """Enable (``57 05 00 00``) or disable (``57 06 00 00``) hardware auto power-off."""
    sub = StateSubCode.ENABLE_AUTO_POWER_OFF if enabled else StateSubCode.DISABLE_AUTO_POWER_OFF
    return build_command(CommandType.STATE, sub, 0x00, 0x00)


def cmd_start_sampling() -> bytes:
    return build_command(CommandType.CONTROL, ControlSubCode.START_SAMPLING, 0x00, 0x00)


def cmd_stop_sampling() -> bytes:
    """Stop sampling (ARM version read halts active ``AA 04`` streaming)."""
    return cmd_read_arm_version()


def cmd_force_trigger() -> bytes:
    return build_command(CommandType.FPGA, CommandCode.FORCE_TRIGGER, 0x00, 0x00)


def cmd_sample_rate(timebase_s: float = 1e-3, single_channel: bool = False) -> bytes:
    """Encode ``SAMPLE_RATE (0x55 0x11)`` PLL and single-channel interleaving flags.

    - Bit 0 (``0x01``): ``1`` for ``5ns/div .. 200ns/div`` (125 MHz base ADC clock).
    - Bit 1 (``0x02``): ``1`` for single-channel ``5ns/div .. 1us/div`` (2x interleaved ADC).
    """
    b = 0
    if float(timebase_s) <= 200e-9 + 1e-15:
        b |= 0x01
    if single_channel and float(timebase_s) <= 1e-6 + 1e-12:
        b |= 0x02
    return build_command(CommandType.FPGA, CommandCode.SAMPLE_RATE, b, 0x00)


def cmd_freq_div_low(freq_div: int) -> bytes:
    low = int(freq_div) & 0xFFFF
    return build_command(CommandType.FPGA, CommandCode.FREQ_DIV_LOW, low & 0xFF, (low >> 8) & 0xFF)


def cmd_freq_div_high(freq_div: int) -> bytes:
    high = (int(freq_div) >> 16) & 0xFFFF
    return build_command(CommandType.FPGA, CommandCode.FREQ_DIV_HIGH, high & 0xFF, (high >> 8) & 0xFF)


def cmd_channel_selection(
    ch1_enabled: bool,
    ch2_enabled: bool,
    fast_single: bool = False,
) -> bytes:
    """Encode ADC/interleaving channel selection (``0x55 0x04``).

    - ``0x00``: CH1 only + ``fast_single`` (``<= 1us/div`` interleaved ADC)
    - ``0x01``: CH2 only + ``fast_single`` (``<= 1us/div`` interleaved ADC)
    - ``0x02``: Dual-channel, or single-channel at ``>= 2us/div``
    - ``0x03``: Both channels disabled
    """
    if ch1_enabled and not ch2_enabled and fast_single:
        b = 0x00
    elif ch2_enabled and not ch1_enabled and fast_single:
        b = 0x01
    elif ch1_enabled or ch2_enabled:
        b = 0x02
    else:
        b = 0x03
    return build_command(CommandType.FPGA, CommandCode.CHANNEL_SELECTION, b, 0x00)


def cmd_ram_channel_selection(ch1_enabled: bool, ch2_enabled: bool) -> bytes:
    if ch1_enabled and ch2_enabled:
        b = 0x00
    elif ch1_enabled and not ch2_enabled:
        b = 0x08
    elif ch2_enabled and not ch1_enabled:
        b = 0x09
    else:
        b = 0x01
    return build_command(CommandType.FPGA, CommandCode.RAM_CHANNEL_SELECTION, b, 0x00)


def cmd_channel_volts_125(ch1_vdiv: VoltageDiv, ch2_vdiv: VoltageDiv) -> bytes:
    """Encode 1-2-5 gain multiplier bits for CH1 (bits 1:0) and CH2 (bits 3:2)."""
    mod1 = int(ch1_vdiv) % 3  # 0 -> 1x (10mV/100mV/1V), 1 -> 2x, 2 -> 5x
    mod2 = int(ch2_vdiv) % 3
    val = (mod1 & 0x03) | ((mod2 & 0x03) << 2)
    return build_command(CommandType.FPGA, CommandCode.CHANNEL_VOLTS_DIV_125, val, 0x00)


def cmd_relays_for_vdiv(ch1_vdiv: VoltageDiv, ch2_vdiv: VoltageDiv) -> list[bytes]:
    """Encode the 4 attenuator relay commands for CH1 and CH2 V/div ranges.

    Each channel has two independent attenuator relays with distinct thresholds:
    - Relay 1 (CH1 ``0x80``/``0x7F``, CH2 ``0x40``/``0xBF``): switches at ``>= 1V``.
    - Relay 2 (CH1 ``0x02``/``0xFD``, CH2 ``0x04``/``0xFB``): switches at ``>= 100mV``.
    """
    ch1_r1_high = int(ch1_vdiv) >= int(VoltageDiv.VDIV_1V)
    ch1_r2_high = int(ch1_vdiv) >= int(VoltageDiv.VDIV_100mV)
    ch2_r1_high = int(ch2_vdiv) >= int(VoltageDiv.VDIV_1V)
    ch2_r2_high = int(ch2_vdiv) >= int(VoltageDiv.VDIV_100mV)
    relay1 = 0x80 if ch1_r1_high else 0x7F
    relay2 = 0x02 if ch1_r2_high else 0xFD
    relay3 = 0x40 if ch2_r1_high else 0xBF
    relay4 = 0x04 if ch2_r2_high else 0xFB
    return [
        build_command(CommandType.FPGA, CommandCode.SET_RELAY, relay1, 0x00),
        build_command(CommandType.FPGA, CommandCode.SET_RELAY, relay2, 0x00),
        build_command(CommandType.FPGA, CommandCode.SET_RELAY, relay3, 0x00),
        build_command(CommandType.FPGA, CommandCode.SET_RELAY, relay4, 0x00),
    ]


def cmd_channel_coupling(channel: ChannelSelector, coupling: InputCoupling) -> bytes:
    """Encode relay command for CH1 or CH2 AC/DC/GND coupling."""
    if channel == ChannelSelector.CH1:
        if coupling == InputCoupling.GND:
            p1, p2 = 0xFF, 0x01
        elif coupling == InputCoupling.DC:
            p1, p2 = 0xEF, 0x00
        else:
            p1, p2 = 0x10, 0x00
    else:
        if coupling == InputCoupling.GND:
            p1, p2 = 0xFF, 0x02
        elif coupling == InputCoupling.DC:
            p1, p2 = 0xFE, 0x00
        else:
            p1, p2 = 0x01, 0x00
    return build_command(CommandType.FPGA, CommandCode.SET_RELAY, p1, p2)


def cmd_channel_pwm(
    channel: ChannelSelector,
    vertical_position: int,
    pwm0: float,
    pwm1: float,
) -> bytes:
    """Encode 12-bit offset PWM command for CH1 or CH2."""
    pos = clamp_sample_pos(vertical_position)
    pwm = int(round(map_value(pos, float(MIN_SAMPLE), float(MAX_SAMPLE), float(pwm0), float(pwm1))))
    pwm = max(0, min(MAX_PWM, pwm))
    code = CommandCode.CH1_PWM if channel == ChannelSelector.CH1 else CommandCode.CH2_PWM
    return build_command(CommandType.FPGA, code, pwm & 0xFF, (pwm >> 8) & 0x0F)


def cmd_trigger_mode(
    capture_mode: CaptureMode,
    trigger_mode: TriggerMode,
    scope_mode: ScopeMode,
) -> bytes:
    """Encode trigger sweep / capture / scope mode flags."""
    b = 0
    if capture_mode == CaptureMode.ROLL:
        b |= 1 << 0
    elif capture_mode != CaptureMode.NORMAL:
        b |= 1 << 3

    if trigger_mode == TriggerMode.AUTO:
        b |= 1 << 1
    elif trigger_mode == TriggerMode.SINGLE:
        b |= 1 << 2

    if scope_mode == ScopeMode.DIGITAL:
        b |= 1 << 4
    return build_command(CommandType.FPGA, CommandCode.TRIGGER_MODE, b, 0x00)


def cmd_trigger_source_and_slope(
    trigger_channel: TriggerChannel,
    scope_mode: ScopeMode,
    trigger_slope: TriggerSlope,
) -> bytes:
    """Encode trigger source channel, analog/digital bit, and rising/falling slope."""
    src_map = {
        TriggerChannel.CH2: 0x00,
        TriggerChannel.CH1: 0x01,
        TriggerChannel.EXT: 0x02,
    }
    b = src_map.get(trigger_channel, 0x03)
    if scope_mode == ScopeMode.ANALOG:
        b |= 0x10
    if trigger_slope == TriggerSlope.RISING:
        b |= 0x80
    return build_command(CommandType.FPGA, CommandCode.TRIGGER_SOURCE, b, 0x00)


def cmd_trigger_level(level_pos: int, bottom_pwm: float, top_pwm: float) -> bytes:
    """Encode 12-bit trigger threshold PWM command."""
    pos = clamp_sample_pos(level_pos)
    pwm = int(round(map_value(pos, float(MIN_SAMPLE), float(MAX_SAMPLE), float(bottom_pwm), float(top_pwm))))
    pwm = max(0, min(MAX_PWM, pwm))
    return build_command(CommandType.FPGA, CommandCode.TRIGGER_PWM, pwm & 0xFF, (pwm >> 8) & 0x0F)


def cmd_pre_trigger_length(samples_per_frame: int, trigger_x_pos: float) -> bytes:
    pre = int(samples_per_frame * trigger_x_pos) + 5
    return build_command(CommandType.FPGA, CommandCode.PRE_TRIGGER_LENGTH, pre & 0xFF, (pre >> 8) & 0xFF)


def cmd_post_trigger_length(samples_per_frame: int, trigger_x_pos: float) -> bytes:
    post = int(samples_per_frame * (1.0 - trigger_x_pos))
    return build_command(CommandType.FPGA, CommandCode.POST_TRIGGER_LENGTH, post & 0xFF, (post >> 8) & 0xFF)


def cmd_read_ram_count(
    enabled_channels: int,
    samples_per_frame: int,
    trigger_x_pos: float,
    packets_number: int,
    fast_single: bool = False,
) -> bytes:
    """Encode RAM sample count and packet count per frame (``0x55 0x16``)."""
    if enabled_channels >= 2:
        b = int(samples_per_frame)
    elif enabled_channels == 1:
        if fast_single:
            b = int((samples_per_frame * trigger_x_pos / 2.0) + (samples_per_frame * (1.0 - trigger_x_pos)))
        else:
            b = int(samples_per_frame) // 2
    else:
        b = 0
    pkt_nibble = max(0, int(packets_number) - 1) & 0x0F
    p1 = b & 0xFF
    p2 = ((b >> 8) & 0x0F) | (pkt_nibble << 4)
    return build_command(CommandType.FPGA, CommandCode.READ_RAM_COUNT, p1, p2)


def build_config_commands(
    config: ScopeConfig,
    calibration: DeviceCalibration | None = None,
) -> list[bytes]:
    """Build the ordered FPGA configuration sequence matching APK ``i.b(nVar)``."""
    cal = calibration or DeviceCalibration()
    ch1_pwm0, ch1_pwm1 = cal.ch1_pwm[int(config.ch1.vdiv)]
    ch2_pwm0, ch2_pwm1 = cal.ch2_pwm[int(config.ch2.vdiv)]
    trig_bottom, trig_top = cal.trigger_bounds(config.trigger_source)
    n_samples = config.samples_per_frame
    n_ch = config.enabled_channels_count
    n_pkts = config.packets_per_frame
    fast_single = config.is_fast_single
    if config.is_roll_mode:
        # Verified fast-slice Roll config on FPGA=20160518: 1-packet slice
        # (250 dual-ch / 500 single-ch -> 55 16 FA 00) + TRIGGER_MODE=0x03 (ROLL|AUTO, SCAN=0).
        slice_samples = max(1, config.roll_slice_samples)
        pre_cmd = build_command(CommandType.FPGA, CommandCode.PRE_TRIGGER_LENGTH, 5, 0)
        post = max(1, slice_samples - 5)
        post_cmd = build_command(
            CommandType.FPGA,
            CommandCode.POST_TRIGGER_LENGTH,
            post & 0xFF,
            (post >> 8) & 0xFF,
        )
        ram_count_cmd = cmd_read_ram_count(
            n_ch,
            slice_samples,
            0.5,
            1,
            fast_single=False,
        )
        effective_trig_mode = TriggerMode.AUTO
    else:
        pre_cmd = cmd_pre_trigger_length(n_samples, config.trigger_x_position)
        post_cmd = cmd_post_trigger_length(n_samples, config.trigger_x_position)
        ram_count_cmd = cmd_read_ram_count(
            n_ch,
            n_samples,
            config.trigger_x_position,
            n_pkts,
            fast_single=fast_single,
        )
        effective_trig_mode = config.trigger_mode

    cmds: list[bytes] = [
        # 1. Channel & RAM readout selection
        cmd_channel_selection(config.ch1.enabled, config.ch2.enabled, fast_single=fast_single),
        cmd_ram_channel_selection(config.ch1.enabled, config.ch2.enabled),
        ram_count_cmd,
        # 2. Vertical gain, attenuator relays, and vertical offset DACs
        cmd_channel_volts_125(config.ch1.vdiv, config.ch2.vdiv),
        *cmd_relays_for_vdiv(config.ch1.vdiv, config.ch2.vdiv),
        cmd_channel_pwm(ChannelSelector.CH1, config.ch1.vertical_position, ch1_pwm0, ch1_pwm1),
        cmd_channel_pwm(ChannelSelector.CH2, config.ch2.vertical_position, ch2_pwm0, ch2_pwm1),
        # 3. Sample rate, timebase divider, pre/post trigger, and RAM count
        cmd_sample_rate(config.effective_timebase_s, single_channel=(n_ch == 1)),
        cmd_freq_div_low(int(config.timebase)),
        cmd_freq_div_high(int(config.timebase)),
        pre_cmd,
        post_cmd,
        ram_count_cmd,
        # 4. Trigger source/slope, mode, and comparator threshold DAC
        cmd_trigger_source_and_slope(config.trigger_source, config.scope_mode, config.trigger_slope),
        cmd_trigger_mode(config.capture_mode, effective_trig_mode, config.scope_mode),
        cmd_trigger_level(config.trigger_level, trig_bottom, trig_top),
        # 5. Input coupling relays and final trigger mode arm
        cmd_channel_coupling(ChannelSelector.CH1, config.ch1.coupling),
        cmd_channel_coupling(ChannelSelector.CH2, config.ch2.coupling),
        cmd_trigger_mode(config.capture_mode, effective_trig_mode, config.scope_mode),
    ]
    return cmds


def build_init_commands(
    config: ScopeConfig,
    calibration: DeviceCalibration | None = None,
) -> list[bytes]:
    """Build full device handshake + EEPROM reads + initial configuration batch."""
    return [
        cmd_read_fpga_version(),
        *(cmd_read_eeprom(page) for page in EEPROM_STARTUP_PAGES),
        cmd_read_arm_version(),
        cmd_read_battery_level(),
        *build_config_commands(config, calibration=calibration),
    ]


# ---------------------------------------------------------------------------
# Response & sample packet decoding (509-byte packets)
# ---------------------------------------------------------------------------
def parse_eeprom_page00(payload: bytes) -> DeviceCalibration:
    """Parse EEPROM page 0x00 calibration PWM tables (CH1, CH2, CH1/EXT/CH2 trig)."""
    if len(payload) < 84:
        raise ValueError(f"EEPROM page 0x00 payload too short ({len(payload)} < 84 bytes)")

    vals = struct.unpack("<42H", payload[:84])
    ch1_pwm = [(vals[2 * i], vals[2 * i + 1]) for i in range(9)]
    ch2_pwm = [(vals[18 + 2 * i], vals[18 + 2 * i + 1]) for i in range(9)]

    # Words 36..37: CH1 internal trigger; 38..39: EXT trigger; 40..41: CH2 internal trigger.
    t1_low, t1_high = vals[36], vals[37]
    ext_low, ext_high = vals[38], vals[39]
    t2_low, t2_high = vals[40], vals[41]
    if not (500 <= t2_low <= 4000):
        t2_low = t1_low
    if not (500 <= t2_high <= 4000):
        t2_high = t1_high

    return DeviceCalibration(
        ch1_pwm=ch1_pwm,
        ch2_pwm=ch2_pwm,
        trigger_inner_pwm=(t1_low, t1_high, t2_low, t2_high),
        trigger_ext_pwm=(ext_low, ext_high),
    )


def parse_eeprom_page04(payload: bytes) -> tuple[int, int]:
    """Parse EEPROM page 0x04 interleaved ADC swap flags ``(l.b[16], l.b[17])``."""
    if len(payload) < 36:
        raise ValueError(f"EEPROM page 0x04 payload too short ({len(payload)} < 36 bytes)")
    words = struct.unpack("<18h", payload[:36])
    return int(words[16]), int(words[17])


def parse_eeprom_page16(payload: bytes) -> bool:
    """Parse EEPROM page 0x10 auto power-off flag (``byte[0] == 0`` -> enabled)."""
    if not payload:
        raise ValueError("EEPROM page 0x10 payload is empty")
    return payload[0] == 0


def parse_packet(raw: bytes | bytearray | memoryview) -> ParsedPacket:
    """Decode a single 509-byte IDSO1070 response or sample packet."""
    buf = bytes(raw)
    if len(buf) != PACKET_SIZE:
        raise ValueError(f"Expected {PACKET_SIZE}-byte packet, got {len(buf)} bytes")
    if buf[0:2] != HEADER_MAGIC:
        raise ValueError(f"Invalid header magic: {buf[0:2].hex(' ')}")

    counter = buf[2]
    cmd_type = buf[3]
    cmd_code = buf[4]
    param1 = buf[5]
    param2 = buf[6]
    payload = buf[HEADER_SIZE : PACKET_SIZE - 1]
    end_byte = buf[PACKET_SIZE - 1]

    kind = "unknown"
    data: dict[str, Any] = {}

    if cmd_type == CommandType.CONTROL:
        if cmd_code == ControlSubCode.READ_FPGA_VERSION:
            kind = "fpga_version"
            data["fpga_version"] = "".join(chr(0x30 + b) for b in payload[6:14])
        elif cmd_code == ControlSubCode.START_SAMPLING:
            kind = "sample"
            head = payload[0]
            data["head"] = head
            data["valid_sample"] = bool(head & (1 << 5))
            data["packet_index"] = head & 0x0F
            data["wave_found"] = bool(head & (1 << 4))
            data["trigger_compared"] = bool(head & (1 << 6))
            data["raw_samples"] = payload[1 : 1 + SAMPLES_PER_PACKET]
    elif cmd_type == CommandType.STATE:
        if cmd_code == StateSubCode.READ_BATTERY_LEVEL:
            kind = "battery"
            data["battery_level"] = payload[0]
        elif cmd_code == StateSubCode.READ_ARM_VERSION:
            kind = "arm_version"
            data["arm_version"] = payload[:8].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        elif cmd_code == StateSubCode.ENABLE_AUTO_POWER_OFF:
            kind = "auto_power_off"
            data["enabled"] = True
        elif cmd_code == StateSubCode.DISABLE_AUTO_POWER_OFF:
            kind = "auto_power_off"
            data["enabled"] = False
    elif cmd_type == CommandType.EEPROM and cmd_code == 0xAA:
        kind = "eeprom"
        data["page"] = param1
        if param1 == 0x00 and len(payload) >= 84:
            data["calibration"] = parse_eeprom_page00(payload)
        elif param1 == 0x04 and len(payload) >= 36:
            ch1_flag, ch2_flag = parse_eeprom_page04(payload)
            data["ch1_interleave_swap_flag"] = ch1_flag
            data["ch2_interleave_swap_flag"] = ch2_flag
        elif param1 == 0x05 and len(payload) >= 24:
            data["user_name"] = payload[0:12].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            data["product_name"] = payload[12:24].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        elif param1 in (7, 8, 10, 11) and len(payload) >= 100:
            data["lut_chunk"] = np.frombuffer(payload[:100], dtype=np.int8).copy()
        elif param1 in (9, 12) and len(payload) >= 56:
            data["lut_chunk"] = np.frombuffer(payload[:56], dtype=np.int8).copy()
        elif param1 == 0x10 and len(payload) >= 1:
            data["auto_power_off"] = parse_eeprom_page16(payload)
    elif cmd_type == CommandType.EEPROM and cmd_code == 0xCC:
        kind = "eeprom_write"
        data["page"] = param1
    elif cmd_type == CommandType.FPGA:
        kind = "fpga"
        data["value16"] = ((param2 & 0xFF) << 8) | (param1 & 0xFF)

    return ParsedPacket(
        counter=counter,
        cmd_type=cmd_type,
        cmd_code=cmd_code,
        param1=param1,
        param2=param2,
        payload=payload,
        end_byte=end_byte,
        kind=kind,
        data=data,
    )


def extract_packets(buffer: bytearray, require_end_magic: bool = True) -> list[ParsedPacket]:
    """Scan ``buffer`` in-place and extract all complete 509-byte packets.

    Follows ``Connector::grabPacket()`` framing: syncs on ``0xFF 0x01`` and
    optionally validates trailing ``0xCE`` byte at offset 508 before consuming.
    """
    packets: list[ParsedPacket] = []
    while len(buffer) >= PACKET_SIZE:
        pos = buffer.find(HEADER_MAGIC)
        if pos == -1:
            # Retain a trailing 0xFF in case 0x01 arrives in the next read chunk.
            if buffer.endswith(b"\xff"):
                del buffer[:-1]
            else:
                buffer.clear()
            break

        if pos > 0:
            del buffer[:pos]

        if len(buffer) < PACKET_SIZE:
            break

        if require_end_magic and buffer[PACKET_SIZE - 1] != END_MAGIC:
            # False magic inside payload; advance past first byte and resync.
            del buffer[0:1]
            continue

        raw_pkt = bytes(buffer[:PACKET_SIZE])
        del buffer[:PACKET_SIZE]
        packets.append(parse_packet(raw_pkt))

    return packets


def apply_interleaved_calibration(
    raw: np.ndarray,
    channel: ChannelSelector,
    calibration: DeviceCalibration,
    *,
    swap_enabled: bool = True,
) -> np.ndarray:
    """Apply EEPROM interleaved ADC LUT correction and optional 250 MSa/s odd/even swap.

    Hardware verification on ``ARM=20160608 / FPGA=20160518`` showed:
    - At 200 MSa/s (``500ns..1us/div``, ``SAMPLE_RATE=0x02``): samples arrive in
      chronological order, so only the LUT offset correction is applied (``swap_enabled=False``).
    - At 250 MSa/s (``5ns..200ns/div``, ``SAMPLE_RATE=0x03``): the 125 MHz PLL flips
      interleave phase per EEPROM Page 4 ``l.b[16]`` (CH1: swap if ``== 0``) /
      ``l.b[17]`` (CH2: swap if ``!= 0``), so ``swap_enabled=True`` restores monotonic edges.
    """
    arr = np.asarray(raw, dtype=np.uint8)
    n = (arr.size // 2) * 2
    if n < 2:
        return arr.copy()

    out = arr.copy()
    even = arr[0:n:2].astype(np.int16)
    odd = arr[1:n:2].astype(np.int16)

    if channel == ChannelSelector.CH1:
        lut = calibration.ch1_interleave_lut
        corrected_odd = np.clip(odd + lut[even], 0, 255).astype(np.uint8)
        if swap_enabled and calibration.ch1_interleave_swap_flag == 0:
            out[0:n:2] = corrected_odd
            out[1:n:2] = even.astype(np.uint8)
        else:
            out[0:n:2] = even.astype(np.uint8)
            out[1:n:2] = corrected_odd
    else:
        lut = calibration.ch2_interleave_lut
        corrected_even = np.clip(even + lut[odd], 0, 255).astype(np.uint8)
        if swap_enabled and calibration.ch2_interleave_swap_flag != 0:
            out[0:n:2] = odd.astype(np.uint8)
            out[1:n:2] = corrected_even
        else:
            out[0:n:2] = corrected_even
            out[1:n:2] = odd.astype(np.uint8)
    return out


def decode_sample_packet(
    packet: ParsedPacket,
    ch1_enabled: bool = True,
    ch2_enabled: bool = True,
    ch1_gnd: bool = False,
    ch2_gnd: bool = False,
    ch1_zero: int = CENTER_SAMPLE,
    ch2_zero: int = CENTER_SAMPLE,
) -> tuple[int, np.ndarray | None, np.ndarray | None, dict[str, Any]]:
    """Decode raw unsigned 8-bit sample arrays from a parsed ``sample`` packet.

    Returns ``(packet_index, ch1_uint8, ch2_uint8, meta)``.
    - Dual-channel: 250 interleaved pairs ``[CH1, CH2, ...]`` per packet.
    - Single-channel: 500 contiguous samples per packet for the active channel.
    """
    if packet.kind != "sample":
        raise ValueError(f"Expected sample packet, got kind={packet.kind!r}")

    raw_bytes: bytes = packet.data["raw_samples"]
    buf = np.frombuffer(raw_bytes, dtype=np.uint8, count=SAMPLES_PER_PACKET)
    pkt_index = int(packet.data["packet_index"])
    meta = {
        "valid_sample": bool(packet.data["valid_sample"]),
        "wave_found": bool(packet.data["wave_found"]),
        "trigger_compared": bool(packet.data["trigger_compared"]),
        "counter": packet.counter,
    }

    if not ch1_enabled and not ch2_enabled:
        return pkt_index, None, None, meta

    ch1: np.ndarray | None = None
    ch2: np.ndarray | None = None
    if ch1_enabled and ch2_enabled:
        ch1 = (
            np.full(SAMPLES_PER_PACKET // 2, clamp_sample_pos(ch1_zero), dtype=np.uint8)
            if ch1_gnd
            else buf[0::2].copy()
        )
        ch2 = (
            np.full(SAMPLES_PER_PACKET // 2, clamp_sample_pos(ch2_zero), dtype=np.uint8)
            if ch2_gnd
            else buf[1::2].copy()
        )
    elif ch1_enabled:
        ch1 = (
            np.full(SAMPLES_PER_PACKET, clamp_sample_pos(ch1_zero), dtype=np.uint8)
            if ch1_gnd
            else buf.copy()
        )
    else:
        ch2 = (
            np.full(SAMPLES_PER_PACKET, clamp_sample_pos(ch2_zero), dtype=np.uint8)
            if ch2_gnd
            else buf.copy()
        )
    return pkt_index, ch1, ch2, meta


class SampleAssembler:
    """Stateful multi-packet assembler reconstructing full oscilloscope frames."""

    def __init__(self) -> None:
        self._expected_index: int = 0
        self._ch1_chunks: list[np.ndarray] = []
        self._ch2_chunks: list[np.ndarray] = []

    def reset(self) -> None:
        """Discard any partially assembled frame."""
        self._expected_index = 0
        self._ch1_chunks.clear()
        self._ch2_chunks.clear()

    def push_packet(
        self,
        packet: ParsedPacket,
        config: ScopeConfig,
        calibration: DeviceCalibration | None = None,
    ) -> SampleFrame | None:
        """Feed one decoded ``sample`` packet; returns ``SampleFrame`` when complete."""
        if packet.kind != "sample" or not packet.data.get("valid_sample", False):
            return None

        total_packets = config.packets_per_frame
        if total_packets <= 0:
            self.reset()
            return None

        pkt_index = int(packet.data["packet_index"])
        if pkt_index != self._expected_index:
            self.reset()
            if pkt_index != 0:
                return None

        _, ch1, ch2, meta = decode_sample_packet(
            packet,
            ch1_enabled=config.ch1.enabled,
            ch2_enabled=config.ch2.enabled,
            ch1_gnd=(config.ch1.coupling == InputCoupling.GND),
            ch2_gnd=(config.ch2.coupling == InputCoupling.GND),
            ch1_zero=config.ch1.vertical_position,
            ch2_zero=config.ch2.vertical_position,
        )

        if ch1 is not None:
            self._ch1_chunks.append(ch1)
        if ch2 is not None:
            self._ch2_chunks.append(ch2)

        self._expected_index += 1
        if self._expected_index < total_packets:
            return None

        ch1_full = np.concatenate(self._ch1_chunks) if self._ch1_chunks else None
        ch2_full = np.concatenate(self._ch2_chunks) if self._ch2_chunks else None
        self.reset()

        # Apply interleaved ADC LUT + 250 MSa/s phase swap when in fast single-channel mode.
        if config.is_fast_single and calibration is not None:
            swap_en = config.is_125mhz_pll
            if ch1_full is not None and config.ch1.coupling != InputCoupling.GND:
                ch1_full = apply_interleaved_calibration(
                    ch1_full,
                    ChannelSelector.CH1,
                    calibration,
                    swap_enabled=swap_en,
                )
            if ch2_full is not None and config.ch2.coupling != InputCoupling.GND:
                ch2_full = apply_interleaved_calibration(
                    ch2_full,
                    ChannelSelector.CH2,
                    calibration,
                    swap_enabled=swap_en,
                )

        return SampleFrame(
            counter=meta["counter"],
            ch1_raw=ch1_full,
            ch2_raw=ch2_full,
            trigger_compared=meta["trigger_compared"],
            wave_found=meta["wave_found"],
        )


class RollSampleBuffer:
    """Scrolling FIFO ring buffer assembling 1-packet Roll slices into full frames."""

    def __init__(self, capacity: int = DEFAULT_MEMORY_DEPTH) -> None:
        self._capacity: int = max(1, int(capacity))
        self._ch1: np.ndarray | None = None
        self._ch2: np.ndarray | None = None
        self._filled: int = 0
        self._layout_key: tuple[bool, bool, int, int] | None = None

    def reset(self) -> None:
        """Clear accumulated roll samples and reset fill count."""
        self._ch1 = None
        self._ch2 = None
        self._filled = 0
        self._layout_key = None

    @staticmethod
    def _shift_append(buf: np.ndarray, chunk: np.ndarray) -> None:
        n_new = chunk.size
        cap = buf.size
        if n_new <= 0:
            return
        if n_new >= cap:
            buf[:] = chunk[-cap:]
            return
        buf[:-n_new] = buf[n_new:]
        buf[-n_new:] = chunk

    def push_packet(
        self,
        packet: ParsedPacket,
        config: ScopeConfig,
        calibration: DeviceCalibration | None = None,
    ) -> SampleFrame | None:
        """Append one valid Roll slice packet and return an updated ``SampleFrame``."""
        del calibration  # Fast-slice Roll never runs interleaved >100 MSa/s ADC mode.
        if packet.kind != "sample" or not packet.data.get("valid_sample", False):
            return None
        if config.enabled_channels_count <= 0:
            self.reset()
            return None

        _, ch1, ch2, meta = decode_sample_packet(
            packet,
            ch1_enabled=config.ch1.enabled,
            ch2_enabled=config.ch2.enabled,
            ch1_gnd=(config.ch1.coupling == InputCoupling.GND),
            ch2_gnd=(config.ch2.coupling == InputCoupling.GND),
            ch1_zero=config.ch1.vertical_position,
            ch2_zero=config.ch2.vertical_position,
        )

        layout_key = (
            bool(config.ch1.enabled),
            bool(config.ch2.enabled),
            int(config.ch1.vertical_position),
            int(config.ch2.vertical_position),
        )
        if layout_key != self._layout_key:
            self._layout_key = layout_key
            self._filled = 0
            self._ch1 = (
                np.full(self._capacity, clamp_sample_pos(config.ch1.vertical_position), dtype=np.uint8)
                if config.ch1.enabled
                else None
            )
            self._ch2 = (
                np.full(self._capacity, clamp_sample_pos(config.ch2.vertical_position), dtype=np.uint8)
                if config.ch2.enabled
                else None
            )

        n_new = 0
        if self._ch1 is not None and ch1 is not None:
            self._shift_append(self._ch1, ch1)
            n_new = max(n_new, int(ch1.size))
        if self._ch2 is not None and ch2 is not None:
            self._shift_append(self._ch2, ch2)
            n_new = max(n_new, int(ch2.size))

        if n_new <= 0:
            return None

        self._filled = min(self._capacity, self._filled + n_new)
        return SampleFrame(
            counter=meta["counter"],
            ch1_raw=(self._ch1.copy() if self._ch1 is not None else None),
            ch2_raw=(self._ch2.copy() if self._ch2 is not None else None),
            trigger_compared=meta["trigger_compared"],
            wave_found=meta["wave_found"],
            roll_filled=self._filled,
        )
