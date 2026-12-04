#!/usr/bin/env python3
"""L1: genera una forma de onda GMSK continua y decodifica capturas I/Q fuera de línea.

Sirve para separar "la RF no llega" de "el demodulador actual no aguanta el canal":
el TX manda tramas del propio framing del repo, el HackRF las captura con
``hackrf_transfer`` y aquí se prueban distintas cadenas de RX sobre la MISMA captura.

    # 1) forma de onda para el bladeRF (sc16q11, bucle continuo)
    python3 radio/l1_offline.py gen --out wave.bin --frames 256

    # 2) tras transmitirla y capturar con hackrf_transfer -r cap.bin
    python3 radio/l1_offline.py decode cap.bin --variant baseline
    python3 radio/l1_offline.py decode cap.bin --variant robust

Variantes de RX:
    baseline  igual que rx_hackrf: gmsk_demod directo y correlador con umbral 0
    robust    quita DC, filtra el canal (~1,5 MHz) y admite umbral 4 en el correlador
"""

import argparse
import sys
from pathlib import Path

import numpy as np

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from radio.framing import build_frame

SPS = 8
IDLE_BYTE = 0xAA            # 1010... : entrena la recuperación de reloj entre tramas
IDLE_BYTES = 16


def frame_stream(count):
    """Bytes de `count` tramas de 1 byte (secuencia 0..255 cíclica) con relleno entre ellas."""
    out = bytearray()
    for index in range(count):
        out += bytes([IDLE_BYTE]) * IDLE_BYTES
        out += build_frame(bytes([index % 256]), tail_pad=0, preamble=0, crc=False)
    out += bytes([IDLE_BYTE]) * IDLE_BYTES
    return bytes(out)


def modulate(data):
    from gnuradio import blocks, digital, gr

    source = blocks.vector_source_b(list(data), False)
    modulator = digital.gmsk_mod(samples_per_symbol=SPS, bt=0.3, verbose=False,
                                 log=False, do_unpack=True)
    sink = blocks.vector_sink_c()
    top = gr.top_block("l1_gen")
    top.connect(source, modulator, sink)
    top.run()
    return np.array(sink.data(), dtype=np.complex64)


FRAME_SAMPLES = 13 * 8 * SPS                              # 13 B de trama = 832 muestras
PERIOD_SAMPLES = {"idle": (IDLE_BYTES + 13) * 8 * SPS,    # relleno 0xAA + trama
                  "contiguous": FRAME_SAMPLES,            # tramas pegadas, sin relleno
                  "bursty": 8000}                         # una trama por ms, ceros entre ellas


def bursty_samples(count, period, pad=0):
    """Como la producción: un único modulador continuo (su cola de filtro sale con la trama
    siguiente), sin preámbulo, y el sumidero solo recibe 832 muestras por trama; entre ráfagas
    no hay señal."""
    # `pad` bytes 0xAA tras cada trama: dejan salir la cola del pulso gaussiano de los últimos bits.
    frames = [build_frame(bytes([i % 256]), tail_pad=0, preamble=0, crc=False) + bytes([IDLE_BYTE]) * pad for i in range(count)]
    stream = modulate(b"".join(frames))
    burst_samples = (13 + pad) * 8 * SPS
    pieces = []
    for index in range(count):
        burst = stream[index * burst_samples:(index + 1) * burst_samples]
        pieces.append(np.concatenate([burst, np.zeros(period - len(burst), dtype=np.complex64)]))
    return np.concatenate(pieces)


