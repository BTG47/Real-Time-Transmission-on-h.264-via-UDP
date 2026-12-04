"""FEC de paquetes (Cauchy RS en GF(256)) y reordenación por secuencia."""

import itertools
import random
import unittest

from packets.reorder import ReorderBuffer
from transport.packet_fec import (
    FEC_HEADER_NBYTES, FecDecoder, FecEncoder, encode_parity, gf_inv, gf_mul, recover)


def datagrams(k, seed=1, low=20, high=500):
    rng = random.Random(seed)
    return [bytes(rng.randrange(256) for _ in range(rng.randrange(low, high))) for _ in range(k)]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class TestGf256(unittest.TestCase):
    def test_inverso(self):
        for a in range(1, 256):
            self.assertEqual(int(gf_mul(a, gf_inv(a))), 1)

    def test_cero_absorbe(self):
        self.assertEqual(int(gf_mul(0, 77)), 0)


class TestCodigoDeBorrado(unittest.TestCase):
    def test_recupera_cualquier_combinacion_de_m_perdidas(self):
        k, m = 6, 2
        data = datagrams(k)
        parity = encode_parity(data, m)
        rows = {i: d for i, d in enumerate(data)}
        rows.update({k + p: row for p, row in enumerate(parity)})
        for lost in itertools.combinations(range(k + m), m):
            received = {i: v for i, v in rows.items() if i not in lost}
            with self.subTest(perdidos=lost):
                self.assertEqual(recover(k, m, received), dict(enumerate(data)))

    def test_longitudes_distintas_y_vacias(self):
        data = [b"", b"x", b"y" * 300, b"z" * 7]
        parity = encode_parity(data, 2)
        received = {1: data[1], 3: data[3], 4: parity[0], 5: parity[1]}
        self.assertEqual(recover(4, 2, received), dict(enumerate(data)))


class TestEncoderDecoder(unittest.TestCase):
    def roundtrip(self, k, m, n, lose):
        enc = FecEncoder(k, m)
        dec = FecDecoder()
        sent = datagrams(n, seed=n)
        delivered = []
        packets = [p for d in sent for p in enc.add(d)] + enc.flush()
        for number, packet in enumerate(packets):
            if number in lose:
                continue
            delivered += dec.push(packet)
        return sent, delivered, enc, dec

    def test_sin_perdidas_entrega_todo_en_orden(self):
        sent, delivered, enc, dec = self.roundtrip(10, 2, 30, set())
        self.assertEqual(delivered, sent)
        self.assertEqual(enc.parity_packets, 6)
        self.assertEqual(dec.recovered, 0)

    def test_recupera_hasta_m_por_grupo(self):
        # Paquetes en el aire: grupo 0 = 0..9 datos + 10,11 paridad; se pierden 3 y 7.
        sent, delivered, _enc, dec = self.roundtrip(10, 2, 10, {3, 7})
        self.assertEqual(sorted(delivered), sorted(sent))
        self.assertEqual(dec.recovered, 2)

    def test_mas_de_m_perdidas_no_inventa_datos(self):
        sent, delivered, _enc, dec = self.roundtrip(10, 2, 10, {1, 2, 3})
        self.assertEqual(len(delivered), 7)
        self.assertTrue(all(d in sent for d in delivered))

    def test_grupo_corto_por_tiempo(self):
        clock = Clock()
        enc = FecEncoder(10, 2, flush_s=0.1, clock=clock)
        dec = FecDecoder()
        sent = datagrams(3)
        packets = [p for d in sent for p in enc.add(d)]
        self.assertEqual(enc.poll(), [])
        clock.now = 0.2
        parity = enc.poll()
        self.assertEqual(len(parity), 2)
        out = []
        for packet in packets[1:] + parity:          # se pierde el primero
            out += dec.push(packet)
        self.assertEqual(sorted(out), sorted(sent))

    def test_cabecera_de_6_bytes(self):
        enc = FecEncoder(4, 1)
        self.assertEqual(len(enc.add(b"abc")[0]), FEC_HEADER_NBYTES + 3)

    def test_m_cero_es_transparente(self):
        sent, delivered, enc, _dec = self.roundtrip(5, 0, 12, set())
        self.assertEqual(delivered, sent)
        self.assertEqual(enc.parity_packets, 0)

    def test_paquete_basura_se_cuenta(self):
        dec = FecDecoder()
        self.assertEqual(dec.push(b"\x01"), [])
        self.assertEqual(dec.bad, 1)


class TestReorder(unittest.TestCase):
    def test_en_orden_sale_directo(self):
        r = ReorderBuffer(clock=Clock())
        self.assertEqual(r.push(1, "a"), ["a"])
        self.assertEqual(r.push(2, "b"), ["b"])

    def test_retiene_tras_un_hueco_hasta_que_se_llena(self):
        r = ReorderBuffer(clock=Clock())
        r.push(1, "a")
        self.assertEqual(r.push(3, "c"), [])
        self.assertEqual(r.push(2, "b"), ["b", "c"])

    def test_vence_el_plazo_y_salta_el_hueco(self):
        clock = Clock()
        r = ReorderBuffer(deadline_s=0.15, clock=clock)
        r.push(1, "a")
        r.push(3, "c")
        clock.now = 0.2
        self.assertEqual(r.poll(), ["c"])
        self.assertEqual(r.skipped, 1)
        self.assertEqual(r.push(2, "b"), [])      # llegó tarde
        self.assertEqual(r.late, 1)


if __name__ == "__main__":
    unittest.main()
