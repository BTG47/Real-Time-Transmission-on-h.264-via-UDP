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
from transport.packet_fec import FecEncoder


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
        self.parity_sent = 0
        self.parity_bytes = 0
        self.send_errors = 0
        self.nal_types = {}

    def nalu(self, nal_type):
        self.nalus_in += 1
        self.nal_types[nal_type] = self.nal_types.get(nal_type, 0) + 1

    def sent(self, datagram_len, wire_len=None):
        self.packets_sent += 1
        self.bytes_sent += datagram_len
        self.air_bits += air_bits(wire_len if wire_len is not None else datagram_len)

    def parity(self, wire_len):
        self.parity_sent += 1
        self.parity_bytes += wire_len
        self.air_bits += air_bits(wire_len)

    def to_dict(self, scheduler=None, pacer=None):
        elapsed = max(self._clock() - self.started, 1e-9)
        data = {
            "seconds": round(elapsed, 3),
            "nalus_in": self.nalus_in,
            "packets_sent": self.packets_sent,
            "bytes_sent": self.bytes_sent,
            "goodput_kbps": round(8 * self.bytes_sent / elapsed / 1e3, 1),
            "air_kbps": round(self.air_bits / elapsed / 1e3, 1),
            "parity_sent": self.parity_sent,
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


def make_fec_encoder(k=None, m=None, flush_ms=None):
    """FecEncoder de config (VIDEO_FEC_*), o None si M = 0."""
    m = config.VIDEO_FEC_M if m is None else m
    if not m:
        return None
    k = config.VIDEO_FEC_K if k is None else k
    flush_ms = config.VIDEO_FEC_FLUSH_MS if flush_ms is None else flush_ms
    return FecEncoder(k, m, flush_s=flush_ms / 1000.0)


class SenderPump(threading.Thread):
    """Desencola grupos de paquetes y los envía respetando el pacer.

    Con FEC de paquetes (fec != None) cada datagrama sale envuelto en su cabecera FEC por
    transport.send_bytes, y la paridad sale al cerrarse cada grupo (lleno o por tiempo).
    """

    def __init__(self, scheduler, transport, pacer, stats, stop, fec=None):
        super().__init__(name="video-sender", daemon=True)
        self.scheduler = scheduler
        self.transport = transport
        self.pacer = pacer
        self.stats = stats
        self.stop = stop
        self.fec = fec
        self.error = None
        self._wake = threading.Event()

    def notify(self):
        self._wake.set()

    def _pace(self, nbytes):
        if self.pacer is not None:
            self.pacer.wait(air_bits(nbytes))

    def _send_wire(self, wire, datagram_len=None):
        self._pace(len(wire))
        self.transport.send_bytes(wire)
        if datagram_len is None:
            self.stats.parity(len(wire))
        else:
            self.stats.sent(datagram_len, len(wire))

    def _send(self, packet):
        if self.fec is None:
            self._pace(len(build_datagram(packet)))
            sent = self.transport.send_packet(packet)
            if sent:
                self.stats.sent(sent)
            return
        datagram = build_datagram(packet)
        wires = self.fec.add(datagram)
        self._send_wire(wires[0], len(datagram))
        for wire in wires[1:]:
            self._send_wire(wire)

    def flush_fec(self):
        if self.fec is not None:
            for wire in self.fec.flush():
                self._send_wire(wire)

    def run(self):
        try:
            while not self.stop.is_set():
                group = self.scheduler.dequeue()
                if group is None:
                    if self.fec is not None:
                        for wire in self.fec.poll():
                            self._send_wire(wire)
                    self._wake.wait(0.01)
                    self._wake.clear()
                    continue
                for packet in group:
                    self._send(packet)
            self.flush_fec()
        except Exception as error:  # noqa: BLE001 - se reporta en el hilo principal
            self.error = error
            self.stop.set()


def run_sender(source, transport, *, pacer=None, scheduler=None, packetizer=None,
               stats=None, stop=None, seconds=None, clock=time.monotonic, drain_s=1.0,
               fec=None):
    """Bucle del emisor hasta EOF de la fuente, `seconds` o `stop`. Devuelve TxStats."""
    scheduler = scheduler if scheduler is not None else PacketScheduler()
    packetizer = packetizer if packetizer is not None else Paketizer(
        max_fragment=config.RADIO_DATAGRAM_BYTES - config.REAL_HEADER_SIZE)
    stats = stats if stats is not None else TxStats(clock)
    stop = stop if stop is not None else threading.Event()
    pump = SenderPump(scheduler, transport, pacer, stats, stop, fec=fec)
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
