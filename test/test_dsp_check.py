"""dsp_check.py tiene que fallar ante pérdida total o parcial, no solo ante errores."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "send_only_4_bytes"))

import dsp_check  # noqa: E402


class TestAnalyse(unittest.TestCase):
    SENT = bytes(range(12))

    def test_exacto(self):
        result = dsp_check.analyse(self.SENT, self.SENT)
        self.assertTrue(result["exacto"])

    def test_perder_solo_la_ultima_trama_es_aceptable(self):
        result = dsp_check.analyse(self.SENT, self.SENT[:-1])
        self.assertTrue(result["cola_aceptable"])
        self.assertTrue(result["en_orden"])

    def test_captura_vacia_no_es_aceptable(self):
        # Antes una captura vacía contaba como "OK con cola truncada".
        result = dsp_check.analyse(self.SENT, b"")
        self.assertFalse(result["cola_aceptable"])

    def test_perder_mas_de_la_cola_no_es_aceptable(self):
        result = dsp_check.analyse(self.SENT, self.SENT[:6])
        self.assertFalse(result["cola_aceptable"])

    def test_bytes_corruptos_no_son_aceptables(self):
        corrupted = bytes([0, 1, 3]) + self.SENT[3:]
        result = dsp_check.analyse(self.SENT, corrupted)
        self.assertFalse(result["cola_aceptable"])
        self.assertFalse(result["exacto"])


if __name__ == "__main__":
    unittest.main()