def cmd_gen(args):
    if args.mode == "idle":
        samples = modulate(frame_stream(args.frames))
    elif args.mode == "contiguous":
        samples = modulate(b"".join(build_frame(bytes([i % 256]), tail_pad=0, preamble=0, crc=False) for i in range(args.frames)))
    else:
        samples = bursty_samples(args.frames, PERIOD_SAMPLES["bursty"], args.pad)
    # Se recorta a un múltiplo de 8 muestras para que el bucle del bladeRF no meta saltos de fase.
    samples = samples[: len(samples) // SPS * SPS]
    scale = 2047 * args.amplitude
    raw = np.empty(2 * len(samples), dtype=np.int16)
    raw[0::2] = np.round(samples.real * scale)
    raw[1::2] = np.round(samples.imag * scale)
    raw.tofile(args.out)
    print(f"{args.out}: {len(samples)} muestras ({len(samples) / 8e6 * 1e3:.1f} ms), "
          f"{args.frames} tramas, amplitud {args.amplitude}")
    return 0


def simulate_channel(wave, rate=8e6, snr_db=20.0, cfo_hz=3e3, dc_over_noise_db=18.0,
                     repeats=6, rms_dbfs=-28.0, seed=1):
    """Pasa una forma de onda por un canal tipo HackRF y devuelve I/Q como lo entrega el ADC.

    Incluye lo que el loopback sin canal nunca tuvo: desvío de frecuencia, ruido blanco con
    el SNR medido en 1,5 MHz, el DC interno (≈18 dB sobre el ruido por 500 kHz en las
    capturas reales), AGC a `rms_dbfs` y cuantización a int8 con saturación.
    """
    rng = np.random.default_rng(seed)
    x = np.tile(np.asarray(wave, dtype=np.complex64), repeats)
    n = len(x)
    signal_power = float(np.mean(np.abs(wave[np.abs(wave) > 0]) ** 2)) or 1.0
    noise_total = signal_power / 10 ** (snr_db / 10) * (rate / 1.5e6)
    noise = np.sqrt(noise_total / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x = x * np.exp(2j * np.pi * cfo_hz * np.arange(n) / rate)
    dc_power = noise_total * (0.5e6 / rate) * 10 ** (dc_over_noise_db / 10)
    y = x + noise + np.sqrt(dc_power / 2) * (1 + 1j)
    y = y / np.sqrt(np.mean(np.abs(y) ** 2)) * 10 ** (rms_dbfs / 20)
    quantized = np.clip(np.round(y * 128), -128, 127)
    return (quantized.real + 1j * quantized.imag).astype(np.complex64) / 128.0


def load_capture(path, fmt, skip=100_000):
    dtype, scale = (np.int8, 128.0) if fmt == "int8" else (np.int16, 32768.0)
    raw = np.fromfile(path, dtype=dtype).astype(np.float32) / scale
    n = len(raw) // 2
    return (raw[0:2 * n:2] + 1j * raw[1:2 * n:2])[skip:].astype(np.complex64)


def grc_chain(iq, rate, dc_alpha=1.0 / 16384, cutoff=750e3, transition=500e3):
    """Los mismos bloques que lleva rx_*.grc antes de gmsk_demod: x - IIR(x) (quita el DC) + LPF de canal."""
    from gnuradio import blocks, filter as gr_filter, gr
    from gnuradio.filter import firdes

    source = blocks.vector_source_c(iq.tolist(), False)
    estimate = gr_filter.single_pole_iir_filter_cc(dc_alpha)
    remove = blocks.sub_cc()
    lpf = gr_filter.fir_filter_ccf(1, firdes.low_pass(1.0, rate, cutoff, transition))
    sink = blocks.vector_sink_c()
    top = gr.top_block("l1_grc_chain")
    top.connect(source, (remove, 0))
    top.connect(source, estimate, (remove, 1))
    top.connect(remove, lpf, sink)
    top.run()
    return np.array(sink.data(), dtype=np.complex64)


def preprocess(iq, rate, variant, offset_hz=0.0):
    """baseline: nada. dc: solo quita DC. lpf: solo filtra el canal. robust: ambos."""
    if variant == "baseline":
        return iq
    if variant == "grc":
        return grc_chain(iq, rate)
    from scipy import signal

    if variant in ("dc", "robust"):
        iq = iq - iq.mean()
    if offset_hz:
        iq = iq * np.exp(-2j * np.pi * offset_hz * np.arange(len(iq)) / rate).astype(np.complex64)
    if variant in ("lpf", "robust"):
        taps = signal.firwin(129, 0.75e6, fs=rate)         # canal ~1,5 MHz
        iq = signal.lfilter(taps, 1.0, iq)
    return iq.astype(np.complex64)


def demod_bytes(iq, threshold):
    from gnuradio import blocks, digital, gr

    source = blocks.vector_source_c(iq.tolist(), False)
    demod = digital.gmsk_demod(samples_per_symbol=SPS, gain_mu=0.175, mu=0.5,
                               omega_relative_limit=0.005, freq_error=0.0,
                               verbose=False, log=False)
    correlator = digital.correlate_access_code_bb_ts(
        digital.packet_utils.default_access_code, threshold, "packet_len")
    repack = blocks.repack_bits_bb(1, 8, "packet_len", False, gr.GR_MSB_FIRST)
    sink = blocks.vector_sink_b(1)
    top = gr.top_block("l1_dec")
    top.connect(source, demod, correlator, repack, sink)
    top.run()
    return bytes(sink.data())


def score(decoded, frames_per_loop):
    """Cuenta bytes consecutivos válidos (seq, seq+1 mod 256) y estima la pérdida."""
    good = sum(1 for a, b in zip(decoded, decoded[1:]) if (a + 1) % 256 == b)
    return {"bytes_decoded": len(decoded), "consecutive_ok": good,
            "frames_per_loop": frames_per_loop}


def cmd_decode(args):
    iq = load_capture(args.capture, args.format)
    if args.seconds:
        iq = iq[: int(args.seconds * args.rate)]
    threshold = args.threshold if args.threshold is not None else (0 if args.variant == "baseline" else 4)
    prepared = preprocess(iq, args.rate, args.variant, args.offset)
    decoded = demod_bytes(prepared, threshold)
    report = score(decoded, args.frames)
    loops = len(iq) / (args.frames * PERIOD_SAMPLES[args.mode])
    report.update(variant=args.variant, threshold=threshold, loops_in_capture=round(loops, 2),
                  expected_frames=int(loops * args.frames),
                  decode_ratio=round(report["bytes_decoded"] / max(loops * args.frames, 1), 3))
    for key, value in report.items():
        print(f"{key:18s} {value}")
    return 0


def cmd_sim(args):
    """Ráfagas tipo producción por el canal simulado; imprime la fracción de bytes correctos."""
    wave = bursty_samples(args.frames, PERIOD_SAMPLES["bursty"], args.pad)
    iq = simulate_channel(wave, snr_db=args.snr, cfo_hz=args.cfo, repeats=args.repeats)
    if args.chain == "grc":
        iq = preprocess(iq, 8e6, "grc")
    decoded = demod_bytes(iq, args.threshold)
    ok = score(decoded, args.frames)["consecutive_ok"]
    print(f"{ok / (args.frames * args.repeats):.4f}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("gen")
    gen.add_argument("--out", required=True)
    gen.add_argument("--frames", type=int, default=256)
    gen.add_argument("--mode", choices=("idle", "contiguous", "bursty"), default="idle",
                     help="idle: relleno 0xAA entre tramas; contiguous: tramas pegadas sin relleno; "
                          "bursty: tramas sueltas sin preámbulo y ceros entre ellas (como producción)")
    gen.add_argument("--pad", type=int, default=0, help="bytes de relleno tras cada trama (solo bursty)")
    gen.add_argument("--amplitude", type=float, default=0.5, help="fracción del fondo de escala del DAC")
    gen.set_defaults(func=cmd_gen)
    dec = sub.add_parser("decode")
    dec.add_argument("capture")
    dec.add_argument("--rate", type=float, default=8e6)
    dec.add_argument("--format", choices=("int8", "int16"), default="int8")
    dec.add_argument("--variant", choices=("baseline", "dc", "lpf", "robust", "grc"), default="baseline")
    dec.add_argument("--threshold", type=int, help="umbral del correlador (def.: 0 baseline, 4 robust)")
    dec.add_argument("--frames", type=int, default=256, help="tramas por bucle de la forma de onda")
    dec.add_argument("--offset", type=float, default=0.0, help="Hz a quitar si el TX se desplazó")
    dec.add_argument("--mode", choices=("idle", "contiguous", "bursty"), default="idle",
                     help="modo con el que se generó la forma de onda (para contar las tramas esperadas)")
    dec.add_argument("--seconds", type=float, help="usar solo los primeros N segundos")
    dec.set_defaults(func=cmd_decode)
    sim = sub.add_parser("sim", help="canal simulado: imprime la fracción de bytes correctos")
    sim.add_argument("--chain", choices=("raw", "grc"), default="grc",
                     help="raw: gmsk_demod directo; grc: DC blocker + LPF como rx_*.grc")
    sim.add_argument("--threshold", type=int, default=4)
    sim.add_argument("--snr", type=float, default=20.0, help="SNR en 1,5 MHz (dB)")
    sim.add_argument("--cfo", type=float, default=3e3, help="desvío de frecuencia (Hz)")
    sim.add_argument("--pad", type=int, default=1, help="bytes de relleno de cola por trama")
    sim.add_argument("--frames", type=int, default=64)
    sim.add_argument("--repeats", type=int, default=6)
    sim.set_defaults(func=cmd_sim)
    return parser


if __name__ == "__main__":
    arguments = build_parser().parse_args()
    sys.exit(arguments.func(arguments))
