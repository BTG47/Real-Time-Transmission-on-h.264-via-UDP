"""Comprobación estructural de los flowgraphs: qué bloques existen y qué se
conecta con qué.

Son pruebas de semántica, no de bytes: leen el .grc y verifican invariantes que
un fallo de encuadre suele delatar. Las tres cosas que se comprueban aquí
fueron fallos reales del enlace:

1. Una rama duplicada hacia un mux intercalaba el payload crudo con la ráfaga ya
   formateada, rompiendo el demodulador sin ningún error visible.
2. El access code del TX era un preámbulo de un solo bit mientras el RX
   correlacionaba 64 bits: el correlator nunca disparaba.
3. `digital.protocol_formatter_bb` se comía el payload (ver radio/framing.py),
   así que el TX solo transmitía cabeceras y el RX nunca veía vídeo.

El punto 3 es el que motivations estas pruebas: el formatter ya no existe en el
flowgraph, y el header lo arma radio/framing.py en Python.
"""

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from radio import radio_modes
from radio.framing import DEFAULT_ACCESS_CODE_BITS


def load_flowgraph(mode, direction):
    return ET.parse(radio_modes.flowgraph_path(mode, direction))


def connections(root):
    """[(source_id, source_key, sink_id, sink_key), ...]"""
    return [(c.findtext("source_block_id"), c.findtext("source_key"),
             c.findtext("sink_block_id"), c.findtext("sink_key"))
            for c in root.findall("connection")]


def block_keys(root):
    """Las claves de bloque del .grc (el 'key', no el 'id' con sufijo _0)."""
    return [b.findtext("key") for b in root.findall("block")]


def param_values(root, block_id):
    """Params de un bloque por su 'id' (con sufijo _0) o por su 'key'."""
    block = None
    for candidate in root.findall("block"):
        values = {p.findtext("key"): p.findtext("value")
                  for p in candidate.findall("param")}
        if values.get("id") == block_id or candidate.findtext("key") == block_id:
            block = values
            break
    if block is None:
        raise AssertionError(f"no existe el bloque {block_id}")
    return block


def radio_block_id(mode, direction):
    """'bladeRF_sink' -> 'bladeRF_sink_0': el id que usan las conexiones."""
    return radio_modes.radio_block(mode, direction) + "_0"


