"""Emisor de vídeo: pacer, comando de ffmpeg/x264 y bombeo con prioridad."""

import threading
import unittest
from unittest import mock

import config
from ffmpeg_video_source import ffmpeg_command, x264_args
from packets.packetScheduler import PacketScheduler
from packets.packetizer import Paketizer
from synthetic_video_source import SyntheticVideoSource
from transport.pacer import Pacer
from video_sender import air_bits, run_sender
from radio.framing import build_frame
from transport.datagram import build_datagram


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class TestPacer(unittest.TestCase):
    def test_la_rafaga_inicial_no_espera(self):
        clock = FakeClock()
        pacer = Pacer(1e6, burst_bits=10_000, clock=clock, sleep=clock.sleep)
        self.assertEqual(pacer.wait(8_000), 0.0)
        self.assertEqual(clock.slept, [])

    def test_limita_al_ritmo_pedido(self):
        clock = FakeClock()
        pacer = Pacer(1e6, burst_bits=10_000, clock=clock, sleep=clock.sleep)
        for _ in range(101):
            pacer.wait(10_000)
        # 101 tramas de 10 kbit a 1 Mbit/s: la primera sale de la ráfaga, el resto a 10 ms.
        self.assertAlmostEqual(clock.now, 1.0, places=6)
        self.assertEqual(pacer.bits, 1_010_000)

    def test_trama_mayor_que_la_rafaga_tambien_pasa(self):
        clock = FakeClock()
        pacer = Pacer(1e6, burst_bits=1_000, clock=clock, sleep=clock.sleep)
        pacer.wait(5_000)
        pacer.wait(5_000)
        self.assertGreater(clock.now, 0)

    def test_tasa_invalida(self):
        with self.assertRaises(ValueError):
            Pacer(0)


class TestAirBits(unittest.TestCase):
    def test_cuenta_el_framing_de_radio(self):
        for size in (30, 500):
            with self.subTest(tamano=size):
                self.assertEqual(air_bits(size), 8 * len(build_frame(b"x" * size)))


class TestComandoFfmpeg(unittest.TestCase):
    def test_x264_para_un_enlace_sin_retorno(self):
        args = x264_args(bitrate_kbps=300, fps=15, keyint=30, slice_max_size=476)
        params = args[args.index("-x264-params") + 1]
        for item in ("slice-max-size=476", "intra-refresh=1", "keyint=30", "repeat-headers=1",
                     "aud=1"):
            self.assertIn(item, params)
        self.assertEqual(args[args.index("-b:v") + 1], "300k")
        self.assertEqual(args[args.index("-maxrate") + 1], "300k")
        self.assertIn("zerolatency", args)
        self.assertEqual(args[args.index("-profile:v") + 1], "baseline")

    def test_slice_cabe_en_un_datagrama_de_radio(self):
        args = x264_args()
        params = args[args.index("-x264-params") + 1]
        expected = config.RADIO_DATAGRAM_BYTES - config.REAL_HEADER_SIZE
        self.assertIn(f"slice-max-size={expected}", params)

    def test_lavfi_es_a_ritmo_real_y_sale_por_stdout(self):
        cmd = ffmpeg_command("lavfi", width=320, height=240, fps=15, duration=5)
        self.assertIn("-re", cmd)
        self.assertIn("testsrc2=size=320x240:rate=15", " ".join(cmd))
        self.assertEqual(cmd[-3:], ["-f", "h264", "pipe:1"])
        self.assertEqual(cmd[cmd.index("-t") + 1], "5")

    def test_camara_usa_v4l2(self):
        cmd = ffmpeg_command("camera")
        self.assertIn("v4l2", cmd)
        self.assertIn(config.VIDEO_CAMERA_DEVICE, cmd)
        self.assertNotIn("-re", cmd)

    def test_fuente_desconocida(self):
        with self.assertRaises(ValueError):
            ffmpeg_command("rtsp")


class RecordingTransport:
    def __init__(self):
        self.packets = []
        self.lock = threading.Lock()

    def send_packet(self, packet):
        with self.lock:
            self.packets.append(packet)
        return len(build_datagram(packet))


class TestRunSender(unittest.TestCase):
    def test_envia_todos_los_nalus_de_la_fuente(self):
        source = SyntheticVideoSource(frame_payload=300, fps=1000.0)
        frames = 5
        chunks = [source.build_frame(i) for i in range(frames)] + [b"\x00\x00\x00\x01\x09\xf0"]

        class ListSource:
            def __init__(self):
                self.parser = SyntheticVideoSource(frame_payload=1)

            def read_chunk(self):
                return chunks.pop(0) if chunks else None

            def obtain_nalus_from_chunk(self, chunk):
                return self.parser.obtain_nalus_from_chunk(chunk)

        transport = RecordingTransport()
        stats = run_sender(ListSource(), transport, pacer=None,
                           packetizer=Paketizer(max_fragment=476), drain_s=2.0)
        self.assertEqual(stats.nalus_in, 4 * frames)
        self.assertEqual(stats.packets_sent, len(transport.packets))
        self.assertTrue(all(len(p.payload) <= 476 for p in transport.packets))
        self.assertEqual(stats.scheduler.dropped_count(), 0)

    def test_un_error_del_transporte_llega_al_hilo_principal(self):
        class Broken:
            def send_packet(self, packet):
                raise RuntimeError("cola llena")

        source = SyntheticVideoSource(frame_payload=10, fps=1000.0)
        with self.assertRaises(RuntimeError):
            run_sender(source, Broken(), pacer=None, seconds=1.0, drain_s=0.2)


if __name__ == "__main__":
    unittest.main()
