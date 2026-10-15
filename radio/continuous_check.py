"""TX continuo (idle fill) en software: modula, pasa por un canal y decodifica.

Usa el bloque de ``radio/gr_blocks/idle_fill.py`` (el mismo que va en los .grc de TX),
``gmsk_mod`` con ``do_unpack=False``, el canal tipo HackRF de ``l1_offline.py`` y la
cadena de ``rx_*.grc`` (DC blocker + LPF + gmsk_demod + correlator umbral 4). Imprime
un JSON, así las pruebas lo pueden lanzar en un subproceso (la suite no importa gnuradio).

Uso:
    python -m radio.continuous_check link --frames 40 --size 500 --channel hackrf --snr 20
    python -m radio.continuous_check selftest
    python -m radio.continuous_check decode cap.bin      # captura de hackrf_transfer (int8)
    python -m radio.continuous_check video in.h264 out.h264 --channel hackrf --snr 25
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from radio.framing import FramingError, build_frame, decode_body

SPS = 8
THRESHOLD = 4


def pdu_msg(data):
    import pmt
    return pmt.cons(pmt.make_dict(), pmt.init_u8vector(len(data), list(data)))


def payloads(count, size, seed=7):
    """Payloads pseudoaleatorios: sin rachas largas de bits iguales (ver docs 14)."""
    rng = np.random.default_rng(seed)
    return [bytes(rng.integers(0, 256, size, dtype=np.uint8)) for _ in range(count)]


def transmit(frames, idle_before=2000, idle_after=4000, max_queue=1024, gap_bits=0):
    """Bits del idle fill con `frames` en cola -> muestras GMSK (como las ve el sumidero).

    gap_bits > 0: `gap_bits` de relleno antes de cada trama, como el vídeo real, que solo
    ocupa una parte del aire (el resto lo pone el idle fill).
    """
    from gnuradio import blocks, digital, gr
    from radio.gr_blocks.idle_fill import IdleFill

    if gap_bits:
        return _transmit_gaps(frames, gap_bits, idle_after)
    fill = IdleFill(max_queue)
    for frame in frames:
        fill.handle_pdu(pdu_msg(frame))
    total_bits = idle_before + sum(8 * len(f) for f in frames) + idle_after
    # El relleno inicial se emula sacando la cola tras `idle_before` bits.
    queued = list(fill._queue)
    fill._queue.clear()
    bits = np.empty(total_bits, dtype=np.uint8)
    head = np.zeros(idle_before, dtype=np.uint8)
    fill.work([], [head])
    bits[:idle_before] = head
    fill._queue.extend(queued)
    fill_out = np.zeros(total_bits - idle_before, dtype=np.uint8)
    produced = fill.work([], [fill_out])
    bits[idle_before:] = fill_out[:produced]

    source = blocks.vector_source_b(bits.tolist(), False)
    mod = digital.gmsk_mod(samples_per_symbol=SPS, bt=0.3, verbose=False, log=False,
                           do_unpack=False)
    sink = blocks.vector_sink_c()
    top = gr.top_block("continuous_tx")
    top.connect(source, mod, sink)
    top.run()
    return np.array(sink.data(), dtype=np.complex64), fill


def _transmit_gaps(frames, gap_bits, idle_after):
    from gnuradio import blocks, digital, gr
    from radio.gr_blocks.idle_fill import IdleFill

    fill = IdleFill(len(frames) + 1)
    parts = []
    for frame in list(frames) + [None]:
        idle = np.zeros(gap_bits if frame is not None else idle_after, dtype=np.uint8)
        fill.work([], [idle])
        parts.append(idle)
        if frame is not None:
            fill.handle_pdu(pdu_msg(frame))
            bits = np.zeros(8 * len(frame), dtype=np.uint8)
            fill.work([], [bits])
            parts.append(bits)
    source = blocks.vector_source_b(np.concatenate(parts).tolist(), False)
    mod = digital.gmsk_mod(samples_per_symbol=SPS, bt=0.3, verbose=False, log=False,
                           do_unpack=False)
    sink = blocks.vector_sink_c()
    top = gr.top_block("continuous_tx_gaps")
    top.connect(source, mod, sink)
    top.run()
    return np.array(sink.data(), dtype=np.complex64), fill


def receive(iq, rate=8e6):
    """La cadena de rx_*.grc hasta el PDU; devuelve la lista de PDUs (payload + CRC)."""
    import pmt
    from gnuradio import blocks, digital, gr, pdu
    from radio.l1_offline import grc_chain

    iq = grc_chain(iq, rate)
    source = blocks.vector_source_c(iq.tolist(), False)
    demod = digital.gmsk_demod(samples_per_symbol=SPS, gain_mu=0.175, mu=0.5,
                               omega_relative_limit=0.005, freq_error=0.0,
                               verbose=False, log=False)
    correlator = digital.correlate_access_code_bb_ts(
        digital.packet_utils.default_access_code, THRESHOLD, "packet_len")
    repack = blocks.repack_bits_bb(1, 8, "packet_len", False, gr.GR_MSB_FIRST)
    to_pdu = pdu.tagged_stream_to_pdu(gr.types.byte_t, "packet_len")
    debug = blocks.message_debug()
    top = gr.top_block("continuous_rx")
    top.connect(source, demod, correlator, repack, to_pdu)
    top.msg_connect(to_pdu, "pdus", debug, "store")
    top.run()
    return [bytes(pmt.u8vector_elements(pmt.cdr(debug.get_message(i))))
            for i in range(debug.num_messages())]


def cmd_link(args):
    from radio.l1_offline import simulate_channel

    sent = payloads(args.frames, args.size)
    wave, fill = transmit([build_frame(p, fec_nsym=args.fec) for p in sent], gap_bits=args.gap_bits)
    if args.channel == "hackrf":
        iq = simulate_channel(wave, snr_db=args.snr, cfo_hz=args.cfo, repeats=1)
    else:
        iq = wave
    received = receive(iq)
    ok = crc_fail = 0
    good = []
    for pdu in received:
        try:
            good.append(decode_body(pdu, args.fec))
        except FramingError:
            crc_fail += 1
    wanted = set(sent)
    ok = sum(1 for p in good if p in wanted)
    report = {"sent": len(sent), "received": len(received), "ok": ok,
              "crc_fail": crc_fail, "in_order": good == sent[:len(good)],
              "frames_out": fill.frames_out}
    print(json.dumps(report))
    return 0


def cmd_decode(args):
    """Decodifica una captura real con la cadena de rx_*.grc y resume las tramas.

    Para separar "el aire/TX pierde tramas" de "el RX en vivo pierde tramas": la misma
    señal, sin el flowgraph de RX ni ZMQ de por medio.
    """
    from radio.l1_offline import load_capture

    iq = load_capture(args.capture, args.format, skip=args.skip)
    if args.seconds:
        iq = iq[: int(args.seconds * args.rate)]
    pdus = receive(iq, args.rate)
    good, crc_fail = [], 0
    for pdu in pdus:
        try:
            good.append(decode_body(pdu, args.fec))
        except FramingError:
            crc_fail += 1
    sizes = sorted({len(p) for p in good})
    report = {"seconds": round(len(iq) / args.rate, 3), "pdus": len(pdus),
              "crc_ok": len(good), "crc_fail": crc_fail, "payload_sizes": sizes[:10]}
    one_byte = [p[0] for p in good if len(p) == 1]
    if one_byte:
        # Fase 1: contador de 8 bits. Huecos = tramas que no llegaron.
        gaps = [((b - a) & 0xFF) - 1 for a, b in zip(one_byte, one_byte[1:])]
        missing = sum(g for g in gaps if 0 < g < 128)
        report.update(counter_frames=len(one_byte), counter_missing=missing,
                      counter_loss_pct=round(100 * missing / max(len(one_byte) + missing, 1), 2),
                      gap_histogram={str(g): gaps.count(g) for g in sorted(set(gaps)) if g})
    print(json.dumps(report))
    return 0


def video_frames(h264, max_fragment=None):
    """H.264 Annex-B -> (tramas de radio, NALUs originales) como las arma el emisor."""
    import config
    from packets.nalu_parser import extract_nalus, nalu_type
    from packets.packetizer import Paketizer
    from packets.priority_classifier import obtain_classification_nalu
    from transport.datagram import build_datagram

    if max_fragment is None:
        max_fragment = config.RADIO_DATAGRAM_BYTES - config.REAL_HEADER_SIZE
    packetizer = Paketizer(max_fragment=max_fragment)
    nalus = extract_nalus(h264)
    frames = []
    for nalu in nalus:
        kind = nalu_type(nalu)
        for packet in packetizer.packetize(nalu, kind, obtain_classification_nalu(kind)):
            frames.append(build_frame(build_datagram(packet)))
    return frames, nalus


def cmd_video(args):
    """Vídeo H.264 real por TX continuo + canal + cadena de RX; escribe lo reensamblado."""
    from packets.nalu_parser import nalu_type
    from packets.reassembler import Reassembler
    from radio.l1_offline import simulate_channel
    from transport.datagram import parse_datagram

    frames, nalus = video_frames(Path(args.input).read_bytes())
    wave, fill = transmit(frames, max_queue=len(frames) + 1)
    if args.channel == "hackrf":
        wave = simulate_channel(wave, snr_db=args.snr, cfo_hz=args.cfo, repeats=1,
                                rms_dbfs=-12.0)
    pdus = receive(wave)
    reassembler = Reassembler(max_pending=10_000, max_age_s=1e9)
    good = bad = 0
    out = []
    for pdu in pdus:
        try:
            datagram = decode_body(pdu)
        except FramingError:
            bad += 1
            continue
        good += 1
        header, payload = parse_datagram(datagram)
        nalu = reassembler.feed(header, payload)
        if nalu is not None:
            out.append(nalu)
    Path(args.output).write_bytes(b"".join(b"\x00\x00\x00\x01" + n for n in out))
    report = {"frames_sent": len(frames), "pdus": len(pdus), "ok": good, "discarded": bad,
              "nalus_sent": len(nalus), "nalus_received": len(out),
              "nalus_exact": sum(1 for n in out if n in set(nalus)),
              "slices_lost": sum(1 for n in nalus if nalu_type(n) in (1, 5)) -
                             sum(1 for n in out if nalu_type(n) in (1, 5))}
    print(json.dumps(report))
    return 0


def cmd_selftest(_args):
    """Semántica del bloque, sin modular."""
    import pmt  # noqa: F401
    from radio.gr_blocks.idle_fill import IdleFill

    from radio.gr_blocks.idle_fill import IDLE_BITS

    checks = {}
    fill = IdleFill(2)
    out = np.zeros(1022, dtype=np.uint8)
    fill.work([], [out[:300]])
    fill.work([], [out[300:]])
    # PN9: periodo 511, equilibrada (256 unos), continua entre llamadas.
    checks["idle_pn9"] = (len(IDLE_BITS) == 511 and int(IDLE_BITS.sum()) == 256
                          and np.array_equal(out[:511], IDLE_BITS)
                          and np.array_equal(out[511:], IDLE_BITS))
    # Sin rachas largas de un mismo bit (las que hacen deslizar el reloj del RX).
    runs = np.diff(np.flatnonzero(np.diff(np.concatenate([[2], IDLE_BITS, [2]])) != 0))
    checks["idle_sin_rachas_largas"] = int(runs.max()) <= 9

    fill = IdleFill(8)
    a, b = b"\xf0\x0f", b"\xff"
    fill.handle_pdu(pdu_msg(a))
    fill.handle_pdu(pdu_msg(b))
    out = np.zeros(40, dtype=np.uint8)
    fill.work([], [out])
    checks["tramas_en_orden"] = np.packbits(out[:24]).tobytes() == a + b
    checks["relleno_tras_trama"] = np.array_equal(out[24:], IDLE_BITS[:16])
    checks["contadores"] = (fill.frames_in, fill.frames_out) == (2, 2)

    fill = IdleFill(2)
    for value in range(5):
        fill.handle_pdu(pdu_msg(bytes([value])))
    out = np.zeros(16, dtype=np.uint8)
    fill.work([], [out])
    checks["cola_acotada_descarta_las_viejas"] = (
        fill.dropped == 3 and np.packbits(out).tobytes() == b"\x03\x04")

    fill = IdleFill(4)
    fill.handle_pdu(pdu_msg(b"\xaa\xbb"))
    first = np.zeros(5, dtype=np.uint8)
    second = np.zeros(11, dtype=np.uint8)
    fill.work([], [first])
    fill.work([], [second])
    checks["trama_partida_entre_llamadas"] = (
        np.packbits(np.concatenate([first, second])).tobytes() == b"\xaa\xbb")

    fill = IdleFill(4)
    fill.handle_pdu(pmt.PMT_NIL)
    checks["pdu_malo_no_tumba"] = fill.bad_pdus == 1

    print(json.dumps(checks))
    return 0 if all(checks.values()) else 1


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    link = sub.add_parser("link", help="modula, pasa por el canal y decodifica")
    link.add_argument("--frames", type=int, default=40)
    link.add_argument("--size", type=int, default=500, help="bytes de payload por trama")
    link.add_argument("--channel", choices=("none", "hackrf"), default="none")
    link.add_argument("--snr", type=float, default=20.0, help="SNR en 1,5 MHz (dB)")
    link.add_argument("--cfo", type=float, default=3e3, help="desvío de frecuencia (Hz)")
    link.add_argument("--fec", type=int, default=None, help="bytes de paridad RS (def.: config)")
    link.add_argument("--gap-bits", type=int, default=0,
                      help="bits de relleno antes de cada trama (tráfico a ráfagas, como el vídeo)")
    link.set_defaults(func=cmd_link)
    decode = sub.add_parser("decode", help="decodifica una captura I/Q real")
    decode.add_argument("capture")
    decode.add_argument("--rate", type=float, default=8e6)
    decode.add_argument("--format", choices=("int8", "int16"), default="int8")
    decode.add_argument("--skip", type=int, default=100_000, help="muestras iniciales a descartar")
    decode.add_argument("--seconds", type=float, help="usar solo los primeros N segundos")
    decode.add_argument("--fec", type=int, default=None,
                        help="bytes de paridad RS con que se emitió (def.: config; 0 = sin FEC)")
    decode.set_defaults(func=cmd_decode)
    video = sub.add_parser("video", help="vídeo H.264 real por el enlace simulado")
    video.add_argument("input", help="archivo H.264 Annex-B")
    video.add_argument("output", help="dónde escribir lo reensamblado")
    video.add_argument("--channel", choices=("none", "hackrf"), default="none")
    video.add_argument("--snr", type=float, default=25.0, help="SNR en 1,5 MHz (dB)")
    video.add_argument("--cfo", type=float, default=3e3, help="desvío de frecuencia (Hz)")
    video.set_defaults(func=cmd_video)
    selftest = sub.add_parser("selftest", help="semántica del bloque idle fill")
    selftest.set_defaults(func=cmd_selftest)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
