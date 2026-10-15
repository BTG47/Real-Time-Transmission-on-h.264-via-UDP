"""El header de la trama tiene que ser exactamente el que el RX sabe deshacer.

El RX no cambia: sigue correlacionando con el access code por defecto de GNU
Radio y leyendo dos campos de 16 bits con la longitud. Como el
protocol_formatter_bb se comía el payload (ver radio/framing.py), el header
passa a armarse aquí, y eso convierte a este módulo en el punto donde el enlace
se puede romper sin que nadie lo note hasta que no llega vídeo.
"""

import struct
import unittest
import zlib

from radio.framing import (
    ACCESS_CODE_NBYTES,
    CRC_NBYTES,
    DEFAULT_ACCESS_CODE_BITS,
    HEADER_NBYTES,
    MAX_PAYLOAD,
    PREAMBLE_BYTE,
    PREAMBLE_NBYTES,
    TAIL_PAD_BYTE,
    TAIL_PAD_BYTES,
    RS_BLOCK,
    CrcError,
    FecError,
    FramingError,
    access_code_bytes,
    append_crc,
    build_frame,
    check_and_strip_crc,
    decode_body,
    deframe,
    fec_decode,
    fec_encode,
    fec_encoded_size,
    frame_overhead,
    max_payload,
    strip_frame_header,
)

NSYM = 16       # el valor de config.LINK_FEC_NSYM en el enlace medido (doc 14)


