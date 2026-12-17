"""Transport-agnostic IDSO1070 binary streaming session (shared by USB & WiFi)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Protocol

from src.core.device.battery import BatteryTracker
from src.core.processor import WaveformProcessor
from src.core.protocol.idso1070 import (
    DEFAULT_MEMORY_DEPTH,
    EEPROM_STARTUP_PAGES,
    SERIAL_RAW_BUFFER_LENGTH,
    DeviceCalibration,
    ParsedPacket,
    RollSampleBuffer,
    SampleAssembler,
    ScopeConfig,
    TriggerMode,
    TriggerSlope,
    build_config_commands,
    cmd_read_arm_version,
    cmd_read_battery_level,
    cmd_read_eeprom,
    cmd_read_fpga_version,
    cmd_set_auto_power_off,
    cmd_start_sampling,
    cmd_stop_sampling,
    extract_packets,
    vdiv_volts,
)
from src.utils.constants import DEFAULT_PARAMS

logger = logging.getLogger(__name__)


class ByteStreamTransport(Protocol):
    """Minimal byte-stream transport contract for IDSO1070 hardware links."""

    @property
    def is_open(self) -> bool:
        """Return ``True`` while the underlying link is open."""

    def write(self, data: bytes) -> None:
        """Send raw command bytes to the oscilloscope."""

    def read(self, max_bytes: int) -> bytes:
        """Read up to ``max_bytes`` from the oscilloscope (empty bytes on timeout)."""

    def bytes_available(self) -> int:
        """Return hint of immediately readable bytes (0 if unknown)."""

    def reset_buffers(self) -> None:
        """Discard any stale buffered I/O before starting a session."""

    def close(self) -> None:
        """Close the underlying transport cleanly."""


class IDSO1070StreamSession:
    """Runs the IDSO1070 handshake, configuration, and waveform acquisition loop."""

    def __init__(
        self,
        source_name: str,
        processor: WaveformProcessor | None = None,
        read_chunk_size: int = SERIAL_RAW_BUFFER_LENGTH,
    ) -> None:
        self._source_name = source_name
        self._processor = processor or WaveformProcessor()
        self._read_chunk_size = max(512, int(read_chunk_size))

        self._lock = threading.Lock()
        self._params: dict[str, Any] = DEFAULT_PARAMS.copy()
        self._config_dirty: bool = False
        self._pending_auto_power_off: bool | None = None
        self._latest_waveform: dict[str, Any] | None = None
        self._calibration = DeviceCalibration()
        self._battery_tracker = BatteryTracker(source_name=source_name)

        self._session_active: bool = False
        self._reader_thread: threading.Thread | None = None
        self._transport: ByteStreamTransport | None = None
        self._reconnect_factory: Callable[[], ByteStreamTransport] | None = None
        self._reconnect_delay_s: float = 1.5
        self._keepalive_interval_s: float = 4.0
        self._battery_poll_interval_s: float = 10.0

    @property
    def calibration(self) -> DeviceCalibration:
        """Return the latest calibration/version/battery metadata read from the scope."""
        with self._lock:
            return self._calibration

    @property
    def is_active(self) -> bool:
        """Return ``True`` while the background reader session is active."""
        with self._lock:
            return self._session_active

    def start(
        self,
        transport: ByteStreamTransport,
        reconnect_factory: Callable[[], ByteStreamTransport] | None = None,
        reconnect_delay_s: float = 1.5,
    ) -> None:
        """Attach ``transport`` and launch the background reader thread."""
        self.stop()

        with self._lock:
            self._transport = transport
            self._reconnect_factory = reconnect_factory
            self._reconnect_delay_s = max(0.2, float(reconnect_delay_s))
            self._session_active = True
            self._config_dirty = True
            self._latest_waveform = None
            self._calibration = DeviceCalibration()
            self._battery_tracker.reset()

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"IDSO1070-{self._source_name}Reader",
            daemon=True,
        )
        self._reader_thread.start()

    def stop(self) -> None:
        """Stop acquisition, let the reader thread halt streaming cleanly, and close transport."""
        with self._lock:
            self._session_active = False
            transport = self._transport

        thread = self._reader_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

        if transport is not None and transport.is_open:
            try:
                transport.write(cmd_stop_sampling())
            except Exception:
                pass
            try:
                transport.close()
            except Exception:
                pass

        with self._lock:
            self._reader_thread = None
            self._transport = None
            self._reconnect_factory = None
            self._pending_auto_power_off = None
            self._battery_tracker.reset()

    def set_auto_power_off(self, enabled: bool) -> None:
        """Queue an enable/disable auto power-off command (``57 05`` / ``57 06``)."""
        with self._lock:
            self._pending_auto_power_off = bool(enabled)

    def get_device_info(self) -> dict[str, Any]:
        """Return firmware versions, product name, and auto power-off state."""
        with self._lock:
            cal = self._calibration
            return {
                "arm_version": cal.arm_version,
                "fpga_version": cal.fpga_version,
                "user_name": cal.user_name,
                "product_name": cal.product_name,
                "auto_power_off": cal.auto_power_off,
                "battery_level": cal.battery_level,
            }

    def configure(self, params: dict[str, Any]) -> None:
        """Update oscilloscope configuration parameters safely."""
        if not params:
            return
        with self._lock:
            updated = dict(self._params)
            updated.update(params)
            if updated != self._params:
                self._params = updated
                self._config_dirty = True

    def get_latest_waveform(self) -> dict[str, Any] | None:
        """Return the most recently decoded waveform dictionary, or ``None``."""
        with self._lock:
            return self._latest_waveform

    def get_battery_info(self) -> dict[str, Any] | None:
        """Return the latest battery telemetry dictionary, or ``None``."""
        with self._lock:
            return self._battery_tracker.get_info()

    def _handle_parsed_packet(self, pkt: ParsedPacket) -> None:
        if pkt.kind == "eeprom":
            with self._lock:
                self._calibration.apply_eeprom_packet(pkt)
        elif pkt.kind == "fpga_version":
            with self._lock:
                self._calibration.fpga_version = pkt.data.get("fpga_version", "")
        elif pkt.kind == "arm_version":
            with self._lock:
                self._calibration.arm_version = pkt.data.get("arm_version", "")
        elif pkt.kind == "auto_power_off":
            with self._lock:
                self._calibration.auto_power_off = bool(pkt.data.get("enabled", False))
        elif pkt.kind == "battery":
            raw_level = int(pkt.data.get("battery_level", 0))
            with self._lock:
                self._calibration.battery_level = raw_level
                self._battery_tracker.update(raw_level)

    def _send_command_wait(
        self,
        transport: ByteStreamTransport,
        cmd: bytes,
        rx_buf: bytearray,
        wait_s: float = 0.6,
        retries: int = 2,
    ) -> ParsedPacket | None:
        """Transmit one command and wait for an exact 4-byte echo ACK (with retries).

        Matches official APK ``y.java`` behavior: verifies ``bytes[3..6] == cmd[0..3]``
        and discards in-flight waveform sample packets while commands are executing.
        """
        expected_echo = cmd[:4]
        for attempt in range(max(0, int(retries)) + 1):
            if not self._session_active:
                return None
            transport.write(cmd)
            deadline = time.monotonic() + wait_s
            while self._session_active and time.monotonic() < deadline:
                waiting = transport.bytes_available()
                read_size = min(self._read_chunk_size, waiting) if waiting > 0 else 1024
                chunk = transport.read(read_size)
                if chunk:
                    rx_buf.extend(chunk)
                    for pkt in extract_packets(rx_buf):
                        self._handle_parsed_packet(pkt)
                        if (pkt.cmd_type, pkt.cmd_code, pkt.param1, pkt.param2) == (
                            expected_echo[0],
                            expected_echo[1],
                            expected_echo[2],
                            expected_echo[3],
                        ):
                            return pkt
            if attempt < retries:
                logger.debug(
                    "%s command %s timed out (attempt %d/%d); retrying",
                    self._source_name,
                    expected_echo.hex(" "),
                    attempt + 1,
                    retries + 1,
                )
        logger.warning(
            "%s command %s did not receive exact ACK after %d attempts",
            self._source_name,
            expected_echo.hex(" "),
            max(0, int(retries)) + 1,
        )
        return None

    def _stop_streaming(
        self,
        transport: ByteStreamTransport,
        rx_buf: bytearray,
        assembler: SampleAssembler,
        roll_buffer: RollSampleBuffer | None = None,
    ) -> None:
        """Halt active continuous streaming and drain any trailing sample packets."""
        self._send_command_wait(
            transport,
            cmd_stop_sampling(),
            rx_buf,
            wait_s=0.5,
            retries=1,
        )
        try:
            transport.reset_buffers()
        except Exception:
            pass
        rx_buf.clear()
        assembler.reset()
        if roll_buffer is not None:
            roll_buffer.reset()

    @staticmethod
    def _relays_changed(prev: ScopeConfig | None, curr: ScopeConfig) -> bool:
        if prev is None:
            return True
        return (
            prev.ch1.vdiv != curr.ch1.vdiv
            or prev.ch2.vdiv != curr.ch2.vdiv
            or prev.ch1.coupling != curr.ch1.coupling
            or prev.ch2.coupling != curr.ch2.coupling
        )

    def _apply_config_sequence(
        self,
        transport: ByteStreamTransport,
        params: dict[str, Any],
        rx_buf: bytearray,
        assembler: SampleAssembler,
        prev_config: ScopeConfig | None = None,
        roll_buffer: RollSampleBuffer | None = None,
    ) -> ScopeConfig:
        config = ScopeConfig.from_params(params)
        assembler.reset()
        if roll_buffer is not None:
            roll_buffer.reset()
        with self._lock:
            calibration = self._calibration
        for cmd in build_config_commands(config, calibration=calibration):
            if not self._session_active:
                break
            self._send_command_wait(transport, cmd, rx_buf, wait_s=0.5, retries=2)
        if self._session_active and self._relays_changed(prev_config, config):
            # Brief settle window after mechanical front-end relay transitions.
            self._sleep_interruptible(0.04)
        return config

    def _sleep_interruptible(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while self._session_active and time.monotonic() < deadline:
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def _run_transport_session(self, transport: ByteStreamTransport) -> None:
        rx_buf = bytearray()
        assembler = SampleAssembler()
        roll_buffer = RollSampleBuffer(capacity=DEFAULT_MEMORY_DEPTH)
        streaming = False
        now = time.monotonic()
        last_start_cmd = 0.0
        last_frame_time = now
        last_rx_time = now
        last_keepalive = now
        last_battery_poll = now

        with self._lock:
            params = dict(self._params)
            self._config_dirty = False

        config = ScopeConfig.from_params(params)
        try:
            transport.reset_buffers()
        except Exception:
            pass

        # Stop any lingering stream from a previous session before handshake.
        self._stop_streaming(transport, rx_buf, assembler, roll_buffer=roll_buffer)

        # Handshake matching APK i.a(nVar): FPGA version, calibration/LUT/config
        # EEPROM pages (0, 4, 5, 7..12, 16), ARM version, and initial battery poll.
        init_sequence: list[tuple[bytes, float]] = [
            (cmd_read_fpga_version(), 0.8),
            *((cmd_read_eeprom(page), 1.5) for page in EEPROM_STARTUP_PAGES),
            (cmd_read_arm_version(), 0.8),
            (cmd_read_battery_level(), 1.0),
        ]
        for init_cmd, timeout_s in init_sequence:
            if not self._session_active:
                return
            self._send_command_wait(transport, init_cmd, rx_buf, wait_s=timeout_s, retries=2)

        config = self._apply_config_sequence(
            transport,
            params,
            rx_buf,
            assembler,
            prev_config=None,
            roll_buffer=roll_buffer,
        )
        last_battery_poll = time.monotonic()

        try:
            while self._session_active:
                with self._lock:
                    dirty = self._config_dirty
                    if dirty:
                        params = dict(self._params)
                        self._config_dirty = False
                    pending_apo = self._pending_auto_power_off
                    self._pending_auto_power_off = None
                    running = bool(self._params.get("running", True))

                if pending_apo is not None:
                    if streaming:
                        self._stop_streaming(transport, rx_buf, assembler, roll_buffer=roll_buffer)
                        streaming = False
                    self._send_command_wait(
                        transport,
                        cmd_set_auto_power_off(pending_apo),
                        rx_buf,
                        wait_s=0.8,
                        retries=2,
                    )

                if dirty:
                    if streaming:
                        self._stop_streaming(transport, rx_buf, assembler, roll_buffer=roll_buffer)
                        streaming = False
                    config = self._apply_config_sequence(
                        transport,
                        params,
                        rx_buf,
                        assembler,
                        prev_config=config,
                        roll_buffer=roll_buffer,
                    )
                    now = time.monotonic()
                    last_frame_time = now
                    last_rx_time = now

                if not running or config.enabled_channels_count == 0:
                    if streaming:
                        self._stop_streaming(transport, rx_buf, assembler, roll_buffer=roll_buffer)
                        streaming = False
                    now = time.monotonic()
                    if (now - last_keepalive) >= self._keepalive_interval_s:
                        # Lightweight heartbeat keeps TCP/WiFi link and scope idle timer alive.
                        self._send_command_wait(
                            transport,
                            cmd_read_battery_level(),
                            rx_buf,
                            wait_s=0.6,
                            retries=1,
                        )
                        last_keepalive = time.monotonic()
                    time.sleep(0.02)
                    continue

                tb_s = config.effective_timebase_s
                hw_sample_rate = config.hardware_sample_rate_hz
                capture_window_s = max(0.05, 10.0 * tb_s)
                now = time.monotonic()

                if not streaming:
                    assembler.reset()
                    roll_buffer.reset()
                    transport.write(cmd_start_sampling())
                    streaming = True
                    last_start_cmd = now
                    last_frame_time = now
                    last_rx_time = now
                    last_keepalive = now

                waiting = transport.bytes_available()
                read_size = min(self._read_chunk_size, waiting) if waiting > 0 else min(8192, self._read_chunk_size)
                chunk = transport.read(read_size)
                now = time.monotonic()

                if chunk:
                    last_rx_time = now
                    rx_buf.extend(chunk)
                    with self._lock:
                        cal_ref = self._calibration
                    for pkt in extract_packets(rx_buf):
                        self._handle_parsed_packet(pkt)
                        if pkt.kind != "sample":
                            continue
                        if config.is_roll_mode:
                            frame = roll_buffer.push_packet(pkt, config, calibration=cal_ref)
                        else:
                            frame = assembler.push_packet(pkt, config, calibration=cal_ref)
                        if frame is None:
                            continue

                        last_frame_time = now
                        last_keepalive = now
                        vdiv1 = vdiv_volts(str(params.get("ch1_vdiv", "1V")))
                        vdiv2 = vdiv_volts(str(params.get("ch2_vdiv", "1V")))
                        trig_v = float(params.get("trigger_level", 0.0))

                        waveform = self._processor.to_waveform_dict(
                            raw_ch1=frame.ch1_raw,
                            raw_ch2=frame.ch2_raw,
                            vdiv_ch1=vdiv1,
                            vdiv_ch2=vdiv2,
                            zero_adc_ch1=float(config.ch1.vertical_position),
                            zero_adc_ch2=float(config.ch2.vertical_position),
                            sample_rate=hw_sample_rate,
                            timebase_s=tb_s,
                            trigger_level=trig_v,
                            trigger_x_pos=config.trigger_x_position,
                            trigger_source=str(params.get("trigger_source", "CH1")),
                            trigger_rising=(config.trigger_slope == TriggerSlope.RISING),
                            zoom_to_timebase=(not config.is_roll_mode),
                            timestamp=time.time(),
                            source=self._source_name,
                        )
                        waveform["capture_mode"] = "roll" if config.is_roll_mode else "normal"
                        if frame.roll_filled is not None:
                            waveform["roll_filled"] = int(frame.roll_filled)
                        with self._lock:
                            self._latest_waveform = waveform

                        single_done = config.trigger_mode == TriggerMode.SINGLE and (
                            not config.is_roll_mode
                            or (
                                frame.roll_filled is not None
                                and frame.roll_filled >= DEFAULT_MEMORY_DEPTH
                            )
                        )
                        if single_done:
                            self._stop_streaming(transport, rx_buf, assembler, roll_buffer=roll_buffer)
                            streaming = False
                            with self._lock:
                                self._params["running"] = False
                            break

                # Poll live battery mid-stream without interrupting continuous AA 04
                # acquisition (verified on ARM=20160608 / FPGA=20160518: ~8.5 ms RTT).
                if (
                    streaming
                    and (now - last_battery_poll) >= self._battery_poll_interval_s
                    and (now - last_start_cmd) >= 2.5
                ):
                    transport.write(cmd_read_battery_level())
                    last_battery_poll = now

                # In Auto trigger mode (and Roll mode, which always arms ROLL|AUTO),
                # the FPGA has a built-in ~1-2 s auto-trigger warmup before
                # free-running if no trigger edge occurs. Keep watchdogs above
                # the active slice/frame window + warmup margin.
                if streaming and (config.trigger_mode == TriggerMode.AUTO or config.is_roll_mode):
                    if config.is_roll_mode and config.roll_slice_samples > 0 and hw_sample_rate > 0.0:
                        watchdog_window_s = (config.roll_slice_samples / hw_sample_rate) + 2.0
                    else:
                        watchdog_window_s = capture_window_s
                    restart_delay = max(4.5, watchdog_window_s * 2.0 + 3.0)
                    stall_delay = max(8.0, watchdog_window_s * 3.0 + 5.0)
                    if (now - last_frame_time) >= stall_delay:
                        raise OSError(
                            f"No frames received from {self._source_name} scope for {now - last_frame_time:.1f}s"
                        )
                    if (now - last_frame_time) >= restart_delay and (now - last_start_cmd) >= restart_delay:
                        transport.write(cmd_start_sampling())
                        last_start_cmd = now
        finally:
            if streaming and transport.is_open:
                try:
                    transport.write(cmd_stop_sampling())
                except Exception:
                    pass

    def _reader_loop(self) -> None:
        with self._lock:
            transport = self._transport
            reconnect_factory = self._reconnect_factory
            reconnect_delay = self._reconnect_delay_s

        if transport is None:
            return

        try:
            while self._session_active:
                try:
                    self._run_transport_session(transport)
                    break
                except OSError as exc:
                    if not self._session_active:
                        break
                    logger.warning("%s link interrupted (%s).", self._source_name, exc)
                    if transport.is_open:
                        try:
                            transport.close()
                        except Exception:
                            pass
                    if reconnect_factory is None:
                        break
                    # Attempt transparent auto-reconnect until stopped.
                    reconnected: ByteStreamTransport | None = None
                    while self._session_active and reconnected is None:
                        self._sleep_interruptible(reconnect_delay)
                        if not self._session_active:
                            break
                        try:
                            reconnected = reconnect_factory()
                        except OSError as rec_exc:
                            logger.debug(
                                "%s reconnect attempt failed: %s",
                                self._source_name,
                                rec_exc,
                            )
                    if reconnected is None:
                        break
                    transport = reconnected
                    with self._lock:
                        self._transport = transport
                    logger.info("%s link re-established.", self._source_name)
        except Exception:
            logger.exception("Unexpected error in %s reader loop", self._source_name)
        finally:
            with self._lock:
                self._session_active = False
            if transport.is_open:
                try:
                    transport.close()
                except Exception:
                    pass
