"""Estación B (RX): escucha el enlace de radio, reensambla H.264 y lo reproduce/guarda.

Escucha primero y no se cansa: la HackRF es semidúplex y no hay canal de retorno, así que
el receptor no espera ningún saludo del emisor. Se engancha al flujo cuando llegue (SPS/PPS
e intra-refresh vienen en el propio vídeo) y un silencio no lo cierra.

Uso (desde la raíz del repo, con el flowgraph de RX corriendo: radio/run_radio.py --rx):
    python video_receiver.py --out logs/video_x/rx            # hasta Ctrl+C, con ffplay
    python video_receiver.py --seconds 40 --no-play --out DIR

--out guarda received.h264 y rx_stats.json.
"""

import argparse
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
from metrics.link_stats import RxStats
from packets.nalu_parser import nalu_type
from packets.reassembler import Reassembler
from packets.reorder import ReorderBuffer
from transport.datagram import parse_datagram
from transport.packet_fec import FecDecoder

START_CODE = b"\x00\x00\x00\x01"
LINK_COUNTERS = ("tramas", "no_pmt", "crc_fail", "fec_fail", "validas")


class VideoSink:
    """Escribe NALUs Annex-B en un archivo y, opcionalmente, en ffplay."""

    def __init__(self, path=None, play=False):
        self._file = open(path, "wb") if path else None
        self._player = None
        if play:
            self._player = subprocess.Popen(
                ["ffplay", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer",
                 "-flags", "low_delay", "-framedrop", "-window_title", "RF video (RX)",
                 "-f", "h264", "-"],
                stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def write(self, nalu):
        data = START_CODE + nalu
        if self._file is not None:
            self._file.write(data)
        if self._player is not None and self._player.stdin is not None:
            try:
                self._player.stdin.write(data)
                self._player.stdin.flush()
            except (BrokenPipeError, OSError):
                # Cerraron la ventana: se sigue guardando y midiendo.
                self._player = None

    def close(self):
        if self._file is not None:
            self._file.close()
        if self._player is not None:
            try:
                self._player.stdin.close()
            except OSError:
                pass
            self._player.terminate()


def link_counters(rx, fec=None, reorder=None):
    counters = {key: rx.debug.get(key, 0) for key in LINK_COUNTERS}
    if fec is not None:
        counters.update(fec.stats())
    if reorder is not None:
        counters["reorder_skipped"] = reorder.skipped
        counters["reorder_late"] = reorder.late
    return counters


def make_fec_decoder(m=None):
    """FecDecoder si el enlace usa FEC de paquetes (config.VIDEO_FEC_M > 0)."""
    m = config.VIDEO_FEC_M if m is None else m
    return FecDecoder() if m else None


def run_receiver(rx, sink, *, stats=None, reassembler=None, stop=None, seconds=None,
                 report_every=5.0, clock=time.monotonic, out=sys.stdout, fec=None,
                 reorder=None, trace=None):
    """Bucle de recepción hasta `stop` o `seconds`. Un timeout del socket no lo termina.

    Con `fec` (FecDecoder) los paquetes llegan envueltos y los perdidos se reconstruyen con
    la paridad; `reorder` (ReorderBuffer) los devuelve al orden de la secuencia antes del
    reensamblado, que el decodificador H.264 necesita.
    """
    stats = stats if stats is not None else RxStats(clock)
    reassembler = reassembler if reassembler is not None else Reassembler()
    stop = stop if stop is not None else threading.Event()
    started = clock()
    next_report = started + report_every

    def deliver(header, payload):
        nalu = reassembler.feed(header, payload)
        if nalu is not None:
            stats.nalu(nalu_type(nalu))
            sink.write(nalu)

    def accept(datagram, recovered=False):
        try:
            header, payload = parse_datagram(datagram)
        except ValueError:
            stats.bad_datagram()
            return
        if trace is not None:
            # Una línea por datagrama: para ver cuándo y cómo se pierden (--trace).
            trace.write(f"{clock() - started:.4f} {header.packet_sequence} {header.nal_type} "
                        f"{len(payload)} {int(recovered)}\n")
        if not stats.packet(header, len(payload)):
            return
        if reorder is None:
            deliver(header, payload)
            return
        for item in reorder.push(header.packet_sequence, (header, payload)):
            deliver(*item)

    while not stop.is_set():
        now = clock()
        if seconds is not None and now - started >= seconds:
            break
        if now >= next_report:
            d = stats.to_dict(link_counters(rx, fec, reorder), reassembler)
            print(f"  ... {now - started:5.1f}s paquetes={d['packets']} perdidos={d['lost']} "
                  f"crc_fail={d.get('crc_fail')} fec_fail={d.get('fec_fail')} "
                  f"recuperados={d.get('fec_recovered', 0)} nalus={d['nalus']} "
                  f"lat_p50={d['latency_ms_p50']}ms", file=out, flush=True)
            next_report += report_every
        if reorder is not None:
            for item in reorder.poll():
                deliver(*item)
        wire = rx.recv_timeout()
        if wire is None:
            continue
        if fec is None:
            accept(wire)
            continue
        before = fec.recovered
        delivered = fec.push(wire)
        fresh = len(delivered) - (fec.recovered - before)
        for number, datagram in enumerate(delivered):
            accept(datagram, recovered=number >= fresh)
    if reorder is not None:
        for item in reorder.flush():
            deliver(*item)
    return stats, reassembler


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="video_receiver.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, help="duración (por defecto, hasta Ctrl+C)")
    parser.add_argument("--out", help="directorio para received.h264 y rx_stats.json")
    parser.add_argument("--no-play", action="store_true", help="no abrir ffplay")
    parser.add_argument("--trace", help="archivo con una línea por datagrama (t seq tipo bytes recuperado)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        from radio.zmq_pdu_receiver import ZMQPduReceiver
        rx = ZMQPduReceiver(rcvtimeo_ms=500)
    except Exception as error:                          # noqa: BLE001
        print(f"no se pudo abrir el receptor: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    sink = VideoSink(out_dir / "received.h264" if out_dir else None, play=not args.no_play)
    fec = make_fec_decoder()
    reorder = ReorderBuffer(config.RX_REORDER_MS / 1000.0) if fec is not None else None
    # El orquestador espera esta línea para arrancar el TX (escuchar primero).
    print("RX_LISTO escuchando el enlace de radio", flush=True)
    try:
        trace = open(args.trace, "w") if args.trace else None
        stats, reassembler = run_receiver(rx, sink, stop=stop, seconds=args.seconds,
                                          fec=fec, reorder=reorder, trace=trace)
    finally:
        if args.trace and trace is not None:
            trace.close()
        sink.close()
        counters = link_counters(rx, fec, reorder)
        rx.close()
    print(stats.summary(counters, reassembler), flush=True)
    if out_dir:
        with open(out_dir / "rx_stats.json", "w", encoding="utf-8") as handle:
            json.dump(stats.to_dict(counters, reassembler), handle, indent=2)
    return 0 if stats.packets else 1


if __name__ == "__main__":
    sys.exit(main())