def bare_frame(payload, **kwargs):
    """Trama sin preámbulo ni CRC: el layout que ve el correlator del RX."""
    return build_frame(payload, preamble=0, crc=False, **kwargs)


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

    def test_overhead_es_preambulo_header_crc_y_relleno_de_cola(self):
        self.assertEqual(frame_overhead(fec_nsym=0),
                         PREAMBLE_NBYTES + HEADER_NBYTES + CRC_NBYTES + TAIL_PAD_BYTES)
        self.assertEqual(len(build_frame(b"x" * 100, fec_nsym=0)), 100 + frame_overhead(fec_nsym=0))

    def test_overhead_con_fec_suma_la_paridad_por_bloque(self):
        for size in (0, 100, 235, 236, 500, 1200):
            with self.subTest(tamano=size):
                frame = build_frame(b"x" * size, fec_nsym=NSYM)
                self.assertEqual(len(frame), size + frame_overhead(size, fec_nsym=NSYM))

    def test_el_header_empieza_con_el_access_code(self):
        frame = bare_frame(b"hola")
        self.assertTrue(frame.startswith(access_code_bytes()))

    def test_longitud_16_bits_big_endian_repetida(self):
        payload = b"hola-mundo"
        frame = bare_frame(payload)
        expected = len(payload).to_bytes(2, "big") * 2
        self.assertEqual(frame[8:12], expected)

    def test_longitud_declarada_igual_a_la_real(self):
        for size in (0, 1, 12, 13, 1400, MAX_PAYLOAD + CRC_NBYTES):
            with self.subTest(tamano=size):
                frame = bare_frame(b"\xaa" * size)
                # El primer campo de 16 bits es la longitud; el segundo se
                # comprueba aparte en test_los_dos_campos_de_longitud_coinciden.
                declared = int.from_bytes(frame[8:10], "big")
                self.assertEqual(declared, size)

    def test_los_dos_campos_de_longitud_coinciden(self):
        frame = bare_frame(b"x" * 300)
        self.assertEqual(frame[8:10], frame[10:12])

    def test_el_payload_viene_al_final_sin_tocar(self):
        payload = bytes(range(256))
        frame = bare_frame(payload)
        self.assertEqual(frame[HEADER_NBYTES:HEADER_NBYTES + len(payload)], payload)

    def test_payload_vacio(self):
        frame = bare_frame(b"")
        self.assertEqual(len(frame), HEADER_NBYTES + TAIL_PAD_BYTES)
        self.assertEqual(frame[8:12], b"\x00\x00\x00\x00")

    def test_payload_de_un_byte(self):
        frame = bare_frame(b"\x42")
        self.assertEqual(frame[HEADER_NBYTES:HEADER_NBYTES + 1], b"\x42")

    def test_payload_maximo(self):
        frame = build_frame(b"\x00" * MAX_PAYLOAD, fec_nsym=0)
        self.assertEqual(len(frame), MAX_PAYLOAD + frame_overhead(fec_nsym=0))
        # Con el CRC la longitud declarada llega justo al tope de 16 bits.
        self.assertEqual(frame[PREAMBLE_NBYTES + 8:PREAMBLE_NBYTES + 10], b"\xff\xff")

    def test_payload_que_no_cabe(self):
        with self.assertRaises(FramingError):
            build_frame(b"\x00" * (MAX_PAYLOAD + 1), fec_nsym=0)

    def test_payload_maximo_con_fec(self):
        size = max_payload(NSYM)
        self.assertLess(size, MAX_PAYLOAD)
        self.assertLessEqual(fec_encoded_size(size + CRC_NBYTES, NSYM), 0xFFFF)
        self.assertGreater(fec_encoded_size(size + 1 + CRC_NBYTES, NSYM), 0xFFFF)
        with self.assertRaises(FramingError):
            build_frame(b"\x00" * (size + 1), fec_nsym=NSYM)

    def test_es_una_trama_por_payload(self):
        # El RX recorta por el campo de longitud, así que un payload no puede
        # contenerse en dos tramas ni apretarse en una.
        self.assertEqual(bare_frame(b"abc"), access_code_bytes()
                         + b"\x00\x03\x00\x03" + b"abc"
                         + bytes([TAIL_PAD_BYTE]) * TAIL_PAD_BYTES)

    def test_el_relleno_de_cola_va_despues_del_payload_y_se_puede_quitar(self):
        # Sin relleno la trama es header + payload; con relleno el RX lo ignora
        # porque el header declara la longitud real.
        self.assertGreaterEqual(TAIL_PAD_BYTES, 1)
        self.assertEqual(bare_frame(b"abc", tail_pad=0),
                         access_code_bytes() + b"\x00\x03\x00\x03" + b"abc")
        self.assertEqual(strip_frame_header(bare_frame(b"abc")), b"abc")
        self.assertEqual(deframe(build_frame(b"abc")), b"abc")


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
        frame = bare_frame(payload)
        self.assertEqual(frame[:8], access_code_bytes())
        self.assertEqual(frame[8:10], b"\x00\x02")
        self.assertEqual(frame[10:12], b"\x00\x02")
        self.assertEqual(frame[12:12 + len(payload)], payload)

    def test_el_header_de_gnu_radio_tambien_dos_campos(self):
        # Si esto cambia, el RX generated se queda sin longitudes que leer.
        self.assertEqual(HEADER_NBYTES, len(access_code_bytes()) + 2 + 2)


