# 10 — bladeRF 2.0 micro: TX output diagnosis (flash plan RETRACTED)

> Status: **PLAN RETRACTED (2026-10-08)** — see the UPDATE below. The board
> transmits correctly; no firmware/FPGA flash is needed. The document keeps the
> original analysis for traceability.

## UPDATE 2026-10-08 — flash plan retired; TX works

The earlier conclusion (“external RF switch stuck in SHUTDOWN → TX never reaches
the SMA → flash FW/FPGA”) was a **measurement artifact**: the switch config was
read **before** `enable_module()`, which is exactly when the band/SPDT bits are
programmed. Re-testing with the correct order shows the board is healthy:

| Test | Result |
|------|--------|
| `set_frequency(2.45e9)` + `select_band` + **`enable_module(TX)`** → `bladerf_get_rf_switch_config` | tx1_rfic_port=1 (TXB), tx1_spdt=**2 (LOWBAND**, RF1↔RF3), RSSI preamble −52 dB |
| Same reads **without** enabling | all-zero (the artifact) |
| pybladeRF `sync_tx`, tone +1 MHz, 2.45 GHz → HackRF tap | **+43.8 dBFS at 2451.000 MHz** |
| GNU Radio `tx_bladerf.py` GMSK bursts @ 2.45 GHz → HackRF tap | **+37.7 dBFS at 2450.000 ±2 kHz** |
| Offline `gmsk_demod→correlate→repack` chain on the RF capture (Rx gain 0) | 0 frames |

So: RFIC generates RF, the TX switch engages, and RF **is** emitted at the
configured frequency through the SMA. The remaining failure is the **RX side /
link level**: the direct-cable capture is **hard-saturated** (+37.7 dBFS at TX
gain 2 *and* gain 40 — the RX level is pinned, i.e. front-end in compression,
since a −38 dB TX swing changed nothing), and the saturated capture does not
decode offline. Likely fix: physical attenuation or antennas/distance so the
HackRF front-end is inside its linear range; the DSP chain itself is proven
(`radio/loopback_dsp.py`, access-code correlation 1.00).

The firmware/FPGA upgrade commands below are kept for reference only.

---

> Original status (superseded): **NOT EXECUTED** (awaiting user approval). The
> board is functional at FW v2.4.0 / FPGA v0.15.3 (loaded from SPI flash); only a
> plan and its evidence are recorded here.

## TL;DR

Phase 1 (1 byte, blade→HackRF) fails: TX sends 400/400 PDUs, RX receives 0 frames.
The DSP chain, the HackRF RX path and the bladeRF TX *sample* pipeline are all
healthy. The bladeRF's RFIC generates the carrier internally, but the external
RF switch connecting the TX port to the SMA is left in **SHUTDOWN** state, so the
RF never leaves the board. Evidence: `bladerf_get_rf_switch_config` returns
all-zero port/SPDT values after tuning, and the HackRF hears nothing anywhere in
0.07–6 GHz through a direct cable. Probable cause: **FW v2.4.0 + FPGA v0.15.3
(2021-era) lack the RFFE-control register implementation that host libbladeRF
2.6.1 (2025.10) programs to engage the TX switch.** Fix planned: flash official
FW v2.6.0 + FPGA v0.16.0 (images already downloaded, SHA-256 verified).

## 1. Symptom

- `send_only_4_bytes/run_phase1.sh` / `tx_byte.py -i 0.05` → blade TX emits
  400/400; HackRF RX `rx_byte.py` decodes 0/400.
- Nothing decodable on air **or through a direct SMA cable** (no attenuator; TX
  power deliberately low, gain 0–20 dB).

## 2. What works (VERIFIED)

