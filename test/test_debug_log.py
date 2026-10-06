import io
import unittest

from radio.config_radio import RADIO_DEBUG_ENV, debug_enabled
from radio.debug_log import DebugReporter, hexdump


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class TestDebugEnabled(unittest.TestCase):
    def test_sin_variable_esta_apagado(self):
        self.assertFalse(debug_enabled({}))

    def test_valores_verdadosos(self):
        for value in ("1", "true", "TRUE", " yes ", "on", "si", "sí"):
            with self.subTest(valor=value):
                self.assertTrue(debug_enabled({RADIO_DEBUG_ENV: value}))

    def test_valores_falsos(self):
        for value in ("", "0", "false", "no", "off", "2", "debug"):
            with self.subTest(valor=value):
                self.assertFalse(debug_enabled({RADIO_DEBUG_ENV: value}))

    def test_lee_el_entorno_en_cada_llamada(self):
        import os

        os.environ.pop(RADIO_DEBUG_ENV, None)
        self.assertFalse(debug_enabled())
        os.environ[RADIO_DEBUG_ENV] = "1"
        try:
            self.assertTrue(debug_enabled())
        finally:
            os.environ.pop(RADIO_DEBUG_ENV, None)


class TestHexdump(unittest.TestCase):
    def test_bytes_completos(self):
        self.assertEqual(hexdump(b"\x07\x06\xff"), "07 06 ff")

    def test_recorta_con_elipsis(self):
        self.assertEqual(hexdump(b"\x01\x02\x03", limit=2), "01 02 ...")

    def test_vacio(self):
        self.assertEqual(hexdump(b""), "")


class TestDebugReporter(unittest.TestCase):
    def reporter(self, enabled=True, period=2.0, head=3):
        clock = FakeClock()
        out = io.StringIO()
        reporter = DebugReporter(
            "TX",
            environ={RADIO_DEBUG_ENV: "1"} if enabled else {},
            period=period, head=head, out=out, clock=clock)
        return reporter, out, clock

    def test_sin_debug_no_escribe_nada(self):
        reporter, out, _ = self.reporter(enabled=False)
        reporter.incr("tramas")
        reporter.head("pdu 10B", b"\x01\x02")
        reporter.summary(force=True)
        self.assertEqual(out.getvalue(), "")

    def test_encabezado_de_primera_trama(self):
        reporter, out, _ = self.reporter()
        reporter.incr("tramas")
        reporter.head("pdu 10B", b"\xaa\xbb")
        self.assertIn("[TX] #1 pdu 10B: aa bb", out.getvalue())

    def test_solo_vuelca_las_primeras(self):
        reporter, out, _ = self.reporter(head=2)
        for _ in range(6):
            reporter.head("pdu", b"\x00")
        text = out.getvalue()
        self.assertEqual(text.count("pdu:"), 2)
        self.assertIn("primeras 2 tramas", text)

    def test_resumen_lista_los_conteos(self):
        reporter, out, _ = self.reporter()
        reporter.incr("tramas", 3)
        reporter.incr("bytes", 30)
        reporter.summary(force=True)
        text = out.getvalue()
        self.assertIn("tramas=3", text)
        self.assertIn("bytes=30", text)
        self.assertIn("tramas/s=", text)

    def test_el_resumen_se_espacia(self):
        reporter, out, clock = self.reporter(period=2.0)
        reporter.summary(force=True)
        self.assertEqual(out.getvalue().count("[TX]"), 1)
        clock.advance(1.0)
        self.assertFalse(reporter.summary())
        self.assertEqual(out.getvalue().count("[TX]"), 1)
        clock.advance(1.5)
        self.assertTrue(reporter.summary())
        self.assertEqual(out.getvalue().count("[TX]"), 2)

    def test_note_solo_con_debug(self):
        reporter, out, _ = self.reporter()
        reporter.note("hola")
        self.assertIn("hola", out.getvalue())
        muted, muted_out, _ = self.reporter(enabled=False)
        muted.note("hola")
        self.assertEqual(muted_out.getvalue(), "")

    def test_get_devuelve_cero_por_defecto(self):
        reporter, _, _ = self.reporter()
        self.assertEqual(reporter.get("inexistente"), 0)


if __name__ == "__main__":
    unittest.main()
