import unittest
from unittest import mock
from packets.reassembler import Reassembler
from packets.priority_classifier import Priority
from radio.config_radio import RADIO_DEBUG_ENV
from radio.debug_log import DebugReporter
from radio.pmt_codec import encode_u8vector_pdu
from transport.datagram import build_datagram
from packets.packetizer import NALUPacket
from radio import zmq_pdu_receiver
from radio.zmq_pdu_receiver import ZMQPduReceiver, run_recv_loop

class FakePuller:
    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False
    def recv(self):
        if self.frames:
            return self.frames.pop(0)
        raise zmq_pdu_receiver.TIMEOUT_EXCEPTION()
    def close(self, linger=0):
        self.closed = True

def datagram(payload, index=0, count=1, nalu_id=10, seq=1):
    return build_datagram(NALUPacket(packet_sequence=seq, nalu_id=nalu_id,
                                     fragment_index=index, fragment_count=count,
                                     nal_type=1, priority=Priority.NORMAL,
                                     timestamp_ns=0, payload=payload))

class TestZMQPduReceiver(unittest.TestCase):
    def test_recv_timeout_devuelve_datagrama(self):
        rx = ZMQPduReceiver(socket=FakePuller([encode_u8vector_pdu(datagram(b"abc"))]), context=mock.MagicMock())
        self.assertEqual(rx.recv_timeout(), datagram(b"abc"))

    def test_recv_timeout_timeout_devuelve_none(self):
        rx = ZMQPduReceiver(socket=FakePuller([]), context=mock.MagicMock())
        self.assertIsNone(rx.recv_timeout())

    def test_run_recv_loop_reensambla(self):
        frames = [encode_u8vector_pdu(datagram(b"AAA", index=0, count=2)),
                  encode_u8vector_pdu(datagram(b"BBB", index=1, count=2))]
        rx = ZMQPduReceiver(socket=FakePuller(frames), context=mock.MagicMock())
        out = []
        def on_nalu(n):
            out.append(n)
        def on_timeout():
            return True
        run_recv_loop(rx, Reassembler(), on_nalu, on_timeout)
        self.assertEqual(out, [b"AAABBB"])

    def test_close(self):
        fake = FakePuller([])
        rx = ZMQPduReceiver(socket=fake, context=mock.MagicMock())
        rx.close()
        self.assertTrue(fake.closed)

class TestZMQPduReceiverRuido(unittest.TestCase):
    """Con RF hay tramas que no son PDUs. Antes tumbaban el proceso con un
    PmtDecodeError; ahora se cuentan y se descartan."""

    def receiver(self, frames, environ=None):
        return ZMQPduReceiver(socket=FakePuller(frames), context=mock.MagicMock(),
                              reporter=DebugReporter("RX", environ=environ or {}))

    def test_ignora_trama_que_no_es_pmt_y_sigue(self):
        rx = self.receiver([b"\xde\xad\xbe\xef",
                            encode_u8vector_pdu(datagram(b"ok"))])
        self.assertEqual(rx.recv_timeout(), datagram(b"ok"))
        self.assertEqual(rx.debug.get("no_pmt"), 1)
        self.assertEqual(rx.debug.get("validas"), 1)
        self.assertEqual(rx.debug.get("tramas"), 2)

    def test_trunco_tambien_se_cuenta_como_ruido(self):
        rx = self.receiver([encode_u8vector_pdu(datagram(b"abc"))[:6]])
        self.assertIsNone(rx.recv_timeout())
        self.assertEqual(rx.debug.get("no_pmt"), 1)

    def test_ruido_no_mata_al_bucle(self):
        frames = [b"\x00"] * 3 + [encode_u8vector_pdu(datagram(b"AAA", index=0, count=2)),
                                  encode_u8vector_pdu(datagram(b"BBB", index=1, count=2))]
        rx = self.receiver(frames)
        out = []
        run_recv_loop(rx, Reassembler(), out.append, lambda: True)
        self.assertEqual(out, [b"AAABBB"])
        self.assertEqual(rx.debug.get("no_pmt"), 3)

    def test_volcado_del_ruido(self):
        import io
        out = io.StringIO()
        rx = ZMQPduReceiver(socket=FakePuller([b"\xde\xad\xbe\xef"]),
                            context=mock.MagicMock(),
                            reporter=DebugReporter("RX", environ={RADIO_DEBUG_ENV: "1"},
                                                   out=out))
        self.assertIsNone(rx.recv_timeout())
        text = out.getvalue()
        self.assertIn("no_pmt", text)
        self.assertIn("de ad be ef", text)

    def test_timeout_suma_contador(self):
        rx = self.receiver([])
        self.assertIsNone(rx.recv_timeout())
        self.assertEqual(rx.debug.get("timeouts"), 1)

if __name__ == "__main__":
    unittest.main()