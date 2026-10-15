# AGENTS.md

Repository guide for AI agents. Precise and actionable: read this before touching
code, hardware, or documentation.

## Project objective

Real-time **H.264 video transmission between two computers over RF** using SDR
(GNU Radio) with a UDP-like transport (SimpleRTP) over **local ZMQ PDU**, or over
plain UDP as a baseline. Each end: a GNU Radio flowgraph that talks to the app on
`127.0.0.1` (ZMQ); **the only inter-machine connection is RF**.

Current work: **Phase 1** = close the single-channel `bladeRF TX → HackRF RX` link
carrying **1 byte** (no video) to measure loss and set a threshold. Status: **NOT
closed over the air** (see "Current status"). Only after Phase 1 closes do we move
to Phase 2 (4 bytes, 32-bit counter) and then to video.

## Current status (critical for resuming)

- **H.264 video works over the air** (2026-10-14, blade TX1 → HackRF, 1.2 m, 2.465 GHz):
  320x240@15, ~265 kbps, latency p50 ~100 ms, all frames decode. Details, measurements and
  the optimal config: `docs/understanding/14_VIDEO_RF.md`.
- **Open blocker:** after **~33.5 s of continuous TX** (= 2^28 samples at 8 Msps) the bladeRF
  emits a corrupted waveform (phase jumps, BER ~7 % at 30 dB SNR); restarting the TX flowgraph
  fixes it. Keep demos ≤ 25 s per TX start until resolved (doc 14 §5 lists the next tests).
- Also open: a ~0.5 s outage 4–5 s after the sender starts (doc 14 §4); reverse-direction A/B
  inconclusive (HackRF TX VGA not synced; needs per-role gains).
- Machine prerequisites: RPM Fusion ffmpeg (libx264), `python3-reedsolo`, tuned profile
  `throughput-performance` + turbo (with `powersave` the HackRF overflows).
- Branch `blade_protocol_adaptation`, all work committed (not pushed).

## Repository structure

```
config.py                  Single configuration (modes, RF, transport, priorities).
capture.py                 Real video sender (ffmpeg/v4l2 → library).
ffmpeg_video_source.py     ffmpeg video source (camera).
synthetic_video_source.py  Deterministic synthetic source (no webcam).
reciever_nalu.py           UDP video receiver (baseline).
transport/                 Transport abstraction: factory (udp|radio), datagram,
                           video_header, sender_nalu, udp_transport.
packets/                   PriorityClassifier, Packetizer, NaluParser, PacketScheduler,
                           Reassembler.
metrics/                   sender_metrics.py, reciever_metrics.py.
radio/                     The RF layer (see "radio/ module map").
radio/flowgraphs/          4 pairs .grc (XML) + generated .py (see "Flowgraphs").
send_only_4_bytes/         Phase-1 app: tx_byte, rx_byte, run_phase1.sh, dsp_check.py.
video_rx.sh / video_tx.sh  Station scripts (RX = B, TX = A); video_link.sh runs both on one machine.
video_sender.py / video_receiver.py  Video TX pipeline (pacer, packet FEC) / listen-first RX.
test/                      unittest suite (261 tests, no hardware).
docs/understanding/        Numbered docs 01–12 + index README + diagrams/.
README.md / README_RADIO.md  Overview and install/run runbook.
```

## Flowgraphs (radio/flowgraphs/)

- `tx_bladerf.grc|.py`, `rx_bladerf.grc|.py`, `tx_hackrf.grc|.py`, `rx_hackrf.grc|.py`.
- The `.grc` is the source; the `.py` is committed so it can run without `grcc`,
  but `run_radio.py` **recompiles when the `.grc` is newer**.
- **Rule**: do not hand-edit a `.grc` unless a structural change requires it. RF
  parameters are synced from `config.py` by `radio/grc_sync.py`.
- TX: `digital_gmsk_mod` (+ header formatter with 64-bit access code and 16-bit
  length). RX: `osmosdr/bladeRF source → digital_gmsk_demod →
  correlate_access_code_bb_ts (threshold 0) → repack → pdu → ZMQ push 5556`.

## radio/ module map

| Module | Responsibility |
|--------|-----------------|
| `radio_modes.py` | **Source of truth** for modes/parameters: block mapping, `.grc` names, key maps, env overrides, `SUPPORTED_LINKS`, `sps`. Pure Python (no gnuradio). |
| `run_radio.py` | Single entry point: validate → align `.grc` with `RADIO_PARAMS` → compile → run. Actions `--check --tx --rx`, `--debug`. |
| `grc_sync.py` | Detects/regenerates the `.grc` from `config.RADIO_PARAMS` (modes, sps). |
| `bench_gains.py` | Gain benchmark: `pass_a` (TX sweep), `pass_b` (RX sweep), `restore` (returns flowgraphs to config). |
| `diagnose.py` | Live measurement without touching flowgraphs: `power` (rms/peak dBFS, verdict), `sweep` (spectrum), `tap`. |
| `framing.py` | Access code + length (12 B header) that triggers the RX correlator. |
| `pmt_codec.py` | PMT PDU ↔ bytes. |
| `zmq_pdu_transport.py` / `zmq_pdu_receiver.py` | PUSH/PULL of PDUs (5555/5556). |
| `reciever_radio.py` | Radio video receiver (plays via ffplay). |
| `loopback_dsp.py` | In-software DSP chain (no hardware). |
| `config_radio.py` / `debug_log.py` | `RADIO_DEBUG` flag and frame logging. |

