"""Loopback del DSP del enlace, sin radio.

Une la mitad del TX con la mitad del RX en un único flowgraph y comprueba que
el payload vuelve byte a byte. Es el paso que separa "el DSP está bien" de
"el problema es de RF", y por eso usa exactamente los mismos bloques y los
mismos parámetros que los flowgraphs reales.

Uso:

    python radio/loopback_dsp.py                 # prueba del estado actual
    python radio/loopback_dsp.py --tx-access-code 0   # reproduce el preámbulo de 1 bit

No necesita GNU Radio para el análisis: si falta, avisa.
"""

import argparse
import struct
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from radio.framing import DEFAULT_ACCESS_CODE_BITS, build_frame

PAYLOAD = b"hola-mundo-prueba-de-dsp"
SPS = 8
BT = 0.3
GAIN_MU = 0.175
MU = 0.5
OMEGA_LIMIT = 0.005


def build(access_code=None, sps=SPS, freq_error=0.0, endpoint=None):
    """TX (pull_msg_source + pdu_to_tagged_stream + gmsk_mod) -> RX (demod + correlator + repack).

    Los bloques y sus parámetros son los de los flowgraphs reales: el mismo
    pull_msg_source que consume el TX, el mismo gmsk_mod, y la mitad de RX tal
    cual está en rx_*.grc. La cabecera la arma radio/framing.py, igual que el
    transporte de producción.
    """
    from gnuradio import blocks, digital, gr, pdu, zeromq

    if access_code is None:
        access_code = digital.packet_utils.default_access_code
    if endpoint is None:
        endpoint = "inproc://loopback_dsp"

    source = zeromq.pull_msg_source(endpoint, 100, False)
    to_stream = pdu.pdu_to_tagged_stream(gr.types.byte_t, "packet_len")
    modulator = digital.gmsk_mod(samples_per_symbol=sps, bt=BT, verbose=False,
                                 log=False, do_unpack=True)
    demodulator = digital.gmsk_demod(samples_per_symbol=sps, gain_mu=GAIN_MU,
                                     mu=MU, omega_relative_limit=OMEGA_LIMIT,
                                     freq_error=freq_error, verbose=False, log=False)
    correlator = digital.correlate_access_code_bb_ts(access_code, 0, "packet_len")
    repack = blocks.repack_bits_bb(1, 8, "packet_len", False, gr.GR_MSB_FIRST)
    sink = blocks.vector_sink_b(1)

    top = gr.top_block("loopback_dsp")
    top.msg_connect((source, "out"), (to_stream, "pdus"))
    top.connect((to_stream, 0), (modulator, 0), (demodulator, 0),
                (correlator, 0), (repack, 0), (sink, 0))
    return top, endpoint, sink



def run_once(repeats=3, settle=0.5, wait=1.5, endpoint=None, **kwargs):
    """Emite tramas por ZMQ y devuelve (bytes_rx, payload_encontrado).

    Se mandan varias porque el demodulador entrega el último payload de forma
    parcial: los bits de cola los completa el preámbulo de la trama siguiente.
    Una sola trama deja el último bloque a medias, igual que en radio real.
    """
    import zmq

    if endpoint is None:
        endpoint = f"tcp://127.0.0.1:{_free_port()}"
    top, endpoint, sink = build(endpoint=endpoint, **kwargs)
    context = zmq.Context()
    push = context.socket(zmq.PUSH)
    # pull_msg_source va con bind=False en los flowgraphs, o sea conecta; el PUSH
    # debe hacer bind para que el handshake ZMQ se complete.
    push.bind(endpoint)
    top.start()
    try:
        time.sleep(settle)
        for _ in range(repeats):
            push.send(pmt_blob(build_frame(PAYLOAD)))
            time.sleep(0.1)
        time.sleep(wait)
        received = bytes(sink.data())
    finally:
        top.stop()
        top.wait()
        push.close()
        context.term()
    return received, PAYLOAD in received


def _free_port():
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pmt_blob(data):
    """Exactamente el frame que emite radio/zmq_pdu_transport.py: el PDU canónico
    cons(meta, vector) que pdu_to_tagged_stream sabe deshacer."""
    from radio.pmt_codec import encode_u8vector_pdu
    return encode_u8vector_pdu(data)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="loopback_dsp.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--freq-error", type=float, default=0.0,
                        help="freq_error del demodulador, para simular CFO")
    parser.add_argument("--sps", type=int, default=SPS)
    parser.add_argument("--repeats", type=int, default=3,
                        help="tramas a enviar (hacen falta para cerrar la última)")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    try:
        from gnuradio import digital
        default_ac = digital.packet_utils.default_access_code
    except ImportError as error:
        print(f"hace falta GNU Radio para este bucle: {error}", file=sys.stderr)
        return 2

    if default_ac != DEFAULT_ACCESS_CODE_BITS:
        print(f"aviso: el access code por defecto de GNU Radio ({default_ac}) "
              f"no es el que lleva radio/framing.py ({DEFAULT_ACCESS_CODE_BITS})",
              file=sys.stderr)

    frame = build_frame(PAYLOAD)
    print(f"payload enviado ({len(PAYLOAD)} B): {PAYLOAD!r}")
    print(f"trama ({len(frame)} B): access code + longitud x2 + payload")
    print(f"  cabecera: {frame[:12].hex(' ')}")
    print(f"  access code que correlaciona el RX: {len(default_ac)} bits")
    print()

    received, ok = run_once(repeats=args.repeats, freq_error=args.freq_error,
                            sps=args.sps)
    print(f"bytes recibidos: {len(received)}")
    if received:
        print(f"primeros bytes: {received[:24].hex(' ')}")
    print("OK: el payload vuelve intacto" if ok else "FALLO: el payload no volvió")
    if not ok:
        print("\nEl DSP no cierra el lazo con estos parámetros. Causas probables:")
        print("  - el access code de radio/framing.py no es el que correlaciona el RX")
        print("  - CFO por encima de lo que cubre freq_error (prueba --freq-error)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
