# PROTOCOL_OSCILLOSCOPE.md — Hantek iDSO1070A / Voltcraft DSO Binary Wire Protocol

Complete binary wire protocol specification for the Hantek iDSO1070 / iDSO1070A / Voltcraft DSO (`IDS01070A V1.08`, `ARM=20160608`, `FPGA=20160518`), based primarily on [hhornbacher/idso1070-protocol](https://github.com/hhornbacher/idso1070-protocol), cross-checked against the official Android APK (`Idso1070-v0.56.9.apk`, decompiled with [JADX](https://github.com/skylot/jadx)), and verified against live hardware over USB CDC and WiFi TCP.

- **Related documentation:**
  - [PROTOCOL_WIFI_MICO.md](PROTOCOL_WIFI_MICO.md) — MXCHIP `EMW3162-P` (`MICO_SPP_2_1`) WiFi TCP SPP transport, Bonjour/mDNS discovery, and HTTP/JSON provisioning API
  - [HARDWARE.md](HARDWARE.md) — PCB teardown, IC map, and hardware architecture
- **Python implementation:**
  - [src/core/protocol/idso1070.py](../src/core/protocol/idso1070.py) — encoder, decoder, calibration, and sample assembler
  - [src/core/device/idso1070_session.py](../src/core/device/idso1070_session.py) — streaming session, ACK/retry state machine, and battery polling
  - [src/core/processor.py](../src/core/processor.py) — voltage scaling and fast-timebase Lanczos-sinc resampling

> **APK architecture note:** In the official Android APK, **100% of the wire protocol** lives in Java (`com.hantek.idso1070.a.*`). Native code (`libidso1070-native-lib.so`) only provides software math/interpolation (`lerp_*`, `measure_*`, `SoftFind*TriggerPosition`).

---

## 1. Transport & Wire Framing

Both **USB CDC-ACM** and **WiFi TCP SPP** carry the exact same binary protocol:

- **USB CDC Serial** ([macos_usb.py](../src/core/device/platforms/macos_usb.py), macOS-specific, deactivated in main app):
  - USB IDs: `VID = 0x0483`, `PID = 0x5740` (STM32F205 `USB_OTG_FS`, 12 Mbps Full-Speed).
  - macOS device path: `/dev/cu.usbmodem*` (preferred over `/dev/tty.*`).
  - Framing: `8N1`, no flow control, `4,000,000` bps (fallback `115,200` bps), `0.5 s` read/write timeout.
- **WiFi TCP SPP** ([wifi_tcp.py](../src/core/device/platforms/wifi_tcp.py), details in [PROTOCOL_WIFI_MICO.md](PROTOCOL_WIFI_MICO.md)):
  - TCP port `8870` (`TCP_NODELAY = true`) via the `EMW3162-P` (`MICO_SPP_2_1`) serial bridge (`921,600` bps internal UART to MCU/FPGA).

### 1.1 Host → Scope Commands
- **Standard command (4 bytes):** `[cmd_type, cmd_code, param1, param2]`
- **EEPROM write command `0xEE 0xCC` (509 bytes):** `[0xEE, 0xCC, page, 0x00, data[0..99], 0x00 * 404, 0xCE]`

### 1.2 Scope → Host Response Frames (509 Bytes)
Every response (register ACK, EEPROM read, status, or waveform sub-packet) is a fixed **509-byte** frame (`p.java`):

| Byte Offset | Size | Value / Meaning |
|---|---|---|
| `0..1` | 2 B | Header magic: `0xFF 0x01` |
| `2` | 1 B | Rolling packet sequence counter (`uint8`) |
| `3..6` | 4 B | **Command echo** (`[cmd_type, cmd_code, param1, param2]`, used to ACK commands) |
| `7..507` | 501 B | Payload (command-specific) |
| `508` | 1 B | Footer magic: `0xCE` |

> **ACK & retry behavior (`y.java`):** Commands are sent strictly one at a time. The host waits for a 509-byte reply whose bytes `3..6` match all 4 bytes of the sent command (`cmd[0..3]`), discarding in-flight sample packets while commands are executing, and retries on timeout (APK defaults: `1000 ms`, `2000 ms` for EEPROM reads, `5000 ms` for battery polls).

---

## 2. Top-Level Command Categories

| Byte 0 (`cmd_type`) | Category | Description |
|---|---|---|
| `0x55` | **FPGA** | Write FPGA control registers (`h.java`, opcodes `0x01..0x16`) |
| `0x57` | **ARM / State** | STM32F205 queries & power management (battery, ARM version / stop, auto power-off) |
| `0xAA` | **Control** | FPGA version query (`0x02`) and start continuous sampling (`0x04`) |
| `0xEE` | **EEPROM** | Read (`0xAA`) and write (`0xCC`) calibration & config pages (`0..77`) |

---

## 3. FPGA Register Commands (`0x55 <opcode> <param1> <param2>`)

Defined in `com.hantek.idso1070.a.h` and encoded in `com.hantek.idso1070.a.i`:

| Opcode | Enum Name | `param1` | `param2` | Notes |
|---|---|---|---|---|
| `0x01` | `FORCE_TRIGGER` | `0x00` | `0x00` | Force immediate trigger (halts active stream if sent mid-capture; unused in APK UI) |
| `0x02` | `TRIGGER_MODE` | bitmask | `0x00` | Capture mode, sweep mode, analog/digital mode (see §3.1) |
| `0x03` | `SET_RELAY` | relay byte | gnd flag | Vertical attenuator relays & AC/DC/GND coupling (see §3.2) |
| `0x04` | `CHANNEL_SELECTION` | `0..3` | `0x00` | ADC / interleaving channel mode (see §3.3) |
| `0x05` | `TRIGGER_SOURCE` | bitmask | `0x00` | Trigger source, analog/digital bit, slope (see §3.4) |
| `0x06` | `CHANNEL_VOLTS_DIV_125` | bitmask | `0x00` | 1-2-5 PGA gain step for CH1 & CH2 (see §3.2) |
| `0x07` | `PRE_TRIGGER_LENGTH` | `len & 0xFF` | `(len >> 8) & 0xFF` | `int(samples_per_frame * trig_x_pos) + 5` |
| `0x08` | `POST_TRIGGER_LENGTH` | `len & 0xFF` | `(len >> 8) & 0xFF` | `int(samples_per_frame * (1.0 - trig_x_pos))` |
| `0x09` | `RAM_START_POSITION` | — | — | Defined in enum, unused in APK |
| `0x0A` | `RESERVED_DATA_OUTPUT` | — | — | Defined in enum, unused in APK |
| `0x0B` | `CH1_PWM` | `pwm & 0xFF` | `(pwm >> 8) & 0x0F` | 12-bit (`0..4095`) CH1 vertical offset DAC |
| `0x0C` | `CH2_PWM` | `pwm & 0xFF` | `(pwm >> 8) & 0x0F` | 12-bit (`0..4095`) CH2 vertical offset DAC |
| `0x0D` | `TRIGGER_PWM` | `pwm & 0xFF` | `(pwm >> 8) & 0x0F` | 12-bit (`0..4095`) trigger comparator threshold DAC |
| `0x0E` | `LOGIC_ANALYZER_1` | — | — | Reserved digital/LA register (unused in iDSO1070A) |
| `0x0F` | `LOGIC_ANALYZER_2` | — | — | Reserved digital/LA register |
| `0x10` | `LOGIC_ANALYZER_3` | — | — | Reserved digital/LA register |
| `0x11` | `SAMPLE_RATE` | bitmask | `0x00` | 125 MHz PLL & 2× interleaved ADC flags (see §3.5) |
| `0x12` | `FREQ_DIV_LOW` | `div & 0xFF` | `(div >> 8) & 0xFF` | Lower 16 bits of 32-bit timebase divider (see §3.6) |
| `0x13` | `FREQ_DIV_HIGH` | `(div >> 16) & 0xFF` | `(div >> 24) & 0xFF` | Upper 16 bits of 32-bit timebase divider |
| `0x14` | `SERIAL_BAUD_RATE` | — | — | Defined in enum, unused in APK |
| `0x15` | `RAM_CHANNEL_SELECTION` | mode | `0x00` | `0x00`=CH1+CH2, `0x08`=CH1 only, `0x09`=CH2 only, `0x01`=None |
| `0x16` | `READ_RAM_COUNT` | `cnt & 0xFF` | `((pkts-1)<<4) \| ((cnt>>8)&0x0F)` | Sample count & packet count per frame (see §3.3) |

---

### 3.1 `TRIGGER_MODE` (`0x55 0x02 <p1> 0x00`)

| Bit | Value `1` | Value `0` |
|---|---|---|
| Bit 0 | `ROLL` capture mode | Normal / Scan |
| Bit 1 | `AUTO` trigger sweep | Normal / Single |
| Bit 2 | `SINGLE` trigger sweep | Auto / Normal |
| Bit 3 | `SCAN` (non-Normal) capture *(stalls `FPGA=20160518`!)* | `NORMAL` capture |
| Bit 4 | `DIGITAL` (LA) mode *(drops WiFi bridge on analog scope!)* | `ANALOG` scope mode |
| Bit 5 | Always `0` | — |

> **Stock FPGA `ROLL` / `SCAN` behavior (`FPGA=20160518`):** Live probing confirms that setting Bit 3 (`SCAN`, `0x08`/`0x0A`/`0x0B`) emits only invalid status packets (`valid_sample = 0`) and setting Bit 4 (`DIGITAL`, `0x12`/`0x13`) drops the link. Setting `0x03` (`ROLL | AUTO`, `SCAN = 0`) does not stream sub-packets incrementally at full `N=2000` depth, **but** eliminates the initial `2×` auto-trigger warmup penalty on untriggered captures. Combined with a 1-packet `READ_RAM_COUNT` fast slice (`55 16 FA 00`), `0x03` yields continuous scrolling updates **~8× faster** (dual-ch) / **~4× faster** (single-ch).

---

### 3.2 Vertical Gain, Relays & Coupling (`0x55 0x06` and `0x55 0x03`)

Vertical sensitivity uses **three hardware stages** per channel: a 1-2-5 PGA (`0x06`) plus **two separate attenuator relays** (`0x03`):

#### Stage 1: `CHANNEL_VOLTS_DIV_125` (`0x55 0x06 <p1> 0x00`)
- Bits `1:0` = CH1 multiplier, Bits `3:2` = CH2 multiplier, Bits `5:4` = `0`:
  - `0b00` (`0`) → `10 mV`, `100 mV`, `1 V`
  - `0b01` (`1`) → `20 mV`, `200 mV`, `2 V`
  - `0b10` (`2`) → `50 mV`, `500 mV`, `5 V`

#### Stage 2: Attenuator Relays (`0x55 0x03 <p1> 0x00`)
Each channel has **two** independent attenuator relays with **different switching thresholds** (`i.java:12–114`):

| Channel | Relay | Low-Range Value | High-Range Value | Switch Threshold |
|---|---|---|---|---|
| **CH1** | Relay 1 (A) | `0x7F` (`10 mV .. 500 mV`) | `0x80` (`1 V .. 5 V`) | **`>= 1 V`** |
| **CH1** | Relay 2 (B) | `0xFD` (`10 mV .. 50 mV`) | `0x02` (`100 mV .. 5 V`) | **`>= 100 mV`** |
| **CH2** | Relay 1 (C) | `0xBF` (`10 mV .. 500 mV`) | `0x40` (`1 V .. 5 V`) | **`>= 1 V`** |
| **CH2** | Relay 2 (D) | `0xFB` (`10 mV .. 50 mV`) | `0x04` (`100 mV .. 5 V`) | **`>= 100 mV`** |

*(Encoding pattern: enabling a relay bit sends `1 << n`; disabling it sends the inverted mask `~(1 << n)`.)*

#### Stage 3: Coupling Relays (`0x55 0x03 <p1> <p2>`)

| Channel | AC | DC | GND |
|---|---|---|---|
| **CH1** | `p1=0x10, p2=0x00` | `p1=0xEF, p2=0x00` | `p1=0xFF, p2=0x01` |
| **CH2** | `p1=0x01, p2=0x00` | `p1=0xFE, p2=0x00` | `p1=0xFF, p2=0x02` |

> **Hardware GND note:** On `IDS01070A V1.08`, the `GND` coupling command does not physically ground the ADC input; both the official APK (`u.java:447, 522, 587`) and `DSO-VOLTCRAFT` synthesize a flat trace at `vertical_position` in software when `GND` is selected. Allow ~40 ms settle time after V/div or AC/DC relay transitions to avoid mechanical bounce glitches.

#### Vertical Offset & Trigger DAC Mapping (`0x0B`, `0x0C`, `0x0D`)
Screen positions are clamped to **`[8, 248]`** (`CENTER_SAMPLE = 128`, active span = `240` counts = **`30.0` counts/div** across 8 vertical divisions) and linearly mapped to the 12-bit PWM DAC using EEPROM page 0 calibration bounds `[pwm_low, pwm_high]`:

$$\text{PWM} = \text{pwm\_low} + \frac{\text{pos} - 8}{240} \cdot (\text{pwm\_high} - \text{pwm\_low})$$

Voltage conversion from raw unsigned 8-bit ADC samples:

$$V = \frac{\text{raw\_adc} - \text{zero\_adc}}{30.0} \cdot V_{\text{div}}$$

---

### 3.3 Channel & RAM Readout Selection (`0x04`, `0x15`, `0x16`)

Let `fast_single = (enabled_channels == 1) and (timebase <= 1 us/div)` (`i.java:303–305`):

- **`CHANNEL_SELECTION` (`0x55 0x04 <p1> 0x00`):**
  - `0x00`: CH1 only AND `fast_single` (200/250 MSa/s interleaved ADC)
  - `0x01`: CH2 only AND `fast_single` (200/250 MSa/s interleaved ADC)
  - `0x02`: Dual-channel, **OR single-channel at `>= 2 us/div`** *(sending `0x03` disables both ADCs and produces zero-padded readout!)*
  - `0x03`: Both channels disabled
- **`RAM_CHANNEL_SELECTION` (`0x55 0x15 <p1> 0x00`):**
  - `0x00`: Both CH1 & CH2 enabled
  - `0x08`: CH1 only
  - `0x09`: CH2 only
  - `0x01`: Both disabled
- **`READ_RAM_COUNT` (`0x55 0x16 <p1> <p2>`):**
  - Default `samples_per_frame = 2000` (except **`2500`** at `5 us/div`).
  - `packets_per_frame = (samples_per_frame * num_enabled_channels) / 500` → **4** packets single-channel (`5` at `5 us/div`), **8** packets dual-channel (`10` at `5 us/div`).
  - Count `N`:
    - 2 channels: `N = samples_per_frame` (`2000`, or `2500` at `5 us/div`)
    - 1 channel + `fast_single`: `N = int(samples_per_frame * trig_x / 2 + samples_per_frame * (1 - trig_x))` (`1500` at `trig_x = 0.5`)
    - 1 channel + `>= 2 us/div`: `N = samples_per_frame // 2` (`1000`, or `1250` at `5 us/div`)
  - Encoded as `p1 = N & 0xFF`, `p2 = ((packets_per_frame - 1) << 4) | ((N >> 8) & 0x0F)`.

---

### 3.4 `TRIGGER_SOURCE` (`0x55 0x05 <p1> 0x00`)

| Bits | Meaning |
|---|---|
| Bits `1:0` | `0b00`=CH2, `0b01`=CH1, `0b10`=EXT, `0b11`=EXT10/ALT |
| Bits `3:2` | `0b00` |
| Bit `4` | `1`=Analog mode, `0`=Digital mode |
| Bit `5` | `0` |
| Bit `7` | `1`=Rising edge, `0`=Falling edge |

---

### 3.5 `SAMPLE_RATE` (`0x55 0x11 <p1> 0x00`)

Verified live via rising/falling edge width ratios on `FPGA=20160518`:

- **Bit 0 (`0x01`):** `1` for `5 ns/div .. 200 ns/div` (switches the ADC base clock PLL from **100 MHz** to **125 MHz** → **125 MSa/s** dual-channel or **250 MSa/s** interleaved single-channel); `0` for `500 ns/div .. 500 s/div` (**100 MHz** base clock → `100 MHz / (div + 1)` dual-channel, or **200 MSa/s** interleaved single-channel at `500 ns/div .. 1 us/div`).
- **Bit 1 (`0x02`):** `1` when **single-channel** AND `5 ns/div .. 1 us/div` (enables 2× interleaved ADC mode: **200 MSa/s** at `500 ns .. 1 us/div`, **250 MSa/s** at `5 ns .. 200 ns/div`); `0` when dual-channel or `>= 2 us/div`.

| Timebase Range | Dual-CH `SAMPLE_RATE` / Clock | Single-CH `SAMPLE_RATE` / Clock | Display Zoom Factor (`2000` pts / 10 divs) |
|---|---|---|---|
| `5 ns .. 200 ns/div` | `0x01` / **125 MSa/s** | `0x03` / **250 MSa/s** | Dual: `320×..8×`, Single: `160×..4×` |
| `500 ns/div` | `0x00` / **100 MSa/s** | `0x02` / **200 MSa/s** | Dual: `4×`, Single: `2×` |
| `1 us/div` | `0x00` / **100 MSa/s** | `0x02` / **200 MSa/s** | Dual: `2×`, Single: `1×` (native) |
| `2 us/div` | `0x00` / **100 MSa/s** | `0x00` / **100 MSa/s** | `1×` (native `2000` pts) |
| `5 us/div` | `0x00` / **50 MSa/s** (`div=1`) | `0x00` / **50 MSa/s** (`div=1`) | `1×` (native `2500` pts) |
| `10 us .. 500 s/div` | `0x00` / `100 MHz / (div + 1)` | `0x00` / `100 MHz / (div + 1)` | `1×` (native `2000` pts) |

---

### 3.6 Timebase Frequency Divider (`0x12` & `0x13`)

32-bit unsigned divider split across `FREQ_DIV_LOW (0x12)` and `FREQ_DIV_HIGH (0x13)` (`sample_rate = 100 MHz / (div + 1)` for `>= 2 us/div`):

| Timebase (`z.java`) | Divider | Timebase | Divider | Timebase | Divider |
|---|---|---|---|---|---|
| `5 ns/div .. 2 us/div` | `0` | `500 us/div` | `249` | `500 ms/div` | `249,999` |
| `5 us/div` | `1` | `1 ms/div` | `499` | `1 s/div` | `499,999` |
| `10 us/div` | `4` | `2 ms/div` | `999` | `2 s/div` | `999,999` |
| `20 us/div` | `9` | `5 ms/div` | `2,499` | `5 s/div` | `2,499,999` |
| `50 us/div` | `24` | `10 ms/div` | `4,999` | `10 s/div` | `4,999,999` |
| `100 us/div` | `49` | `20 ms/div` | `9,999` | `20 s/div` | `9,999,999` |
| `200 us/div` | `99` | `50 ms/div` | `24,999` | `50 s/div` | `24,999,999` |
| | | `100 ms/div` | `49,999` | `100 s/div` | `49,999,999` |
| | | `200 ms/div` | `99,999` | `200 s/div` | `99,999,999` |
| | | | | `500 s/div` | `249,999,999` |

---

## 4. ARM / State (`0x57`) & Control (`0xAA`) Commands

| Command Bytes | Name | Response Payload (`bytes[7..507]`) |
|---|---|---|
| `57 03 00 00` | Read Battery Level | `payload[0]` = battery percentage `0..100` (bytes `1..500` always `0x00`) |
| `57 04 00 00` | Read ARM Version / Stop Sampling | `payload[0..7]` = 8-byte ASCII ARM firmware version (e.g. `20160608`) |
| `57 05 00 00` | Enable Auto Power-Off | Echo ACK (`57 05 00 00`) |
| `57 06 00 00` | Disable Auto Power-Off | Echo ACK (`57 06 00 00`) |
| `AA 02 00 00` | Read FPGA Version | `payload[6..13]` = 8-digit FPGA version (`0x30 + byte`, e.g. `20160518`) |
| `AA 04 00 00` | Start Continuous Sampling | Streams 509-byte waveform sub-packets continuously until `57 04 00 00` |

### 4.1 Waveform Sub-Packet Format (`AA 04 00 00`)
- **`byte[7]` (`payload[0]`) — Status & Index byte:**
  - Bits `3:0` (`& 0x0F`): Sub-packet index (`0 .. packets_per_frame - 1`)
  - Bit `4` (`0x10`): `wave_found` / trigger occurred flag
  - Bit `5` (`0x20`): `valid_sample` (acquisition complete; if `0`, packet is discarded)
  - Bit `6` (`0x40`): `trigger_compared`
- **`byte[8..507]` (`payload[1..500]`) — 500 unsigned 8-bit ADC samples:**
  - **Dual-channel (8 or 10 packets):** 250 interleaved pairs `[CH1_0, CH2_0, CH1_1, CH2_1, ...]` per packet.
  - **Single-channel (4 or 5 packets):** 500 contiguous samples per packet (~66% higher WiFi FPS than dual-channel: ~15.3 fps vs. ~9.2 fps at `500 us/div`).
  - **Single-channel interleaved (`<= 1 us/div`):** Applies 256-entry signed LUT correction from EEPROM pages `7–12` (`u.java:77–143`). Live verification on `ARM=20160608 / FPGA=20160518` confirms that odd/even sample swapping (per EEPROM page `4`, `l.b[16]`/`l.b[17]`) is required **only at 250 MSa/s** (`<= 200 ns/div`, `SAMPLE_RATE=0x03`, 125 MHz PLL), whereas **200 MSa/s** (`500 ns .. 1 us/div`, `SAMPLE_RATE=0x02`, 100 MHz PLL) arrives in chronological order. Followed by windowed-sinc interpolation/zoom when `frame_span > 10 * timebase_s`.

### 4.2 Streaming & Auto-Trigger Timing Quirks (Verified on `FPGA=20160518`)
- **Continuous Streaming (`AA 04 00 00`):** Sending `Start Sampling` once puts the FPGA into continuous streaming. Re-sending `AA 04 00 00` mid-stream interrupts in-flight frames and resets the hardware trigger timer. Always send `Stop` (`57 04 00 00`) and drain trailing packets before reconfiguring `0x55` registers or pausing.
- **Hardware Auto-Trigger Warmup (`55 02 02 00`):** In `Auto` trigger mode, if the signal does not cross `trigger_level`, the FPGA emits an untriggered status packet (`head = 0x40`, `valid_sample = 0`, payload `0xE2`) and waits **~2.0 s** before entering free-running Auto streaming (`head = 0x60..0x67`, `valid_sample = 1`, `wave_found = 0`). Do **not** re-send `AA 04 00 00` or any `0x55` command (including `FORCE_TRIGGER` `55 01`) during this 2.0 s window—any `0x55` command halts streaming and resets the timer. Keep stream-restart/stall watchdogs well above 2.0 s (e.g. `>= 4.5 s` restart, `>= 8.0 s` reconnect).
- **Fast-Slice Roll Mode (`55 02 03 00` + `55 16 FA 00`, Verified on `FPGA=20160518`):** At slow timebases (`>= 50 ms/div`), setting `PRE_TRIGGER_LENGTH = 5`, `POST_TRIGGER_LENGTH = slice_samples - 5`, `READ_RAM_COUNT = 55 16 FA 00` (`250` dual-ch / `500` single-ch, `1` packet/burst), and `TRIGGER_MODE = 0x03` (`ROLL | AUTO`) yields continuous 1-packet bursts assembled host-side in `RollSampleBuffer`:
  - `50 ms/div` (`4 kSa/s`): **73.7 ms** (~13.6 fps) vs ~550 ms full-frame
  - `100 ms/div` (`2 kSa/s`): **136.5 ms** (~7.3 fps dual-ch) / **261.5 ms** (~3.8 fps single-ch) vs ~1,090 ms full-frame
  - `200 ms/div` (`1 kSa/s`): **261.0 ms** (~3.8 fps) vs ~2,090 ms full-frame
  - `500 ms/div` (`400 Sa/s`): **635.0 ms** (~1.6 fps) vs ~5,090 ms full-frame
  - `1 s/div` (`200 Sa/s`): **1,210 ms** (~0.83 fps) vs ~10,090 ms full-frame

### 4.3 Battery Telemetry (`57 03 00 00`, Verified on `ARM=20160608`)
- **Firmware Behavior:** Returns `FF 01 <seq> 57 03 00 00 <pct> 00 ... 00 CE` with only `payload[0]` populated (`0..100` SoC%). Neither raw battery millivolts nor the standalone Li-ion charger IC's charge/full status is exposed over `0x57`.
- **Safe Mid-Stream Polling:** Unlike `0x55` register writes or `57 04` stop commands, `57 03 00 00` can be sent during active `AA 04 00 00` streaming (~8.5 ms RTT) without interrupting waveform capture. `IDSO1070StreamSession` polls every **10 s** while streaming and every **4 s** while paused (acting as idle keepalive).
- **App-Side Derived Telemetry ([battery.py](src/core/device/battery.py)):** Applies a 3-sample median filter to suppress ±1% WiFi TX load ripple, maps percentage to estimated single-cell 18650 voltage (`3.20 V – 4.20 V`), infers charging from USB 5 V or rising WiFi trend, and estimates remaining runtime when discharging.

---

## 5. EEPROM Calibration & Config Pages (`0xEE`)

- **Read page:** `EE AA <page> 0x00` (4 bytes) → 100-byte payload in `bytes[7..106]`.
- **Write page:** `EE CC <page> 0x00 <100 bytes> <404 zero bytes> CE` (509 bytes, valid pages `0..77`).

Startup pages read during handshake (`i.java:404–417` + Page `5` identity):

| Page | Contents (`bytes[7..106]`) |
|---|---|
| **`0` (`0x00`)** | 50 little-endian `uint16` calibration words (`100` bytes):<br>• Words `0..17`: CH1 `[pwm_low, pwm_high]` for the 9 V/div ranges (`10 mV .. 5 V`)<br>• Words `18..35`: CH2 `[pwm_low, pwm_high]` for the 9 V/div ranges<br>• Words `36..37`: **CH1 internal trigger** `[low, high]` PWM<br>• Words `38..39`: **EXT trigger** `[low, high]` PWM *(may be `< 500`, e.g. `(372, 1355)` on live unit—do not apply CH2's `[500, 4000]` clamp)*<br>• Words `40..41`: **CH2 internal trigger** `[low, high]` PWM (falls back to CH1 if outside `[500, 4000]`) |
| **`4` (`0x04`)** | 40 little-endian `int16`s (`l.b`): `l.b[16]` (CH1, swap if `== 0`) and `l.b[17]` (CH2, swap if `!= 0`) select odd/even sample swap order in 250 MSa/s interleaved mode |
| **`5` (`0x05`)** | Null-terminated ASCII identity: `bytes[0..11]` = `user_name` (e.g. `IDSO`), `bytes[12..23]` = `product_name` (e.g. `IDSO1070A`) |
| **`7, 8, 9`** | CH1 256-byte signed (`int8`) interleaved ADC correction LUT (`100 + 100 + 56` bytes → `l.e[0][0..255]`) |
| **`10, 11, 12`** | CH2 256-byte signed (`int8`) interleaved ADC correction LUT (`100 + 100 + 56` bytes → `l.e[1][0..255]`) *(Note: APK `v0.56.9` has a copy-paste bug in `u.java:992,999` writing pages 11 & 12 into CH1 instead of CH2; fixed in `DSO-VOLTCRAFT`)* |
| **`16` (`0x10`)** | `byte[7] == 0` → Auto Power-Off enabled; non-zero (`0xFF`) → disabled |

---

## 6. Startup Sequence & Auto-Setup (`d.java`)

### 6.1 Startup Sequence
1. Stop any lingering stream (`57 04 00 00`) and flush receive buffers.
2. Send `AA 02 00 00` (FPGA version) + read EEPROM pages `0, 4, 5, 7, 8, 9, 10, 11, 12, 16`.
3. Send `57 04 00 00` (ARM version) + `57 03 00 00` (initial battery level).
4. Send ordered FPGA config batch (`i.b(nVar)`): channel/RAM selection → V/div 1-2-5 + 4 attenuator relays + CH1/CH2 PWM → sample rate + freq div + pre/post trigger + RAM count → trigger source/mode/level → CH1/CH2 coupling → trigger mode arm → wait ~40 ms on relay changes → `AA 04 00 00` (start continuous sampling).
5. Poll `57 03 00 00` periodically for battery telemetry / keepalive.

### 6.2 Auto-Setup State Machine (`d.java`)
1. Reset to `AUTO` trigger, `AC` coupling, `5 V/div`, `2 us/div`, center vertical (`128`), CH1 only.
2. **Find CH1 V/div:** Check `60 < Vpp_counts < 224` at `2 us/div` and `10 ms/div`; if too small, step down one V/div toward `10 mV/div` and repeat.
3. **Find CH2 V/div:** Same loop on CH2 alone.
4. **Find Timebase:** Starting from `5 ns/div` up to `100 ms/div`, step slower until measured cycle count is `4 <= cycles <= 10`.
5. Enable whichever channel(s) had signal; if both active, offset CH1 to `188` (+2 div) and CH2 to `68` (-2 div).

---

## 7. `DSO-VOLTCRAFT` Implementation & Verification Status

All protocol features above are implemented in [src/core/protocol/idso1070.py](src/core/protocol/idso1070.py), [src/core/device/idso1070_session.py](src/core/device/idso1070_session.py), and [src/core/processor.py](src/core/processor.py), and verified against live hardware (`ARM=20160608 / FPGA=20160518`, 1 kHz 2 Vpp cal signal over WiFi TCP):

- Relay 1 (`>= 1 V`) and Relay 2 (`>= 100 mV`) attenuator thresholds verified (`500 mV/div`: `2.017 Vpp`, zero clipping).
- Native single-channel (`4`/`5` packets) and dual-channel (`8`/`10` packets) acquisition verified.
- `SAMPLE_RATE` 125 MHz PLL (`Bit 0`) and 200/250 MSa/s interleaved (`Bit 1`) verified with EEPROM LUT + 250 MSa/s phase swap and Lanczos-3 fast-timebase zoom (`span / (10 * timebase_s) == 1.0000`, consistent ~285 ns rise time from `1 us/div` down to `100 ns/div`).
- Full EEPROM pages `0, 4, 5, 7–12, 16`, EXT trigger calibration, Auto Power-Off (`57 05`/`57 06`), EEPROM write (`0xEE 0xCC`), and strict 4-byte echo ACK + retry loop verified.
- Fast-slice hardware Roll capture (`TRIGGER_MODE = 0x03`, `READ_RAM_COUNT = 55 16 FA 00`, `RollSampleBuffer`) verified from `50 ms/div` through `1 s/div` (plus `2 s/div` timebase support) over WiFi TCP (`~7.5×–8.3×` dual-ch / `~4×` single-ch speedup).
