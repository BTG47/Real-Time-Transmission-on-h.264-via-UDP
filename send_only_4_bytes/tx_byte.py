"""Fase 1, punto A: manda un byte constante por el switch de transporte.

No hay vídeo, ni packetizer, ni VideoHeader. El bucle es este y nada más:

    valor = (start + i) & 0xFF          # contador rodante de 8 bits
    transport.send_bytes(bytes([valor])) # el switch elige UDP o radio

El contador rodante de 8 bits sirve para dos cosas a la vez: manda exactamente
1 byte (la Fase 1) y deja que el RX detecte huecos calculando qué valor debería
venir después.

Uso:
    python send_only_4_bytes/tx_byte.py --seconds 30          # 10 Hz por defecto
    python send_only_4_bytes/tx_byte.py --interval 0.05 -s 10
    RADIO_DEBUG=1 python send_only_4_bytes/tx_byte.py -s 10
"""

import argparse
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def expected_count(seconds: float, interval: float) -> int:
    """Tramas que deberían salir en `seconds` a `interval` de separación."""
    if interval <= 0:
        return 0
    return int(seconds / interval)


def loop(send, seconds: float, interval: float, start: int = 0,
         clock=time.monotonic, sleep=time.sleep) -> dict:
    """Bucle de envío. `send` es transport.send_bytes, inyectable para las pruebas.

    El calendario es absoluto (next_t += interval) y no relativo: si un envío se
    retrasa, el siguiente no se encadena al final, que es como se mantiene la
    tasa real de 10 Hz.
    """
    enviados = 0
    errores = 0
    fatal = None
    started = clock()
    next_t = started
    while True:
        if clock() - started >= seconds:
            break
        value = (start + enviados) & 0xFF
        try:
            send(bytes([value]))
            enviados += 1
        except KeyboardInterrupt:
            fatal = "interrumpido"
            break
        except Exception as error:                    # noqa: BLE001
            errores += 1
            fatal = f"{type(error).__name__}: {error}"
            # Un NoPeerError no se recupera solo: sin PULL no hay a quién mandar.
            if type(error).__name__ == "NoPeerError":
                break
        next_t += interval
        delay = next_t - clock()
        if delay > 0:
            sleep(delay)
    duration = clock() - started
    return {
        "enviados": enviados,
        "errores": errores,
        "duracion": duration,
        "hz": (enviados / duration) if duration > 0 else 0.0,
        "fatal": fatal,
        "esperados": expected_count(duration, interval),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="tx_byte.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", "--interval", type=float, default=0.1,
                        help="segundos entre bytes (default 0.1 = 10 Hz)")
    parser.add_argument("-s", "--seconds", type=float, default=30.0,
                        help="duración en segundos (default 30)")
    parser.add_argument("--start", type=int, default=0,
                        help="primer valor del contador (default 0)")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    try:
        from transport.transport_factory import get_transport
        transport = get_transport()
    except Exception as error:                        # noqa: BLE001
        print(f"no se pudo abrir el transporte: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 2

    print(f"tx_byte: {args.seconds:g}s a {1.0 / args.interval:g} Hz "
          f"({expected_count(args.seconds, args.interval)} bytes esperados)",
          flush=True)

    try:
        result = loop(transport.send_bytes, args.seconds, args.interval,
                      start=args.start)
    finally:
        transport.close()

    print(f"RESUMEN_TX enviados={result['enviados']} errores={result['errores']} "
          f"duracion={result['duracion']:.2f} hz={result['hz']:.2f} "
          f"esperados={result['esperados']}", flush=True)
    if result["fatal"]:
        print(f"FIN_TX motivo={result['fatal']}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
