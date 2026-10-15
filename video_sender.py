"""Emisor de vídeo: fuente H.264 -> NALUs -> scheduler -> pacer -> transporte.

Dos hilos: el principal lee el codificador y encola NALUs (no puede bloquearse o ffmpeg se
atasca); el hilo emisor desencola por prioridad y envía al ritmo del aire (Pacer). Si el
codificador produce más de lo que cabe, el scheduler descarta lo más viejo por prioridad en
vez de dejar crecer la latencia.

Es la estación A (TX). No sabe nada del receptor: no hay canal de retorno, así que todo lo
que el RX necesita para engancharse (SPS/PPS, intra-refresh) va en el propio flujo.
"""

import json
import threading
import time

import config
from packets.nalu_parser import nalu_type
from packets.packetScheduler import PacketScheduler
from packets.packetizer import Paketizer
from packets.priority_classifier import obtain_classification_nalu
from radio.framing import frame_overhead
from transport.datagram import build_datagram


def air_bits(datagram_len):
    """Bits que ocupa en el aire un datagrama de vídeo con el framing de radio."""
    return 8 * (datagram_len + frame_overhead(datagram_len))


class TxStats:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.started = clock()
        self.nalus_in = 0
        self.packets_sent = 0
        self.bytes_sent = 0
        self.air_bits = 0
        self.send_errors = 0
        self.nal_types = {}

    def nalu(self, nal_type):
        self.nalus_in += 1
        self.nal_types[nal_type] = self.nal_types.get(nal_type, 0) + 1

    def sent(self, datagram_len):
        self.packets_sent += 1
        self.bytes_sent += datagram_len
        self.air_bits += air_bits(datagram_len)

    def to_dict(self, scheduler=None, pacer=None):
        elapsed = max(self._clock() - self.started, 1e-9)
        data = {
            "seconds": round(elapsed, 3),
            "nalus_in": self.nalus_in,
            "packets_sent": self.packets_sent,
            "bytes_sent": self.bytes_sent,
            "goodput_kbps": round(8 * self.bytes_sent / elapsed / 1e3, 1),
            "air_kbps": round(self.air_bits / elapsed / 1e3, 1),
            "send_errors": self.send_errors,
            "nal_types": {str(k): v for k, v in sorted(self.nal_types.items())},
        }
        if scheduler is not None:
            data["scheduler_dropped"] = scheduler.dropped_count()
        if pacer is not None:
            data["pacer_wait_s"] = round(pacer.waited_s, 3)
        return data

    def summary(self, scheduler=None, pacer=None):
        d = self.to_dict(scheduler, pacer)
        return ("RESUMEN_VIDEO_TX " + " ".join(
            f"{k}={v}" for k, v in d.items() if not isinstance(v, dict)))


class SenderPump(threading.Thread):
    """Desencola grupos de paquetes y los envía respetando el pacer."""

    def __init__(self, scheduler, transport, pacer, stats, stop):
        super().__init__(name="video-sender", daemon=True)
        self.scheduler = scheduler
        self.transport = transport
        self.pacer = pacer
        self.stats = stats
        self.stop = stop
        self.error = None
        self._wake = threading.Event()

    def notify(self):
        self._wake.set()

    def run(self):
        try:
            while not self.stop.is_set():
                group = self.scheduler.dequeue()
                if group is None:
                    self._wake.wait(0.01)
                    self._wake.clear()
                    continue
                for packet in group:
                    size = len(build_datagram(packet))
                    if self.pacer is not None:
                        self.pacer.wait(air_bits(size))
                    sent = self.transport.send_packet(packet)
                    if sent:
                        self.stats.sent(sent)
        except Exception as error:  # noqa: BLE001 - se reporta en el hilo principal
            self.error = error
            self.stop.set()


def run_sender(source, transport, *, pacer=None, scheduler=None, packetizer=None,
               stats=None, stop=None, seconds=None, clock=time.monotonic, drain_s=1.0):
    """Bucle del emisor hasta EOF de la fuente, `seconds` o `stop`. Devuelve TxStats."""
    scheduler = scheduler if scheduler is not None else PacketScheduler()
    packetizer = packetizer if packetizer is not None else Paketizer(
        max_fragment=config.RADIO_DATAGRAM_BYTES - config.REAL_HEADER_SIZE)
    stats = stats if stats is not None else TxStats(clock)
    stop = stop if stop is not None else threading.Event()
    pump = SenderPump(scheduler, transport, pacer, stats, stop)
    pump.start()
    deadline = clock() + seconds if seconds else None
    try:
        while not stop.is_set():
            if deadline is not None and clock() >= deadline:
                break
            chunk = source.read_chunk()
            if chunk is None:
                break
            for nalu in source.obtain_nalus_from_chunk(chunk) or []:
                kind = nalu_type(nalu)
                stats.nalu(kind)
                scheduler.enqueue(packetizer.packetize(nalu, kind, obtain_classification_nalu(kind)))
                pump.notify()
        # Deja salir lo que ya está en cola (sin esperar más de drain_s).
        end = clock() + drain_s
        while scheduler.has_packets() and clock() < end and not stop.is_set():
            time.sleep(0.01)
    finally:
        stop.set()
        pump.join(timeout=5)
    if pump.error is not None:
        raise pump.error
    stats.scheduler = scheduler
    return stats


def write_stats(path, stats, scheduler=None, pacer=None, extra=None):
    data = stats.to_dict(scheduler, pacer)
    data.update(extra or {})
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    return data