| Claim | Evidence |
|-------|----------|
| Receive chain (HackRF) | Wide scans show strong ambient WiFi (peaks −16…−8 dBFS at 2.39–2.49 GHz); taps capture real I/Q. |
| DSP chain | `radio/loopback_dsp.py` build passes 39/40 tests; `gmsk_mod→gmsk_demod` in software gives access-code correlation 1.00. Pix `dsp_check.py`. |
| TX sample pipeline | `bladeRF.sink` logs clean init: `Buffers: 512, samples per buffer: 4096, active transfers: 32`; no underrun floods; start/stop clean. |
| RFIC generates RF | RSSI on RX RF-port `TX_MON1`: −70 dB (TX off) → **−42 dB (TX on)** via `get_rfic_rssi`. |

## 3. What fails (VERIFIED)

`bladerf_get_rf_switch_config` (read via `libbladeRF.so.2` binding, installed
lib 2.6.1) returns **all zeros**, even right after:

```
set_frequency(RX/TX, 2.45 GHz); select_band(TX, 2.45e9); select_band(RX, 2.45e9)
```

Expected at 2.45 GHz (per `fpga_common/include/bladerf2_common.h`
`bladerf2_tx_band_port_map` / `bladerf2_rx_band_port_map`, BAND_LOW ≤ 3 GHz):

| Field | Expected | Read |
|-------|----------|------|
| TX1 rfic_port | `AD936X_TXB` (lowband TXB) | 0 |
| TX1 spdt_port | `RFFE_CONTROL_SPDT_LOWBAND` = 2 (RF1↔RF3) | 0 (SHUTDOWN) |
| RX1 rfic_port | `AD936X_B_BALANCED` | 0 |
| RX1 spdt_port | `RFFE_CONTROL_SPDT_LOWBAND` = 2 | 0 (SHUTDOWN) |

Consequence: the transmit path never connects to the SMA; the carrier measured at
`TX_MON1` (−42 dB) stays inside the board. Consistent with the HackRF hearing
nothing anywhere: wide sweeps (0.07–6 GHz, 20 MHz step, TX on/off) and ON/OFF
difference spectra at 2.41/2.43/2.45 GHz show no signal that follows the blade's
configured frequency (all apparent “lines” were ambient WiFi/BT).

Notes on red herrings ruled out (VERIFIED):

- **Access code not decodable** anywhere (best AC correlation 0.56–0.66 at
  candidate frequencies = noise level, against 1.00 required).
- **`pdu_to_tagged_stream` “no handler”** discards only appear under artificial
  flooding (`-i 0.0001`), never in the real 20 Hz runs.
- **`pll_lock_state=False`** reads the ADF4002 reference-clock PLL
  (`RFFE_CONTROL_ADF_MUXOUT`), not the RFIC carrier PLL → not conclusive.
- **Wrong SMA port**: no — the 2.0 micro has a single shared SMA; the RF switch
  is the only TX→SMA path and it is the thing left unconfigured.
- **Frequency offset** (a ~38.5 MHz “peak” seen in early sweeps): reproduced with
  TX **off** at 2416.5 MHz → ambient, not the blade.

## 4. Root cause (INFERRED)

The RFFE-control register (`RFFE_CONTROL_TX_SPDT_1` bit 11, SPDT mask 0x3) and the
band→port→switch maps are an **fpga_common feature added in newer firmware/FPGA
generations**. The installed board is FW **v2.4.0** / FPGA **v0.15.3** (2021–2022
era; the CLI even prints the “legacy message size” warning suggesting FW ≥ 2.5.0 /
FPGA ≥ 0.16.0). The host lib (2.6.1) programs these registers, but the on-board
NIOS/firmware+FPGA combination does not implement/maintain them, so every
`set_frequency`/`select_band` leaves the TX switch at `SHUTDOWN`. This matches the
known Nuand incompatibility class “old hosted firmware + new host library”.

## 5. Fix plan (PLAN_ONLY — awaiting approval)

### Assets (already downloaded, verified)

| Role | Source | SHA-256 (verified) |
|------|--------|--------------------|
| FX3 firmware | `https://www.nuand.com/fx3/bladeRF_fw_v2.6.0.img` | `a5f65bffd51107c09e36b45eda77593d900d975388bcfd83a9b6c3c45240b54a` |
| FPGA (hosted, xA4) | `https://www.nuand.com/fpga/hostedxA4-latest.rbf` (= `v0.16.0/hostedxA4.rbf`) | `c0d1ed6a38900629ec7983ddd27b2d438ca7a7d2b897d37364ff0c2511210ace` |

