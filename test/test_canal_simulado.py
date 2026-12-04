"""El loopback sin canal pasaba mientras el aire fallaba; estas pruebas ponen el canal.

Se transmite un tren de ráfagas como las de producción (una trama sola de 13 B, sin
preámbulo, silencio entre ráfagas) por un canal tipo HackRF (desvío de 3 kHz, ruido blanco
medido en 1,5 MHz, DC interno ~18 dB sobre el ruido, int8 con AGC) y se decodifica con la
cadena del .grc y con la cadena que había antes. Los números salen de las capturas reales
de docs/understanding/13_DIAGNOSTICO_RF.md.
"""

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

from radio.framing import TAIL_PAD_BYTES

# La simulación corre en un subproceso: test_radio_modes comprueba que el proceso de la
# suite nunca importa gnuradio, y aquí hace falta para modular/demodular.
HAS_GNURADIO = (importlib.util.find_spec("gnuradio") is not None
                and importlib.util.find_spec("scipy") is not None)
ROOT = Path(__file__).resolve().parent.parent

THRESHOLD_GRC = 4         # el del correlator de rx_*.grc


@unittest.skipUnless(HAS_GNURADIO, "hace falta GNU Radio para modular/demodular")
class TestCanalSimulado(unittest.TestCase):
    def correct(self, chain, threshold, snr_db=20.0, pad=TAIL_PAD_BYTES):
        result = subprocess.run(
            [sys.executable, "-m", "radio.l1_offline", "sim", "--chain", chain,
             "--threshold", str(threshold), "--snr", str(snr_db), "--pad", str(pad)],
            cwd=ROOT, capture_output=True, text=True, timeout=240, check=True)
        return float(result.stdout.strip().splitlines()[-1])

    def test_la_cadena_del_grc_recupera_la_secuencia(self):
        self.assertGreaterEqual(self.correct("grc", THRESHOLD_GRC), 0.85)

    def test_sigue_funcionando_con_snr_moderado(self):
        self.assertGreaterEqual(self.correct("grc", THRESHOLD_GRC, snr_db=15.0), 0.70)

    def test_sin_filtro_de_canal_ni_umbral_no_decodifica_nada(self):
        # La cadena anterior (gmsk_demod directo, umbral 0): 0 tramas incluso a 25 dB.
        self.assertLess(self.correct("raw", 0, snr_db=25.0), 0.10)

    def test_sin_relleno_de_cola_el_payload_llega_corrupto(self):
        # Sin relleno, la cola del pulso gaussiano se pierde y los últimos bits fallan.
        self.assertLess(self.correct("grc", THRESHOLD_GRC, snr_db=25.0, pad=0), 0.40)

    def test_el_relleno_de_cola_por_defecto_es_el_que_se_prueba(self):
        self.assertGreaterEqual(TAIL_PAD_BYTES, 1)


if __name__ == "__main__":
    unittest.main()
