"""TX continuo: el bloque idle fill y la cadena completa en software.

Corre en subprocesos (``radio/continuous_check.py``): la suite no importa gnuradio en
su propio proceso (ver test_radio_modes.TestNoGnuradioImport).
"""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

HAS_GNURADIO = (importlib.util.find_spec("gnuradio") is not None
                and importlib.util.find_spec("scipy") is not None)
ROOT = Path(__file__).resolve().parent.parent


def run_check(*args):
    result = subprocess.run([sys.executable, "-m", "radio.continuous_check", *args],
                            cwd=ROOT, capture_output=True, text=True, timeout=300)
    lines = result.stdout.strip().splitlines()
    if not lines:
        raise AssertionError(f"sin salida (rc={result.returncode}): {result.stderr[-500:]}")
    return result.returncode, json.loads(lines[-1])


@unittest.skipUnless(HAS_GNURADIO, "hace falta GNU Radio")
class TestIdleFillBlock(unittest.TestCase):
    def test_semantica_del_bloque(self):
        rc, checks = run_check("selftest")
        failed = [name for name, ok in checks.items() if not ok]
        self.assertEqual(failed, [])
        self.assertEqual(rc, 0)


@unittest.skipUnless(HAS_GNURADIO, "hace falta GNU Radio")
class TestTxContinuo(unittest.TestCase):
    def test_sin_canal_todas_las_tramas_llegan_intactas_y_en_orden(self):
        _rc, report = run_check("link", "--frames", "20", "--size", "500")
        self.assertEqual(report["ok"], 20)
        self.assertEqual(report["crc_fail"], 0)
        self.assertTrue(report["in_order"])

    def test_canal_tipo_hackrf_con_buen_snr(self):
        # 500 B por trama necesitan ~20 dB en 1,5 MHz: a 18 dB ya se pierde ~40 %
        # (docs/understanding/14_VIDEO_RF.md).
        _rc, report = run_check("link", "--frames", "20", "--size", "500",
                                "--channel", "hackrf", "--snr", "22")
        self.assertGreaterEqual(report["ok"], 18)

    def test_trafico_a_rafagas_sin_desvio_de_frecuencia(self):
        # Regresión del 2026-10-14: con relleno 0101 (casi una portadora pura) y CFO ~0, el
        # quitador de DC del RX aprendía el relleno y corrompía el arranque de cada trama:
        # 31/60 detectadas. Con relleno PN9, todas.
        _rc, report = run_check("link", "--frames", "20", "--size", "500", "--channel", "hackrf",
                                "--snr", "25", "--cfo", "0", "--gap-bits", "10000")
        self.assertEqual(report["ok"], 20)

    def test_el_crc_rechaza_lo_que_el_ruido_corrompe(self):
        # Con SNR bajo llegan tramas corruptas: ninguna se cuela como buena.
        _rc, report = run_check("link", "--frames", "20", "--size", "500",
                                "--channel", "hackrf", "--snr", "15")
        self.assertGreater(report["crc_fail"], 0)
        self.assertEqual(report["ok"] + report["crc_fail"], report["received"])


if __name__ == "__main__":
    unittest.main()