## Quick reference

### Key commands (`PY=python3`: system GNU Radio 3.10 + gr-bladeRF; the miniconda env does not exist here)

| Command | Purpose |
|---------|---------|
| `$PY radio/run_radio.py --check` | Hardware-free diagnostic: modes, sps, flowgraph sync. rc 0/1/2. |
| `$PY radio/run_radio.py --tx` / `--rx` | Bring up TX or RX (sync+compile+run). |
| `./send_only_4_bytes/run_phase1.sh [sec] [interval]` | Full Phase-1 run (measures loss). |
| `$PY radio/bench_gains.py pass_a --tx-gains … --rx-gain … [--tx-if/--rx-if/--rx-bb]` | TX sweep. |
| `$PY radio/bench_gains.py pass_b --best-tx … --rx-gains …` | RX sweep. |
| `$PY radio/bench_gains.py restore` | **Returns flowgraphs to config** (mandatory after any sweep). |
| `$PY radio/diagnose.py power --radio hackrf [--gain]` | Live level; verdicts `SATURADO/en rango/casi vacío`. |
| `$PY radio/diagnose.py sweep --radio … --start --stop --step` | Spectrum (find a clean band). |
| `$PY -m unittest discover -s test -t .` | Full suite: **358 tests → green**. |
| `./video_link.sh --source lavfi\|camera --seconds 25` | Video over the air on one machine (report at the end). |

### Environment variables

| Variable | Effect |
|----------|--------|
| `RADIO_TX_MODE` / `RADIO_RX_MODE` | `blade` or `hackrf` (overrides `config.TX_MODE/RX_MODE`). |
| `RADIO_<MODE>_<KEY>` | Override of any `RADIO_PARAMS` key without touching config (e.g. `RADIO_BLADE_GAIN`, `RADIO_HACKRF_IF_GAIN`, `RADIO_BLADE_FREQ`). Accepts scientific notation (`…FREQ=2325e6`). |
| `RADIO_DEBUG=1` | Frame counters and hex dumps on TX/RX. |
| `VIDEO_SOURCE=test\|camera` | Video source. |
| `GRCC` | Location of `grcc`. `PYTHON` in `run_phase1.sh`. |

### Reference data (verified in situ)

- Supported links: `blade→blade`, `blade→hackrf`, `hackrf→blade`. **`hackrf→hackrf` NOT** (no PPM/FLL).
- `sps = sample_rate / SYMBOL_RATE` (config: 8e6/1e6 = 8). TX and RX must match on sps and frequency.
- Real HackRF gain (osmosdr): RF **only 0|14** (amp); IF (LNA) **0–40 step 8**, BB (VGA) 0–62 step 2. Blade: TX −23.75…+66 (step 0.25), RX −15…+60.
- ZMQ ports: TX binds **5555**, RX binds **5556** (local PUSH/PULL).
- Logs: `send_only_4_bytes/logs/{phase1_,bench_}<timestamp>/` (git-ignored).

## Operating rules for agents

1. **Do not modify `config.py` or `.grc` RF parameters for tuning without proposing
   the change first** (user rule). Prefer the env overrides.
2. **The suite must stay green** after any change: `python -m unittest discover -s
   test -t .` (261). `test_flowgraph_sync.py` checks that `.grc` files are in sync
   with `config.py`; if a sweep left flowgraphs "swept", run `bench_gains.py restore`.
3. **Document with evidence**: claims as VERIFIED (code/test) vs INFERRED (see
   `docs/understanding/README.md`). Structural changes get the next numbered doc
   (13…). Use the architecture skill for docs.
4. **Link startup order** (the orchestrator does it for you): RX flowgraph →
   rx_byte → TX flowgraph → tx_byte (TX waits 5 s for the PULL). Respect the
   `trap`/teardown so no orphan flowgraph keeps holding the SDR.
5. **Always run from the repo root** (`python radio/reciever_radio.py`, not
   `./reciever_radio.py`), or `import config` fails.
6. **RF discipline**: the RX needs gain in the linear window (~−25…−10 dBFS),
   without clipping the ADC (`SATURADO` verdict in `diagnose.py power`). The HackRF
   internal DC (~−33 dBFS on a clean band) can kill the demod; off-cable, first
   verify the TX is actually visible over the air.
7. Short descriptive Spanish commit messages; see `git log --oneline` for style.
   Do not commit anything without the user asking.