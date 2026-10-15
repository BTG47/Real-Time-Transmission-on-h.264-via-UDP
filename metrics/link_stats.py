"""Estadísticas del receptor de vídeo por radio (estación B).

Todo sale de lo que llega por el aire, sin el emisor: la secuencia global de 32 bits de
VideoHeader da las tramas perdidas (huecos), el CRC/FEC da las corruptas, y el timestamp de
pared del emisor da la latencia (exacta con las dos estaciones en la misma máquina; con dos
máquinas, tan buena como su sincronización NTP).
"""

import time

LATENCY_SAMPLES = 20000


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q / 100 * (len(ordered) - 1))))
    return ordered[index]


class RxStats:
    def __init__(self, clock=time.monotonic, wall_ns=time.time_ns):
        self._clock = clock
        self._wall_ns = wall_ns
        self.started = clock()
        self.first_packet_at = None
        self.last_packet_at = None
        self.packets = 0
        self.bytes = 0
        self.bad_datagrams = 0
        self.duplicates = 0
        self.out_of_order = 0
        self.first_seq = None
        self.max_seq = None
        self._seen = set()
        self.nalus = 0
        self.nal_types = {}
        self.latencies_ms = []

    def packet(self, header, payload_len):
        now = self._clock()
        if self.first_packet_at is None:
            self.first_packet_at = now
        self.last_packet_at = now
        seq = header.packet_sequence
        if seq in self._seen:
            self.duplicates += 1
            return False
        self._seen.add(seq)
        self.packets += 1
        self.bytes += payload_len
        if self.first_seq is None:
            self.first_seq = self.max_seq = seq
        elif seq < self.max_seq:
            self.out_of_order += 1
            self.first_seq = min(self.first_seq, seq)
        else:
            self.max_seq = seq
        if header.timestamp_ns:
            latency = (self._wall_ns() - header.timestamp_ns) / 1e6
            if len(self.latencies_ms) < LATENCY_SAMPLES:
                self.latencies_ms.append(latency)
        return True

    def bad_datagram(self):
        self.bad_datagrams += 1

    def nalu(self, nal_type):
        self.nalus += 1
        self.nal_types[nal_type] = self.nal_types.get(nal_type, 0) + 1

    @property
    def expected(self):
        if self.first_seq is None:
            return 0
        return self.max_seq - self.first_seq + 1

    @property
    def lost(self):
        return max(self.expected - self.packets, 0)

    def to_dict(self, link=None, reassembler=None):
        # Del primer al último paquete: el silencio antes y después no cuenta para el goodput.
        if self.first_packet_at is not None and self.last_packet_at > self.first_packet_at:
            elapsed = self.last_packet_at - self.first_packet_at
        else:
            elapsed = max(self._clock() - self.started, 1e-9)
        expected = self.expected
        data = {
            "seconds": round(elapsed, 3),
            "packets": self.packets,
            "expected": expected,
            "lost": self.lost,
            "per_pct": round(100 * self.lost / expected, 2) if expected else None,
            "duplicates": self.duplicates,
            "out_of_order": self.out_of_order,
            "bad_datagrams": self.bad_datagrams,
            "nalus": self.nalus,
            "goodput_kbps": round(8 * self.bytes / elapsed / 1e3, 1),
            "latency_ms_p50": _round(percentile(self.latencies_ms, 50)),
            "latency_ms_p95": _round(percentile(self.latencies_ms, 95)),
            "nal_types": {str(k): v for k, v in sorted(self.nal_types.items())},
        }
        if reassembler is not None:
            data["nalus_evicted"] = reassembler.evicted
        for key, value in (link or {}).items():
            data[key] = value
        if link and "fec_data" in link and expected:
            # Lo que se perdió en el aire antes de reconstruir con la paridad.
            data["air_lost"] = max(expected - link["fec_data"], 0)
            data["air_per_pct"] = round(100 * data["air_lost"] / expected, 2)
        return data

    def summary(self, link=None, reassembler=None):
        d = self.to_dict(link, reassembler)
        return ("RESUMEN_VIDEO_RX " + " ".join(
            f"{k}={v}" for k, v in d.items() if not isinstance(v, dict)))


def _round(value):
    return None if value is None else round(value, 1)
