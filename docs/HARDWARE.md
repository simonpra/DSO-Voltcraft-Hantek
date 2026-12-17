# HARDWARE.md — Hantek iDSO1070A / Voltcraft DSO (`IDS01070A V1.08`)

Hardware teardown and PCB inspection notes derived from the high-resolution board photograph ([_ASSETS/circuit_board_50MP.jpg](../_ASSETS/circuit_board_50MP.jpg)) and live hardware probing.

---

## 1. Board Identification

- **PCB Silkscreen:** `IDS01070A V1.08` (`2017-07`)
- **Board Barcode:** `612004631`
- **Silkscreen Family Note:** `1. high Sample Rate` / `2. high Bandwidth` (top-right, above ESD symbol)
- **WiFi Daughterboard:** `T77H497 REV.0` (`801217 GP`), carrying **MXCHIP `EMW3162-P`** (`MAC: C8:93:46:77:7C:11`, `CMIIT ID: 2015DP1509`)
- **USB Enumeration:** `VID = 0x0483`, `PID = 0x5740` (STMicroelectronics Virtual COM Port / CDC-ACM, `/dev/cu.usbmodem*` on macOS)

---

## 2. Bill of Materials & IC Map

| Designator | Part / Marking | Package | Function |
|---|---|---|---|
| **`U802`** | **Xilinx Spartan-3A `XC3S50A-4TQG144C`** | TQFP-144 | Main FPGA: ADC capture timing, trigger engine, and internal sample buffer (**3 × 18 Kbit = 54 Kbit ≈ 6.75 KB** BRAM → stock **6 Kpts** memory depth) |
| **`U18`** | **Dual 8-bit High-Speed ADC** (under aluminum heatsink) | LQFP-48 | AD9288 / MXT2088 class (125 MSa/s dual-ch, 250 MSa/s interleaved single-ch). Routed to FPGA top bank via 22 Ω resistor arrays (`220`: `R208`, `R209`, `R210`, `R211`, `R153`) |
| **`U5`** *(on daughterboard)* | **STMicroelectronics `STM32F205`** | LQFP-64 | 120 MHz ARM Cortex-M3 host MCU inside the `EMW3162-P` module; runs `MICO_SPP_2_1`, WiFi stack, and USB OTG FS |
| **`EMW3162-P`** | **MXCHIP WiFi Module** (Broadcom BCM43362) | Shielded module on 30-pin daughterboard | 2.4 GHz 802.11 b/g/n radio wired to the STM32F205 over 4-bit SDIO (`D0–D3, CLK, CMD` silkscreened on daughterboard), u.FL coaxial antenna (`ANT1` / `J5`) |
| **`U3`** *(unpopulated)* | **DNP — 16-bit Async SRAM footprint** | **44-pin TSOP-II** | Wired directly to FPGA right I/O bank; matches standard 10 ns 16-bit SRAM (`IS61LV25616AL` 512 KB / `IS61LV51216` 1 MB) |
| **Upper DNP** *(above `U3`)* | **DNP — Secondary Memory footprint** | **32-pin TSOP** | Wired directly to FPGA right I/O bank alongside `U3` |
| **`U35`, `U50`** | **NXP `HEF4052BT`** | SOIC-16 | Dual 4-channel analog multiplexers (vertical gain/attenuation/coupling switching) |
| **`U26`** | **TI `TLV274C`** | SOIC-14 | Quad op-amp (DC offset / trigger-level DAC buffering) |
| **`U12`, `U17`** | **`74HC595`** (`HC595`) | TSSOP-16 / SOIC-16 | 8-bit serial-in/parallel-out shift registers driving front-end relays, muxes, and status LEDs |
| **`U19`** | Small QFN near top-left shield | QFN | External trigger comparator / buffer |
| **Top Shield Cans (×2)** | Clip-on metal EMI shields | Through-hole clips | CH1 and CH2 analog front-ends (input attenuators, coupling, 70 MHz bandwidth-limiting stages) |

---

## 3. Headers, Switches, and Power

