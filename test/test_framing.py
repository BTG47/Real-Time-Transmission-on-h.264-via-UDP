"""El header de la trama tiene que ser exactamente el que el RX sabe deshacer.

El RX no cambia: sigue correlacionando con el access code por defecto de GNU
Radio y leyendo dos campos de 16 bits con la longitud. Como el
protocol_formatter_bb se comía el payload (ver radio/framing.py), el header
passa a armarse aquí, y eso convierte a este módulo en el punto donde el enlace
se puede romper sin que nadie lo note hasta que no llega vídeo.
"""

import unittest

from radio.framing import (
    ACCESS_CODE_NBYTES,
    DEFAULT_ACCESS_CODE_BITS,
    HEADER_NBYTES,
    MAX_PAYLOAD,
    TAIL_PAD_BYTE,
    TAIL_PAD_BYTES,
    FramingError,
    access_code_bytes,
    build_frame,
    frame_overhead,
    strip_frame_header,
)


class TestAccessCode(unittest.TestCase):
    def test_longitud_de_64_bits(self):
        self.assertEqual(len(DEFAULT_ACCESS_CODE_BITS), 64)

    def test_solo_binario(self):
        self.assertTrue(set(DEFAULT_ACCESS_CODE_BITS) <= {"0", "1"})

    def test_conversion_a_bytes(self):
        self.assertEqual(access_code_bytes(), bytes.fromhex("acdda4e2f28c20fc"))

    def test_8_bytes_para_64_bits(self):
        self.assertEqual(len(access_code_bytes()), ACCESS_CODE_NBYTES)
        self.assertEqual(ACCESS_CODE_NBYTES, 8)

    def test_rechaza_longitud_no_multiplo_de_8(self):
        with self.assertRaises(FramingError):
            access_code_bytes("101")

    def test_rechaza_caracteres_no_binarios(self):
        with self.assertRaises(FramingError):
            access_code_bytes("1010110x" + "0" * 56)


class TestHeader(unittest.TestCase):
    """Layout: access code + uint16(longitud) + uint16(longitud) + payload.

    Los dos campos de longitud no son un descuido: header_format_default escribe
    nbytes_in dos veces seguidas, así que el RX cuenta con ese tamaño.
    """

    def test_tamano_del_header(self):
        self.assertEqual(HEADER_NBYTES, 12)
        self.assertEqual(HEADER_NBYTES, ACCESS_CODE_NBYTES + 4)

    def test_overhead_es_header_mas_relleno_de_cola(self):
        self.assertEqual(frame_overhead(), HEADER_NBYTES + TAIL_PAD_BYTES)

    def test_el_header_empieza_con_el_access_code(self):
        frame = build_frame(b"hola")
        self.assertTrue(frame.startswith(access_code_bytes()))

    def test_longitud_16_bits_big_endian_repetida(self):
        payload = b"hola-mundo"
        frame = build_frame(payload)
        expected = len(payload).to_bytes(2, "big") * 2
        self.assertEqual(frame[8:12], expected)

    def test_longitud_declarada_igual_a_la_real(self):
        for size in (0, 1, 12, 13, 1400, MAX_PAYLOAD):
            with self.subTest(tamano=size):
                frame = build_frame(b"\xaa" * size)
                # El primer campo de 16 bits es la longitud; el segundo se
                # comprueba aparte en test_los_dos_campos_de_longitud_coinciden.
                declared = int.from_bytes(frame[8:10], "big")
                self.assertEqual(declared, size)

    def test_los_dos_campos_de_longitud_coinciden(self):
        frame = build_frame(b"x" * 300)
        self.assertEqual(frame[8:10], frame[10:12])

    def test_el_payload_viene_al_final_sin_tocar(self):
        payload = bytes(range(256))
        frame = build_frame(payload)
        self.assertEqual(frame[HEADER_NBYTES:HEADER_NBYTES + len(payload)], payload)

    def test_payload_vacio(self):
        frame = build_frame(b"")
        self.assertEqual(len(frame), HEADER_NBYTES + TAIL_PAD_BYTES)
        self.assertEqual(frame[8:12], b"\x00\x00\x00\x00")

    def test_payload_de_un_byte(self):
        frame = build_frame(b"\x42")
        self.assertEqual(frame[HEADER_NBYTES:HEADER_NBYTES + 1], b"\x42")

    def test_payload_maximo(self):
        frame = build_frame(b"\x00" * MAX_PAYLOAD)
        self.assertEqual(len(frame), HEADER_NBYTES + MAX_PAYLOAD + TAIL_PAD_BYTES)

    def test_payload_que_no_cabe(self):
        with self.assertRaises(FramingError):
            build_frame(b"\x00" * (MAX_PAYLOAD + 1))

    def test_es_una_trama_por_payload(self):
        # El RX recorta por el campo de longitud, así que un payload no puede
        # contenerse en dos tramas ni apretarse en una.
        self.assertEqual(build_frame(b"abc"), access_code_bytes()
                         + b"\x00\x03\x00\x03" + b"abc"
                         + bytes([TAIL_PAD_BYTE]) * TAIL_PAD_BYTES)

    def test_el_relleno_de_cola_va_despues_del_payload_y_se_puede_quitar(self):
        # Sin relleno la trama es header + payload; con relleno el RX lo ignora
        # porque el header declara la longitud real.
        self.assertGreaterEqual(TAIL_PAD_BYTES, 1)
        self.assertEqual(build_frame(b"abc", tail_pad=0),
                         access_code_bytes() + b"\x00\x03\x00\x03" + b"abc")
        self.assertEqual(strip_frame_header(build_frame(b"abc")), b"abc")


class TestCompatibleConElHeaderDeGnuRadio(unittest.TestCase):
    """El layout tiene que coincidir con el de header_format_default.

    header_format_default::format hace:
        header.add_field64(d_access_code, d_access_code_len);
        header.add_field16((uint16_t)(nbytes_in));
        header.add_field16((uint16_t)(nbytes_in));
    """

    def test_access_code_en_bits(self):
        self.assertEqual(access_code_bytes(),
                         int(DEFAULT_ACCESS_CODE_BITS, 2).to_bytes(8, "big"))

    def test_orden_de_los_campos(self):
        payload = b"\x07\x08"          # 2 bytes: longitud 2
        frame = build_frame(payload)
        self.assertEqual(frame[:8], access_code_bytes())
        self.assertEqual(frame[8:10], b"\x00\x02")
        self.assertEqual(frame[10:12], b"\x00\x02")
        self.assertEqual(frame[12:12 + len(payload)], payload)

    def test_el_header_de_gnu_radio_tambien_dos_campos(self):
        # Si esto cambia, el RX generated se queda sin longitudes que leer.
        self.assertEqual(HEADER_NBYTES, len(access_code_bytes()) + 2 + 2)


if __name__ == "__main__":
    unittest.main()
