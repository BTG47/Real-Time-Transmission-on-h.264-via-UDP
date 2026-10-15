"""Prueba de extremo a extremo por ZMQ con la fuente de video sintética.

No toca la radio ni los flowgraphs: ejercita la ruta real
fuente -> packetizer -> scheduler -> ZMQ PUSH -> ZMQ PULL -> datagrama,
que es la primera mitad del enlace y la única que se puede comprobar sin RF.
"""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import zmq
    HAVE_ZMQ = True
except ImportError:
    HAVE_ZMQ = False

from packets.nalu_parser import nalu_type
from packets.packetizer import NALUPacket, Paketizer
from packets.packetScheduler import PacketScheduler
from packets.priority_classifier import Priority, obtain_classification_nalu
from radio import zmq_pdu_transport
from radio.zmq_pdu_receiver import ZMQPduReceiver
from radio.zmq_pdu_transport import ZMQPduTransport, NoPeerError
from synthetic_video_source import SyntheticVideoSource
from radio.framing import deframe
from transport.datagram import parse_datagram


def pump(source, transport, stop):
    """El bucle de capture.py con fuente sintética, acotado por `stop`."""
    packetizer = Paketizer()
    scheduler = PacketScheduler()
    sent = 0
    while not stop.is_set():
        nalus = source.obtain_nalus_from_chunk(source.read_chunk())
        if not nalus:
            continue
        for nalu in nalus:
            nalu_type_n = nalu_type(nalu)
            scheduler.enqueue(packetizer.packetize(
                nalu, nalu_type_n, obtain_classification_nalu(nalu_type_n)))
            if not scheduler.has_packets():
                continue
            packets = scheduler.dequeue()
            if packets is None:
                continue
            for packet in packets:
                transport.send_packet(packet)
                sent += 1
    return sent


@unittest.skipUnless(HAVE_ZMQ, "pyzmq no instalado")
class TestSinteticoPorZMQ(unittest.TestCase):
    PACKET = NALUPacket(1, 7, 0, 1, 1, Priority.CRITICAL, 0, b"abc")

    def test_los_nalus_sinteticos_llegan_intactos(self):
        source = SyntheticVideoSource(frame_payload=256, fps=500.0)
        # Un frame son 4 NALUs (SPS, PPS, IDR, non-IDR). Se separa por start
        # code; lo que queda es el NALU entero con su byte de cabecera, que es
        # exactamente lo que viaja en el campo payload del datagrama.
        frame = source.build_frame(0)
        expected = frame.split(b"\x00\x00\x00\x01")[1:]
        self.assertEqual([len(n) for n in expected], [33, 9, 257, 257])

        # TCP y no inproc: has_peer() consulta ZMQ_EVENTS, que en inproc no
        # refleja al PULL conectado. El transporte real va por TCP.
        endpoint = "tcp://127.0.0.1:5594"
        rx = ZMQPduReceiver(endpoint=endpoint, connect=True, rcvtimeo_ms=1000, unframe=deframe)
        tx = ZMQPduTransport(endpoint=endpoint, bind=True)

        stop = threading.Event()
        result = {}

        def run():
            result["sent"] = pump(source, tx, stop)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()

        received = []
        deadline = time.monotonic() + 3.0
        try:
            while time.monotonic() < deadline and len(received) < len(expected):
                # El RX real quita la cabecera de RF en el flowgraph
                # (correlator + repack_bits); aquí lo hace unframe=deframe.
                datagram = rx.recv_timeout()
                if datagram is not None:
                    header, payload = parse_datagram(datagram)
                    received.append((header.nal_type, payload))
        finally:
            stop.set()
            worker.join(timeout=3.0)
            tx.close()
            rx.close()

        self.assertGreater(result["sent"], 0, "el pump no envió nada")
        self.assertEqual(len(received), len(expected))
        self.assertEqual([t for t, _ in received], [7, 8, 5, 1])
        for (_, payload), original_nalu in zip(received, expected):
            self.assertEqual(payload, original_nalu)

    def test_tx_sin_destino_falla_en_vez_de_colgarse(self):
        # Endpoint tcp sin PULL: el PUSH no tiene con quién hablar.
        # Se baja la espera para no gastar 5 s en cada prueba.
        with mock.patch.object(zmq_pdu_transport, "ZMQ_PEER_WAIT_MS", 200):
            tx = ZMQPduTransport(endpoint="tcp://127.0.0.1:5597", bind=True)
            try:
                with self.assertRaises(NoPeerError) as ctx:
                    tx.send_packet(self.PACKET)
                self.assertIn("nadie está escuchando", str(ctx.exception))
                self.assertIn("5597", str(ctx.exception))
                self.assertIn("run_radio.py --tx", str(ctx.exception))
                self.assertEqual(tx.debug.get("sin_destino"), 1)
            finally:
                tx.close()

    def test_tx_con_destino_no_reporta_sin_destino(self):
        rx = ZMQPduReceiver(endpoint="tcp://127.0.0.1:5598", connect=True,
                            rcvtimeo_ms=1000, unframe=deframe)
        tx = ZMQPduTransport(endpoint="tcp://127.0.0.1:5598", bind=True)
        try:
            tx.send_packet(self.PACKET)
            self.assertIsNotNone(rx.recv_timeout())
            self.assertEqual(tx.debug.get("sin_destino", 0), 0)
            self.assertEqual(tx.debug.get("tramas"), 1)
        finally:
            tx.close()
            rx.close()

    def test_has_peer_es_falso_sin_pull_y_verdadero_con_pull(self):
        tx = ZMQPduTransport(endpoint="tcp://127.0.0.1:5596", bind=True)
        try:
            self.assertFalse(tx.has_peer())
            rx = ZMQPduReceiver(endpoint="tcp://127.0.0.1:5596", connect=True,
                                rcvtimeo_ms=500, unframe=deframe)
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not tx.has_peer():
                    time.sleep(0.05)
                self.assertTrue(tx.has_peer())
            finally:
                rx.close()
        finally:
            tx.close()

    def test_has_peer_es_falso_si_ya_no_hay_socket(self):
        tx = ZMQPduTransport(endpoint="tcp://127.0.0.1:5595", bind=True)
        tx.close()
        self.assertFalse(tx.has_peer())


if __name__ == "__main__":
    unittest.main()