| Ref | Pins / Type | Location | Purpose |
|---|---|---|---|
| **`J12` (`ST Boot`)** | Slide switch | Bottom, right of USB-B port | STM32F205 `BOOT0` selector for built-in USB DFU / UART bootloader |
| **`J3`** | 5-pin header | Directly below `STM32F205` | STM32 SWD / UART debug header |
| **`J7`** | 6-pin header | Left of FPGA near `Trig` | Xilinx Spartan-3A JTAG header (`TMS`, `TDI`, `TDO`, `TCK`, `3V3`, `GND`) |
| **`J10`** | 5-pin header | Left of `EMW3162` daughterboard | Auxiliary / daughterboard interface |
| **`J4`** | 6-pin header (`-` / `+`) | Bottom-right | Power / charging / factory test interface |
| **`J8`** | 2-pin header | Above `J4` | Jumper / power header |
| **`S01` / `S02`** | Tactile pushbuttons | Bottom-right / bottom-left | Power and EasyLink / WiFi mode reset buttons |
| **`BAT1`** | 18650 cell holder | Left side (`BAT+` / `BAT-`) | Single 3.7 V 18650 Li-ion cell; enables floating, galvanically isolated measurements over WiFi |
| **`CAL` / `GND`** | Metal probe tabs | Top-left (`P1` / `P2`) | 1 kHz probe compensation square-wave output |

---

## 4. Architecture & Bandwidth Bottlenecks

```text
[CH1 / CH2 BNC] ──► [Shielded AFE + HEF4052BT] ──► [U18 Dual 8-bit ADC (250 MSa/s)]
                                                              │ (22 Ω arrays)
                                                              ▼
                                                [U802 Spartan-3A XC3S50A] ◄──► [DNP U3 44-pin SRAM]
                                                              │ (UART 921.6 kbps / bus)
                                                              ▼
                                            [T77H497 Daughterboard: EMW3162-P]
                                            ├─ STM32F205 USB_OTG_FS (12 Mbps) ──► USB-B Port
                                            └─ Broadcom 802.11n (SDIO) ─────────► u.FL Antenna (ANT1)
```

- **Why USB is limited to ~0.8–1 MB/s:** The USB Type-B port routes through `R89`/`R90` directly to the STM32F205's internal **`USB_OTG_FS`** (12 Mbps Full-Speed) PHY — there is no ULPI High-Speed (480 Mbps) PHY on the PCB.
- **Why stock memory depth is 6 Kpts:** The `XC3S50A` only has 3 × 18 Kbit (~6.75 KB) internal Block RAM, and the external SRAM footprints (`U3` and the 32-pin TSOP above it) are left unpopulated.
- **EMW3162 ↔ MCU/FPGA Serial Link:** Configured in `MICO_SPP_2_1` at **`921600` bps** (`MCU IOs -> Baurdrate`).

---

## 5. Hardware Modification Ideas

1. **External 2.4 GHz WiFi Antenna (Easy):**
   - Replace the small internal wire antenna on the u.FL connector (`ANT1`/`J5`) with an external RP-SMA 2.4 GHz dipole for lower packet loss and steadier WiFi throughput.
2. **Floating / Isolated Scope Operation (Easy):**
   - Install a quality 18650 cell in `BAT1` and stream over WiFi (`--wifi <ip>:8870`) to eliminate USB ground loops.
3. **ADC Heatsink Re-seating (Easy):**
   - The factory aluminum heatsink on `U18` has excess thermal compound oozing off one edge; re-seating it cleanly improves thermal stability during long captures.
4. **Custom STM32F205 Firmware (Intermediate):**
   - Use the `ST Boot` (`J12`) switch for USB DFU flashing and `J3` for SWD debugging to replace Virtual COM Port framing with raw USB Bulk endpoints or higher-rate UDP streaming.
5. **High-Speed USB 2.0 HS / USB 3.0 Bridge (Advanced — FPGA + Hardware):**
   - Because the `EMW3162` sits on a 30-pin daughterboard facing the `XC3S50A`, it can be replaced or tapped with an **FTDI FT232H/FT2232H** (480 Mbps USB HS, ~30–40 MB/s synchronous FIFO) or **FT601** (USB 3.0), paired with a custom Spartan-3A bitstream via `J7` (JTAG) for continuous ~30–40 MSa/s streaming.
6. **Deep Capture Memory Mod (Advanced — FPGA + SMD Soldering):**
   - Populate `U3` (44-pin TSOP-II) with a 10 ns 16-bit async SRAM (`IS61LV25616AL` = 512 KB or `IS61LV51216` = 1 MB) and enable an SRAM controller in a custom `XC3S50A` bitstream via `J7` (80×–160× deeper capture than stock 6 Kpts).
7. **Analog Front-End Inspection (Advanced):**
   - Pop the clip-on metal shield lids over CH1/CH2 to inspect the input RC compensation / 70 MHz low-pass filter network (hard Nyquist ceiling remains bounded by the 250 MSa/s interleaved ADC).