class TestFecReedSolomon(unittest.TestCase):
    """RS(255, 255-NSYM) sobre payload + CRC: corrige NSYM/2 bytes por bloque."""

    def payload(self, size):
        return bytes((i * 37 + 11) % 256 for i in range(size))

    def corrupt(self, data, positions):
        bad = bytearray(data)
        for pos in positions:
            bad[pos] ^= 0x5A
        return bytes(bad)

    def test_sin_errores_ida_y_vuelta(self):
        for size in (0, 1, 200, 235, 236, 1200):
            with self.subTest(tamano=size):
                body = fec_encode(append_crc(self.payload(size)), NSYM)
                self.assertEqual(len(body), fec_encoded_size(size + CRC_NBYTES, NSYM))
                self.assertEqual(decode_body(body, NSYM), self.payload(size))

    def test_corrige_hasta_nsym_medios_bytes_por_bloque(self):
        body = fec_encode(append_crc(self.payload(200)), NSYM)
        bad = self.corrupt(body, range(3, 3 + NSYM // 2))
        self.assertEqual(decode_body(bad, NSYM), self.payload(200))

    def test_corrige_errores_dispersos_en_varios_bloques(self):
        # Lo medido: 1-5 bits erróneos dispersos por trama.
        body = fec_encode(append_crc(self.payload(1200)), NSYM)
        positions = [0, 300, 301, 700, 1100, len(body) - 1]
        self.assertEqual(decode_body(self.corrupt(body, positions), NSYM), self.payload(1200))

    def test_demasiados_errores_no_pasan_como_buenos(self):
        body = fec_encode(append_crc(self.payload(200)), NSYM)
        bad = self.corrupt(body, range(0, NSYM))
        with self.assertRaises(FramingError):
            decode_body(bad, NSYM)

    def test_fec_error_es_un_framing_error(self):
        self.assertTrue(issubclass(FecError, FramingError))

    def test_nsym_cero_es_solo_crc(self):
        self.assertEqual(fec_encode(b"abc", 0), b"abc")
        self.assertEqual(fec_decode(b"abc", 0), b"abc")
        self.assertEqual(fec_encoded_size(500, 0), 500)

    def test_tamano_codificado(self):
        data = RS_BLOCK - NSYM
        self.assertEqual(fec_encoded_size(data, NSYM), RS_BLOCK)
        self.assertEqual(fec_encoded_size(data + 1, NSYM), RS_BLOCK + 1 + NSYM)


class TestPreambuloYCrc(unittest.TestCase):
    """La trama de producción: preámbulo 0x55 + header + payload + CRC32 + cola."""

    def test_layout_completo(self):
        payload = b"video"
        crc = struct.pack(">I", zlib.crc32(payload))
        body = payload + crc
        self.assertEqual(build_frame(payload, fec_nsym=0),
                         bytes([PREAMBLE_BYTE]) * PREAMBLE_NBYTES
                         + access_code_bytes()
                         + struct.pack(">HH", len(body), len(body))
                         + body
                         + bytes([TAIL_PAD_BYTE]) * TAIL_PAD_BYTES)

    def test_el_preambulo_es_0x55_y_no_se_parece_al_access_code(self):
        self.assertEqual(PREAMBLE_BYTE, 0x55)
        self.assertGreaterEqual(PREAMBLE_NBYTES, 2)
        self.assertNotEqual(access_code_bytes()[0], PREAMBLE_BYTE)

    def test_ida_y_vuelta(self):
        for size in (0, 1, 23, 500, 1200):
            with self.subTest(tamano=size):
                payload = bytes((i * 7) % 256 for i in range(size))
                self.assertEqual(deframe(build_frame(payload, fec_nsym=0), fec_nsym=0), payload)
                self.assertEqual(deframe(build_frame(payload, fec_nsym=NSYM), fec_nsym=NSYM),
                                 payload)

    def test_strip_entrega_lo_que_el_correlator_del_rx(self):
        # El flowgraph de RX entrega payload + CRC (+ paridad); el receptor quita el resto.
        self.assertEqual(strip_frame_header(build_frame(b"abc", fec_nsym=0)), append_crc(b"abc"))
        self.assertEqual(strip_frame_header(build_frame(b"abc", fec_nsym=NSYM)),
                         fec_encode(append_crc(b"abc"), NSYM))

    def test_un_bit_erroneo_se_detecta(self):
        good = append_crc(b"\x00\x01\x02\x03" * 50)
        for bit in (0, 7, 100, 8 * len(good) - 1):
            with self.subTest(bit=bit):
                bad = bytearray(good)
                bad[bit // 8] ^= 0x80 >> (bit % 8)
                with self.assertRaises(CrcError):
                    check_and_strip_crc(bytes(bad))

    def test_trama_mas_corta_que_el_crc(self):
        with self.assertRaises(CrcError):
            check_and_strip_crc(b"\x01\x02")

    def test_crc_error_es_un_framing_error(self):
        # El receptor captura FramingError para contar crc_fail.
        self.assertTrue(issubclass(CrcError, FramingError))


if __name__ == "__main__":
    unittest.main()
