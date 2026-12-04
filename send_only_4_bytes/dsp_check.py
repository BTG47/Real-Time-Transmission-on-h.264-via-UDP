"""Pre-requisito DSP de la Fase 1: ¿sobrevive un payload de 1 byte?

radio/loopback_dsp.py solo prueba un payload de 24 B. La Fase 1 manda 1 B, que
es una longitud distinta, y el demodulador entrega el último byte incompleto si
no llega trama siguiente. Este script manda la misma secuencia que tx_byte.py
(un contador rodante de 8 bits a 10 Hz) y comprueba que el RX la recibe en orden.

No toca la radio: cierra la cadena TX→RX dentro de un solo flowgraph, así que si
esto falla el problema es de DSP/framing y no de capa física.

Uso:
    python send_only_4_bytes/dsp_check.py
    python send_only_4_bytes/dsp_check.py --bytes 60 --interval 0.1
"""

import argparse
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from radio.loopback_dsp import build, pmt_blob
from radio.framing import build_frame


# Lo único que se perdona: la última trama, que el demodulador cierra con la siguiente.
MAX_COLA_PERDIDA = 1


def expected_sequence(count: int, start: int = 0) -> bytes:
    """La secuencia que tx_byte.py manda: contador de 8 bits que da la vuelta."""
    return bytes((start + i) & 0xFF for i in range(count))


def analyse(sent: bytes, received: bytes) -> dict:
    """Compara la secuencia enviada con la recibida.

    La cola se pierde: el demodulador necesita los bits de la trama siguiente
    para cerrar el último byte. Tolera perder la última trama, pero nada más:
    una captura vacía (pérdida total) o con huecos largos NO es válida, aunque
    técnicamente sea un prefijo de lo enviado.
    """
    exacto = received == sent
    prefijo = sent.startswith(received)
    perdidos = len(sent) - len(received) if prefijo else None
    # ¿seguimos en secuencia aunque falte la cola?
    en_orden = prefijo or all(
        received[i] == sent[i] for i in range(min(len(sent), len(received)))
    )
    return {
        "exacto": exacto,
        "prefijo": prefijo,
        "en_orden": en_orden,
        "perdidos": perdidos,
        "cola_aceptable": bool(received) and prefijo and perdidos <= MAX_COLA_PERDIDA,
        "len_enviado": len(sent),
        "len_recibido": len(received),
    }


def run(count: int, interval: float, settle: float = 0.5, wait: float = 1.5) -> dict:
    import zmq

    sent = expected_sequence(count)
    top, endpoint, sink = build(endpoint=f"tcp://127.0.0.1:{_free_port()}")
    context = zmq.Context()
    push = context.socket(zmq.PUSH)
    push.bind(endpoint)
    top.start()
    try:
        time.sleep(settle)
        for value in sent:
            push.send(pmt_blob(build_frame(bytes([value]), crc=False)))
            time.sleep(interval)
        time.sleep(wait)
        received = bytes(sink.data())
    finally:
        top.stop()
        top.wait()
        push.close()
        context.term()
    result = analyse(sent, received)
    result["sent"] = sent
    result["received"] = received
    return result


def _free_port():
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="dsp_check.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bytes", type=int, default=40,
                        help="tramas de 1 B a emitir (default 40)")
    parser.add_argument("--interval", type=float, default=0.1,
                        help="segundos entre tramas (default 0.1 = 10 Hz)")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    try:
        from gnuradio import digital  # noqa: F401
    except ImportError as error:
        print(f"hace falta GNU Radio para este chequeo: {error}", file=sys.stderr)
        return 2

    frame_size = len(build_frame(bytes([0]), crc=False))
    print("payload: 1 byte por trama (contador rodante de 8 bits)")
    print(f"tramas:  {args.bytes}  intervalo: {args.interval:.3f} s")
    print(f"frame:   {frame_size} B por trama "
          f"({frame_size - 1} B de cabecera + 1 B de payload)")
    print()

    result = run(args.bytes, args.interval)
    sent, received = result["sent"], result["received"]

    print(f"enviado:   {len(sent)} B  {sent.hex(' ')}")
    print(f"recibido:  {len(received)} B  {received.hex(' ')}")
    print()

    if result["exacto"]:
        print(f"OK: los {args.bytes} bytes vuelven intactos y en orden")
        return 0
    if result["cola_aceptable"] and result["en_orden"]:
        print(f"OK con cola truncada: faltan {result['perdidos']} byte(s) al "
              f"final (esperado: el demodulador cierra con la trama siguiente)")
        return 0

    print("FALLO: el payload de 1 B no sobrevive la cadena DSP")
    print(f"  exacto={result['exacto']} prefijo={result['prefijo']} "
          f"en_orden={result['en_orden']}")
    print("Causas probables:")
    print("  - el demodulador no cierra el byte: sube --bytes para que llegue trama siguiente")
    print("  - CFO por encima de lo cubierto por freq_error (ver radio/loopback_dsp.py --freq-error)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
