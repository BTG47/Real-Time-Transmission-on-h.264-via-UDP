"""Vídeo H.264 real (patrón lavfi de ffmpeg) de punta a punta, sin radio.

1. Emisor -> ZMQ -> receptor: la misma ruta que en el aire salvo el flowgraph (la trama se
   deshace con radio.framing.deframe, como lo haría el correlator del RX).
2. Por la cadena de GNU Radio (TX continuo + canal tipo HackRF + RX) en un subproceso:
   el vídeo reensamblado se decodifica entero.
"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAS_GNURADIO = (importlib.util.find_spec("gnuradio") is not None
                and importlib.util.find_spec("scipy") is not None)
HAS_ZMQ = importlib.util.find_spec("zmq") is not None


def has_x264():
    if not HAS_FFMPEG:
        return False
    from ffmpeg_video_source import has_libx264
    return has_libx264()


def encode_lavfi(seconds):
    """H.264 con los ajustes del enlace de radio, sin ritmo real (para la prueba)."""
    from ffmpeg_video_source import ffmpeg_command
    cmd = [c for c in ffmpeg_command("lavfi", duration=seconds) if c != "-re"]
    return subprocess.run(cmd, capture_output=True, check=True, timeout=120).stdout


def count_frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                          "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    return int(out) if out.isdigit() else 0


class ChunkSource:
    """Fuente que entrega un H.264 ya codificado en trozos, como el stdout de ffmpeg."""

    def __init__(self, data, chunk=4096):
        from synthetic_video_source import SyntheticVideoSource
        self.data = data + b"\x00\x00\x00\x01\x09\xf0"     # AUD final: suelta el último NALU
        self.chunk = chunk
        self.parser = SyntheticVideoSource(frame_payload=1)

    def read_chunk(self):
        if not self.data:
            return None
        piece, self.data = self.data[:self.chunk], self.data[self.chunk:]
        return piece

    def obtain_nalus_from_chunk(self, chunk):
        return self.parser.obtain_nalus_from_chunk(chunk)


@unittest.skipUnless(has_x264() and HAS_ZMQ, "hace falta ffmpeg con libx264 y pyzmq")
class TestVideoPorZmq(unittest.TestCase):
    def test_los_nalus_llegan_identicos_y_el_video_decodifica(self):
        from packets.nalu_parser import extract_nalus
        from radio.framing import deframe
        from radio.zmq_pdu_receiver import ZMQPduReceiver
        from radio.zmq_pdu_transport import ZMQPduTransport
        from packets.packetScheduler import PacketScheduler
        from transport.pacer import Pacer
        from video_receiver import run_receiver, VideoSink
        from video_sender import run_sender

        h264 = encode_lavfi(2)
        sent_nalus = extract_nalus(h264)
        endpoint = "tcp://127.0.0.1:5591"
        rx = ZMQPduReceiver(endpoint=endpoint, connect=True, rcvtimeo_ms=200, unframe=deframe)
        tx = ZMQPduTransport(endpoint=endpoint, bind=True)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "received.h264"
            sink = VideoSink(out)
            stop = threading.Event()
            result = {}

            def receive():
                result["stats"] = run_receiver(rx, sink, stop=stop, seconds=30,
                                               out=open("/dev/null", "w"))

            worker = threading.Thread(target=receive, daemon=True)
            worker.start()
            try:
                # La fuente entrega 2 s de vídeo de golpe (no a ritmo real): sin una cola
                # grande el scheduler descartaría lo más viejo, que es su trabajo.
                scheduler = PacketScheduler(max_entries=10_000, max_age_ms=60_000)
                tx_stats = run_sender(ChunkSource(h264), tx, pacer=Pacer(4e6),
                                      scheduler=scheduler, drain_s=3.0)
                self.assertEqual(scheduler.dropped_count(), 0)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and result.get("stats") is None:
                    if worker.is_alive() and rx.debug.get("validas", 0) >= tx_stats.packets_sent:
                        break
                    time.sleep(0.05)
            finally:
                stop.set()
                worker.join(timeout=5)
                sink.close()
                tx.close()
                rx.close()
            received = extract_nalus(out.read_bytes())
            # Mismos NALUs, byte a byte. El orden puede cambiar: el PacketScheduler despacha
            # por prioridad (SPS/PPS > IDR > P > SEI), así que un SEI sale tras los slices.
            self.assertEqual(sorted(received), sorted(sent_nalus))
            self.assertEqual(count_frames(out), 30)


class DropEveryN:
    """Transporte que pierde un paquete de cada `n` en el aire (como una ráfaga de interferencia)."""

    def __init__(self, inner, n):
        self.inner = inner
        self.n = n
        self.count = 0
        self.dropped = 0
        self.dropped_data = 0

    def send_bytes(self, data):
        self.count += 1
        if self.count % self.n == 0:
            self.dropped += 1
            # Cabecera FEC: k = 0 en los de datos (la paridad lleva el tamaño del grupo).
            if data[3] == 0:
                self.dropped_data += 1
            return len(data)
        return self.inner.send_bytes(data)

    def send_packet(self, packet):
        return self.inner.send_packet(packet)


@unittest.skipUnless(has_x264() and HAS_ZMQ, "hace falta ffmpeg con libx264 y pyzmq")
class TestVideoConFecDePaquetes(unittest.TestCase):
    def test_reconstruye_los_paquetes_perdidos_y_el_video_decodifica_entero(self):
        from packets.nalu_parser import extract_nalus
        from packets.packetScheduler import PacketScheduler
        from packets.reorder import ReorderBuffer
        from radio.framing import deframe
        from radio.zmq_pdu_receiver import ZMQPduReceiver
        from radio.zmq_pdu_transport import ZMQPduTransport
        from transport.packet_fec import FecDecoder, FecEncoder
        from transport.pacer import Pacer
        from video_receiver import run_receiver, VideoSink
        from video_sender import run_sender

        h264 = encode_lavfi(2)
        sent_nalus = extract_nalus(h264)
        endpoint = "tcp://127.0.0.1:5590"
        rx = ZMQPduReceiver(endpoint=endpoint, connect=True, rcvtimeo_ms=200, unframe=deframe)
        tx = DropEveryN(ZMQPduTransport(endpoint=endpoint, bind=True), 7)
        fec_rx = FecDecoder()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "received.h264"
            sink = VideoSink(out)
            stop = threading.Event()
            result = {}

            def receive():
                result["stats"] = run_receiver(rx, sink, stop=stop, seconds=30,
                                               out=open("/dev/null", "w"), fec=fec_rx,
                                               reorder=ReorderBuffer(0.5))

            worker = threading.Thread(target=receive, daemon=True)
            worker.start()
            try:
                scheduler = PacketScheduler(max_entries=10_000, max_age_ms=60_000)
                run_sender(ChunkSource(h264), tx, pacer=Pacer(4e6), scheduler=scheduler,
                           drain_s=3.0, fec=FecEncoder(10, 2))
                time.sleep(1.5)
            finally:
                stop.set()
                worker.join(timeout=5)
                sink.close()
                tx.inner.close()
                rx.close()
            self.assertGreater(tx.dropped, 20)
            self.assertEqual(fec_rx.recovered, tx.dropped_data)
            self.assertEqual(fec_rx.unrecoverable, 0)
            received = extract_nalus(out.read_bytes())
            # Todo llega salvo, como mucho, el primer AUD (NAL 9): el scheduler despacha
            # SPS/PPS antes que él y el reordenador del RX empieza por el primero que ve.
            missing = Counter(sent_nalus) - Counter(received)
            self.assertLessEqual(sum(missing.values()), 1)
            self.assertTrue(all(n[0] & 0x1F == 9 for n in missing))
            self.assertFalse(Counter(received) - Counter(sent_nalus))
            self.assertEqual(count_frames(out), 30)


@unittest.skipUnless(has_x264() and HAS_GNURADIO, "hace falta ffmpeg con libx264 y GNU Radio")
class TestVideoPorElCanalSimulado(unittest.TestCase):
    def run_link(self, snr):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "in.h264", Path(tmp) / "out.h264"
            src.write_bytes(encode_lavfi(2))
            result = subprocess.run(
                [sys.executable, "-m", "radio.continuous_check", "video", str(src), str(dst),
                 "--channel", "hackrf", "--snr", str(snr)],
                cwd=ROOT, capture_output=True, text=True, timeout=600)
            report = json.loads(result.stdout.strip().splitlines()[-1])
            return report, count_frames(dst)

    def test_con_el_snr_medido_el_video_llega_entero(self):
        # Medido el 2026-10-14: 23-31 dB con amp ON a 1,2 m (doc 14). 20 dB deja margen.
        report, frames = self.run_link(20)
        self.assertEqual(report["slices_lost"], 0)
        self.assertEqual(report["nalus_exact"], report["nalus_sent"])
        self.assertEqual(frames, 30)


if __name__ == "__main__":
    unittest.main()