Filenames locally: `/tmp/opencode/blade/bladeRF_fw_v2.6.0.img`,
`/tmp/opencode/blade/hostedxA4-latest.rbf`.

> Size caveat: the served v0.16.0 RBF is 2 632 660 B, while libbladeRF 2.6.1
> expects 12 858 972 B for the xA4, so the load must use
> `BLADERF_SKIP_FPGA_SIZE_CHECK=1` (lib supports this override explicitly).

### Commands (order matters: FW first, then FPGA)

```bash
# 1. Flash FX3 firmware to SPI flash (takes ~30–60 s)
bladeRF-cli -f /tmp/opencode/blade/bladeRF_fw_v2.6.0.img

# optional non-destructive FPGA test (RAM only, lost at power-off)
BLADERF_SKIP_FPGA_SIZE_CHECK=1 bladeRF-cli -e "open *:instance=0; load fpga /tmp/opencode/blade/hostedxA4-latest.rbf"

# 2. Flash FPGA for autoload (write to SPI)
BLADERF_SKIP_FPGA_SIZE_CHECK=1 bladeRF-cli -L /tmp/opencode/blade/hostedxA4-latest.rbf

# 3. Verify
bladeRF-cli -e "open *:instance=0; version"
```

> Note: the newer bladeRF-cli (≥1.10 / 2025.10) uses `load`/`-f`/`-L`; the old
> `fpga <file> --flash` spelling does not exist here.

## 6. Post-flash verification checklist

1. `version` → FW 2.6.0, FPGA ≥ 0.16.0.
2. `bladerf_get_rf_switch_config` at 2.45 GHz → TX1 rfic_port=TXB,
   TX1/RX1 spdt=2 (LOWBAND); no more `0 = SHUTDOWN`.
3. Cable: carrier TX (gain ≥ 15) → HackRF tap at requested 2.45 GHz → strong
   narrow line; ON/OFF difference spectrum shows the line.
4. Phase 1: `run_phase1.sh` with both radios at 2.45 GHz → frames decode
   (AC correlation ≈ 1.0).
5. Then: characterization S1..S5 (60 s, 20 Hz), `metrics.json`, threshold, commit
   (rate changes + 248 tests are still uncommitted from 2026-10-05/06).

## 7. Rollback / recovery

- The FX3 has a **ROM bootloader**; even a corrupted main firmware can be
  re-flashed from bootloader mode: `bladeRF-cli -e "open; jump_to_boot"` (or
  button press) then `bladeRF-cli -e "recover"` / `load fx3 <old.img>`.
- The OLD v2.4.0 image (`bladeRF_fw_v2.4.0.img`) and v0.15.3 FPGA are listed at
  the same Nuand pages (not downloaded yet) if a full revert is ever wanted.
- The volatile `load fpga` path is inherently non-destructive.

## 8. Reproducible evidence recipes

```bash
# Wide TX-on/off sweeps (0.07–6 GHz, 20 MHz step)
timeout 240 $PY radio/diagnose.py sweep --radio hackrf --start 0.07e9 --stop 6e9 --step 20e6 --interval 0.03 > wide_on.txt
# (repeat with TX off → wide_off.txt; compare rms/pico per frequency)

# ON/OFF difference spectrum at a candidate frequency
# carrier: /tmp/opencode/carrier_tx.py --freq 2.45e9 --gain 20
# tap on:  diagnose.py tap --radio hackrf --freq 2.43e9 --out on.bin --seconds 1.2
# tap off: same without TX → difference of averaged Welch PSDs (max ~1.9 dB = noise)

# RFFE/switch state (binding installed lib, v2.6.1):
# bladerf.BladeRF().select_band(...) then read RFConfig via
# libbladeRF.bladerf_get_rf_switch_config → all zero
```