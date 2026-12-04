"""Fase 1, punto B: recibe el byte constante y mide cuántos llegan.

Tampoco hay vídeo: no hay parse_datagram, ni Reassembler, ni ffplay. El receptor
de radio ya devuelve el payload crudo en ZMQPduReceiver.recv_timeout(), que es
exactamente lo que manda tx_byte.py.

Dos medidas, independientes la una de la otra:

1. **Recibidos** — el total que llega. Con este y `enviados` (del log del TX) el
   orquestador calcula el % de pérdida de forma exacta, sin supuestos.
2. **Secuencia** — el byte es un contador de 8 bits, así que el RX sabe qué
   valor debería venir. Un salto hacia delante son tramas perdidas; un salto
   hacia atrás no se puede deshacer con un solo byte y se cuenta como byte
   corrupto.

Uso:
    python send_only_4_bytes/rx_byte.py --seconds 32
    RADIO_DEBUG=1 python send_only_4_bytes/rx_byte.py -s 32 --first 0
"""

import argparse
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class ByteSequence:
    """Contabiliza la secuencia de un contador rodante de 8 bits."""

    def __init__(self, first=None):
        self.recibidos = 0
        self.coinciden = 0
        self.perdidos = 0          # tramas por delante: saltos hacia adelante
        self.discontinuidades = 0   # veces que no vino el valor esperado
        self.corruptos = 0          # saltos hacia atrás: indistinguibles de corrupción
        self.tallas_malas = 0       # PDU que no mide exactamente 1 byte
        self.duplicados = 0
        self.expected_first = first
        self.first_seen = None
        self.last = None
        self.primero_correcto = None

    def feed(self, data: bytes) -> None:
        if len(data) != 1:
            self.tallas_malas += 1
            return
        value = data[0]
        self.recibidos += 1

        if self.first_seen is None:
            self.first_seen = value
            if self.expected_first is None:
                self.primero_correcto = None
            else:
                self.primero_correcto = (value == self.expected_first)
            self.last = value
            self.coinciden += 1
            return

        expected = (self.last + 1) & 0xFF
        if value == expected:
            self.coinciden += 1
            self.last = value
            return
        if value == self.last:
            self.duplicados += 1
            return

        delta = (value - expected) & 0xFF
        if delta < 128:
            # Se saltó `delta` valores hacia delante: se perdieron delta tramas.
            self.perdidos += delta
            self.discontinuidades += 1
        else:
            # Saltó hacia atrás: o un byte corrompido, o nos quedamos sin recibir
            # durante casi dos vueltas del contador. Con 1 byte no se puede saber.
            self.corruptos += 1
            self.discontinuidades += 1
        self.last = value

    @property
    def perdidos_pct(self) -> float:
        base = self.recibidos + self.perdidos
        return (100.0 * self.perdidos / base) if base else 0.0

    @property
    def en_orden(self) -> bool:
        return self.discontinuidades == 0 and self.duplicados == 0

    def resumen(self) -> str:
        primero = "n/a"
        if self.primero_correcto is True:
            primero = "ok"
        elif self.primero_correcto is False:
            primero = f"ko(hubo {self.first_seen})"
        return (
            f"RESUMEN_RX recibidos={self.recibidos} coinciden={self.coinciden} "
            f"perdidos={self.perdidos} perdidos_pct={self.perdidos_pct:.2f} "
            f"discontinuidades={self.discontinuidades} corruptos={self.corruptos} "
            f"duplicados={self.duplicados} tallas_malas={self.tallas_malas} "
            f"primero={primero} orden={'ok' if self.en_orden else 'ko'}"
        )


def run(rx, seconds: float, first=None, report_every: float = 5.0,
        clock=time.monotonic, out=sys.stdout) -> ByteSequence:
    """Bucle de recepción hasta agotar `seconds`. `rx` es un ZMQPduReceiver."""
    seq = ByteSequence(first=first)
    started = clock()
    next_report = started + report_every
    while True:
        data = rx.recv_timeout()
        now = clock()
        if data is not None:
            seq.feed(data)
        if now >= next_report:
            print(f"  ... {now - started:5.1f}s  recibidos={seq.recibidos} "
                  f"perdidos={seq.perdidos} corruptos={seq.corruptos}",
                  file=out, flush=True)
            next_report += report_every
        if now - started >= seconds:
            return seq


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="rx_byte.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-s", "--seconds", type=float, default=32.0,
                        help="duración en segundos (default 32)")
    parser.add_argument("--first", type=lambda s: int(s, 0), default=None,
                        help="valor esperado en la 1ª trama (p.ej. 0 o 0x10)")
    parser.add_argument("--report", type=float, default=5.0,
                        help="segundos entre líneas de progreso (default 5)")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    try:
        from radio.zmq_pdu_receiver import ZMQPduReceiver
        rx = ZMQPduReceiver()
    except Exception as error:                        # noqa: BLE001
        print(f"no se pudo abrir el receptor: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 2

    print(f"rx_byte: escuchando durante {args.seconds:g}s "
          f"(timeout de socket por trama: 5 s)", flush=True)
    try:
        seq = run(rx, args.seconds, first=args.first, report_every=args.report)
    except KeyboardInterrupt:
        pass
    finally:
        rx.close()

    print(seq.resumen(), flush=True)
    if seq.recibidos == 0:
        print("FIN_RX motivo=nada_recibido", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