class TestSinMuxRedundante(unittest.TestCase):
    """El mux de tagged_stream no debe existir: ya no hay dos ramas que unir."""

    def test_ningun_tx_tiene_tagged_stream_mux(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                root = load_flowgraph(mode, "tx")
                self.assertNotIn("blocks_tagged_stream_mux", block_keys(root))

    def test_el_tx_conecta_el_idle_fill_directo_al_modulador(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                root = load_flowgraph(mode, "tx")
                edges = connections(root)
                self.assertIn(("idle_fill_0", "0", "digital_gmsk_mod_0", "0"), edges)

    def test_el_tx_tiene_una_sola_salida_del_idle_fill(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                root = load_flowgraph(mode, "tx")
                outs = [edge for edge in connections(root) if edge[0] == "idle_fill_0"]
                self.assertEqual(
                    [edge[2] for edge in outs],
                    ["digital_gmsk_mod_0"],
                    "las tramas deben ir solo al modulador, no también a un mux")


class TestSinProtocolFormatter(unittest.TestCase):
    """El TX no debe usar protocol_formatter_bb: se come el payload.

    Es el bug que tumbó el enlace entero. El bloque declaraRelativeRate
    header_nbytes:1 y su work() solo escribe la cabecera, mientras el
    tagged_stream_block que lo envuelve consume el PDU completo: un datagrama de
    23 B salía como 12 B y el modulador nunca veía un byte de vídeo. La
    cabecera la arma radio/framing.py.
    """

    def test_ningun_tx_declara_el_formatter(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                self.assertNotIn("digital_protocol_formatter_bb",
                                 block_keys(load_flowgraph(mode, "tx")))

    def test_ningun_tx_declara_un_header_format(self):
        # El header_format_default solo existía para alimentar al formatter, y
        # además llevaba access_code="0", el preámbulo de un bit.
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                self.assertNotIn("variable_header_format_default",
                                 block_keys(load_flowgraph(mode, "tx")))

    def test_el_generado_del_tx_no_instancia_el_formatter(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                text = Path(radio_modes.generated_path(mode, "tx")).read_text()
                self.assertNotIn("protocol_formatter", text)


class TestCadenaDelEnlace(unittest.TestCase):
    """Cada extremo tiene que tener la cadena completa, sin saltos."""

    def test_tx_completo(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                root = load_flowgraph(mode, "tx")
                edges = connections(root)
                self.assertIn(("zeromq_pull_msg_source_0", "out",
                               "idle_fill_0", "pdus"), edges)
                self.assertIn(("idle_fill_0", "0", "digital_gmsk_mod_0", "0"), edges)
                sink = radio_block_id(mode, "tx")
                self.assertIn(("digital_gmsk_mod_0", "0", sink, "0"), edges)

    def test_rx_completo(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                root = load_flowgraph(mode, "rx")
                edges = connections(root)
                source = radio_block_id(mode, "rx")
                # radio -> quitar DC -> filtro de canal -> demodulador: sin el filtro el
                # discriminador FM recibe los 8 MHz de ruido (docs/understanding/13).
                # DC: x - IIR(x). El dc_blocker_cc largo no llegaba a tiempo real (doc 14).
                self.assertIn((source, "0", "dc_remove_0", "0"), edges)
                self.assertIn((source, "0", "dc_estimate_0", "0"), edges)
                self.assertIn(("dc_estimate_0", "0", "dc_remove_0", "1"), edges)
                self.assertIn(("dc_remove_0", "0", "low_pass_filter_0", "0"), edges)
                self.assertNotIn("dc_blocker_xx", block_keys(root))
                self.assertIn(("low_pass_filter_0", "0", "digital_gmsk_demod_0", "0"), edges)
                self.assertIn(("digital_gmsk_demod_0", "0",
                               "digital_correlate_access_code_xx_ts_0", "0"), edges)
                self.assertIn(("digital_correlate_access_code_xx_ts_0", "0",
                               "blocks_repack_bits_bb_0", "0"), edges)
                self.assertIn(("pdu_tagged_stream_to_pdu_0", "pdus",
                               "zeromq_push_msg_sink_0", "in"), edges)

    def test_el_rx_demodula_a_la_misma_tasa_de_simbolo_que_el_tx_modula(self):
        for tx in radio_modes.MODES:
            for rx in radio_modes.MODES:
                if (tx, rx) not in radio_modes.SUPPORTED_LINKS:
                    continue
                with self.subTest(enlace=f"{tx}→{rx}"):
                    tx_rate = param_values(load_flowgraph(tx, "tx"),
                                           "digital_gmsk_mod_0"
                                           )["samples_per_symbol"]
                    rx_rate = param_values(load_flowgraph(rx, "rx"),
                                           "digital_gmsk_demod_0"
                                           )["samples_per_symbol"]
                    self.assertEqual(float(tx_rate), float(rx_rate))


class TestFiltroDeCanalRx(unittest.TestCase):
    """El filtro de canal y el umbral del correlador son lo que hace aguantar el aire."""

    def test_el_filtro_sigue_la_config(self):
        expected = radio_modes.channel_filter_params(
            radio_modes.params_for(radio_modes.MODES[0])["sample_rate"])
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                values = param_values(load_flowgraph(mode, "rx"), "low_pass_filter_0")
                for key, wanted in expected.items():
                    self.assertEqual(float(values[key]), float(wanted), key)
                self.assertEqual(values["type"], "fir_filter_ccf")

    def test_el_filtro_deja_pasar_la_gmsk_y_corta_el_resto(self):
        # Con 1 Msym/s, la GMSK de BT 0,3 ocupa ~1,5 MHz: el corte tiene que quedar
        # entre medio símbolo y dos símbolos, y por debajo de Fs/2.
        import config
        symbol = config.SYMBOL_RATE
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                values = param_values(load_flowgraph(mode, "rx"), "low_pass_filter_0")
                cutoff = float(values["cutoff_freq"])
                self.assertGreaterEqual(cutoff, 0.5 * symbol)
                self.assertLessEqual(cutoff, 2 * symbol)
                self.assertLess(cutoff + float(values["width"]), float(values["samp_rate"]) / 2)

    def test_el_correlator_tolera_errores_de_bit(self):
        # Con umbral 0 hacen falta 64 bits exactos y a SNR modesto se pierde la mayoría
        # de las tramas. El techo evita que un umbral enorme dispare falsos positivos.
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                threshold = int(param_values(
                    load_flowgraph(mode, "rx"),
                    "digital_correlate_access_code_xx_ts_0")["threshold"])
                self.assertGreaterEqual(threshold, 1)
                self.assertLessEqual(threshold, 8)


class TestAccessCodeCoincide(unittest.TestCase):
    """El correlator del RX tiene que buscar el mismo código de acceso con el que
    el TX arma la cabecera en radio/framing.py; si no, no encuadra y no llega
    ningún PDU.

    El valor por defecto de GNU Radio es un string de 64 bits. Ya no se
    comprueba contra el .grc del TX (que ya no lleva header_format) sino contra
    el módulo que arma la trama, que es la única fuente de verdad ahora.
    """

    DEFAULT_ACCESS_CODE = "digital.packet_utils.default_access_code"
    DEFAULT_ACCESS_CODE_BITS = DEFAULT_ACCESS_CODE_BITS

    @classmethod
    def resolve_access_code(cls, value):
        return (cls.DEFAULT_ACCESS_CODE_BITS
                if value == cls.DEFAULT_ACCESS_CODE else value)

    def test_el_access_code_del_framing_es_el_que_busca_el_rx(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                value = param_values(load_flowgraph(mode, "rx"),
                                     "digital_correlate_access_code_xx_ts_0"
                                     )["access_code"]
                self.assertEqual(self.resolve_access_code(value),
                                 self.DEFAULT_ACCESS_CODE_BITS)

    def test_el_access_code_del_framing_tiene_64_bits(self):
        # El preámbulo de un bit ('0') que tenía el .grc del TX era el segundo
        # bug: el correlator de 64 bits nunca disparaba.
        self.assertEqual(len(DEFAULT_ACCESS_CODE_BITS), 64)
        self.assertTrue(set(DEFAULT_ACCESS_CODE_BITS) <= {"0", "1"})


class TestGeneradosNoTienenMux(unittest.TestCase):
    """El .py generado no debe mencionar el mux: si lo hace, el .grc y el .py
    no están de acuerdo y se está ejecutando el flowgraph viejo."""

    def test_el_generado_del_tx_no_crea_el_mux(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                generated = radio_modes.generated_path(mode, "tx")
                text = Path(generated).read_text()
                self.assertNotIn("tagged_stream_mux", text)


class TestGeneradosCoherentesConElGrc(unittest.TestCase):
    """Si el .grc y el .py no coinciden, se está ejecutando el flowgraph viejo."""

    def test_el_generado_del_tx_conecta_el_idle_fill_al_modulador(self):
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                text = Path(radio_modes.generated_path(mode, "tx")).read_text()
                self.assertIn(
                    "self.connect((self.idle_fill_0, 0), "
                    "(self.digital_gmsk_mod_0, 0))", text)
                self.assertIn("self.idle_fill_0.set_max_output_buffer(4096)", text)

    def test_el_generado_del_idle_fill_es_el_modulo_del_repo(self):
        # grcc escribe el código del epy_block junto al .py generado.
        source = (Path(__file__).resolve().parent.parent / "radio" / "gr_blocks"
                  / "idle_fill.py").read_text()
        for mode in radio_modes.MODES:
            with self.subTest(modo=mode):
                generated = Path(radio_modes.generated_path(mode, "tx"))
                epy = generated.with_name(f"{generated.stem}_idle_fill_0.py")
                self.assertEqual(epy.read_text(), source)


if __name__ == "__main__":
    unittest.main()
