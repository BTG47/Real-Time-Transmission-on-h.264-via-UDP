"""Receptor de vídeo: estadísticas del enlace, reensamblado acotado y bucle sin fin."""

import io
import threading
import unittest

from metrics.link_stats import RxStats, percentile
from packets.priority_classifier import Priority
from packets.reassembler import Reassembler
from transport.datagram import build_datagram
from packets.packetizer import NALUPacket
from transport.video_header import VideoHeader
from video_receiver import run_receiver


def hdr(seq, nalu_id=1, index=0, count=1, size=3, ts=0):
    return VideoHeader(seq, nalu_id, index, count, 1, Priority.NORMAL, ts, size)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class TestRxStats(unittest.TestCase):
    def test_huecos_de_secuencia_son_perdidas(self):
        stats = RxStats(clock=Clock(), wall_ns=lambda: 0)
        for seq in (10, 11, 13, 14, 17):
            stats.packet(hdr(seq), 3)
        self.assertEqual(stats.expected, 8)
        self.assertEqual(stats.lost, 3)
        self.assertEqual(stats.to_dict()["per_pct"], 37.5)

    def test_duplicados_no_cuentan_dos_veces(self):
        stats = RxStats(clock=Clock(), wall_ns=lambda: 0)
        self.assertTrue(stats.packet(hdr(1), 3))
        self.assertFalse(stats.packet(hdr(1), 3))
        self.assertEqual((stats.packets, stats.duplicates), (1, 1))

    def test_secuencia_de_32_bits_sin_vuelta_de_8(self):
        stats = RxStats(clock=Clock(), wall_ns=lambda: 0)
        for seq in range(250, 262):
            stats.packet(hdr(seq), 3)
        self.assertEqual(stats.lost, 0)

    def test_latencia_con_reloj_de_pared(self):
        stats = RxStats(clock=Clock(), wall_ns=lambda: 1_050_000_000)
        stats.packet(hdr(1, ts=1_000_000_000), 3)
        self.assertEqual(stats.to_dict()["latency_ms_p50"], 50.0)

    def test_contadores_del_enlace_en_el_resumen(self):
        stats = RxStats(clock=Clock(), wall_ns=lambda: 0)
        line = stats.summary({"crc_fail": 2, "fec_fail": 1})
        self.assertTrue(line.startswith("RESUMEN_VIDEO_RX "))
        self.assertIn("crc_fail=2", line)

    def test_percentil(self):
        self.assertEqual(percentile([3, 1, 2], 50), 2)
        self.assertIsNone(percentile([], 50))


class TestReassemblerAcotado(unittest.TestCase):
    def test_nalu_de_un_fragmento_sale_directo(self):
        r = Reassembler()
        self.assertEqual(r.feed(hdr(1, nalu_id=5, size=3), b"abc"), b"abc")
        self.assertEqual(r.pending_count, 0)

    def test_descarta_incompletos_viejos(self):
        clock = Clock()
        r = Reassembler(max_age_s=2.0, clock=clock)
        r.feed(hdr(1, nalu_id=1, index=0, count=2), b"aaa")
        clock.now = 3.0
        r.feed(hdr(2, nalu_id=2, index=0, count=2), b"bbb")
        self.assertEqual(r.evicted, 1)
        self.assertEqual(list(r.pending_nalus), [2])

    def test_descarta_el_mas_viejo_si_hay_demasiados(self):
        clock = Clock()
        r = Reassembler(max_pending=3, clock=clock)
        for nalu_id in range(5):
            clock.now = nalu_id * 0.1
            r.feed(hdr(nalu_id, nalu_id=nalu_id, index=0, count=2), b"xxx")
        self.assertEqual(r.pending_count, 3)
        self.assertEqual(r.evicted, 2)
        self.assertNotIn(0, r.pending_nalus)


class FakeRx:
    """recv_timeout como ZMQPduReceiver: None en silencio, datagramas cuando hay."""

    def __init__(self, items, stop, clock):
        self.items = list(items)
        self.stop = stop
        self.clock = clock

        class Debug:
            def get(self, key, default=0):
                return default
        self.debug = Debug()

    def recv_timeout(self):
        self.clock.now += 0.5
        if self.items:
            return self.items.pop(0)
        self.stop.set()
        return None


class Sink:
    def __init__(self):
        self.nalus = []

    def write(self, nalu):
        self.nalus.append(nalu)


def datagram(seq, nalu_id, payload, index=0, count=1):
    return build_datagram(NALUPacket(seq, nalu_id, index, count, 1, Priority.NORMAL, 0, payload))


class TestRunReceiver(unittest.TestCase):
    def test_el_silencio_no_cierra_el_receptor(self):
        clock = Clock()
        stop = threading.Event()
        items = [None, None, None, datagram(1, 1, b"\x65abc"), None, datagram(2, 2, b"\x41def")]
        rx = FakeRx(items, stop, clock)
        sink = Sink()
        stats, _ = run_receiver(rx, sink, stop=stop, clock=clock, out=io.StringIO())
        self.assertEqual(sink.nalus, [b"\x65abc", b"\x41def"])
        self.assertEqual(stats.nalus, 2)

    def test_datagrama_corto_se_cuenta_y_no_tumba(self):
        clock = Clock()
        stop = threading.Event()
        rx = FakeRx([b"\x01\x02", datagram(1, 1, b"\x41x")], stop, clock)
        stats, _ = run_receiver(rx, Sink(), stop=stop, clock=clock, out=io.StringIO())
        self.assertEqual(stats.bad_datagrams, 1)
        self.assertEqual(stats.packets, 1)

    def test_respeta_la_duracion(self):
        clock = Clock()
        stop = threading.Event()
        rx = FakeRx([None] * 100, threading.Event(), clock)
        run_receiver(rx, Sink(), stop=stop, seconds=5, clock=clock, out=io.StringIO())
        self.assertLessEqual(clock.now, 6.0)




class TestGoodput(unittest.TestCase):
    def test_goodput_entre_el_primer_y_el_ultimo_paquete(self):
        clock = Clock()
        stats = RxStats(clock=clock, wall_ns=lambda: 0)
        clock.now = 10.0
        stats.packet(hdr(1, size=1000), 1000)
        clock.now = 11.0
        stats.packet(hdr(2, size=1000), 1000)
        clock.now = 60.0                          # silencio después: no cuenta
        self.assertEqual(stats.to_dict()["goodput_kbps"], 16.0)


if __name__ == "__main__":
    unittest.main()
