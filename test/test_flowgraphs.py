import glob
import unittest
from xml.dom import minidom

import config
import radio.config_radio as radio_config
from radio import radio_modes
from radio.framing import DEFAULT_ACCESS_CODE_BITS

FLOWGRAPHS_DIR = "radio/flowgraphs"

TX_FILES = [(mode, f"{FLOWGRAPHS_DIR}/{radio_modes.flowgraph_path(mode, 'tx').name}")
            for mode in radio_modes.MODES]
RX_FILES = [(mode, f"{FLOWGRAPHS_DIR}/{radio_modes.flowgraph_path(mode, 'rx').name}")
            for mode in radio_modes.MODES]


def _blocks_of(path):
    doc = minidom.parse(str(path))
    blocks = []
    for blk in doc.getElementsByTagName("block"):
        block_type = blk.getElementsByTagName("key")[0].firstChild.data
        params = {}
        for p in blk.getElementsByTagName("param"):
            key_el = p.getElementsByTagName("key")[0]
            val_el = p.getElementsByTagName("value")[0]
            value = val_el.firstChild.data if val_el.firstChild else ""
            params[key_el.firstChild.data] = value
        blocks.append({"type": block_type, "id": params.get("id"), "params": params})
    return blocks


def _connections_of(path):
    doc = minidom.parse(str(path))
    conns = []
    for c in doc.getElementsByTagName("connection"):
        def get(tag):
            el = c.getElementsByTagName(tag)[0]
            return el.firstChild.data if el.firstChild else ""
        conns.append((get("source_block_id"), get("source_key"),
                      get("sink_block_id"), get("sink_key")))
    return conns


def _by_type(blocks, block_type):
    return [b for b in blocks if b["type"] == block_type]


def _only(blocks, block_type):
    found = _by_type(blocks, block_type)
    assert len(found) == 1, f"se esperaba 1 bloque {block_type}, hay {len(found)}"
    return found[0]


def _dsp_signature(path, radio_block_type):
    """Firma de la cadena de señal, sin el bloque de radio ni el bloque options.

    Es la guarda anti-drift: si la modulación/demodulación se edita en uno solo de
    los flowgraphs, la firma deja de coincidir y el test falla.
    """
    blocks = _blocks_of(path)
    radio_ids = {b["id"] for b in blocks if b["type"] == radio_block_type}
    normalized = {bid: "<RADIO>" for bid in radio_ids}

    block_sig = sorted(
        (b["type"], tuple(sorted(b["params"].items())))
        for b in blocks
        if b["type"] not in ("options", radio_block_type)
    )
    conn_sig = sorted(
        (normalized.get(src, src), skey, normalized.get(dst, dst), dkey)
        for src, skey, dst, dkey in _connections_of(path)
    )
    return block_sig, conn_sig


class TestFlowgraphsWellFormed(unittest.TestCase):
    def test_grc_son_xml_valido(self):
        files = glob.glob(f"{FLOWGRAPHS_DIR}/*.grc")
        self.assertGreater(len(files), 0)
        for f in files:
            minidom.parse(f)   # lanza si no es XML bien formado


class TestRadioBlockPorModo(unittest.TestCase):
    """Cada flowgraph usa el bloque de radio que corresponde a su modo."""

    def test_tx_usa_bloque_radio_de_su_modo(self):
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                self.assertTrue(
                    _by_type(blocks, radio_modes.radio_block(mode, "tx")),
                    f"{path} debe usar el bloque {radio_modes.radio_block(mode, 'tx')}",
                )
                self.assertEqual(len(_by_type(blocks, "osmosdr_sink"))
                                 + len(_by_type(blocks, "bladeRF_sink")), 1)

    def test_rx_usa_bloque_radio_de_su_modo(self):
        for mode, path in RX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                self.assertTrue(
                    _by_type(blocks, radio_modes.radio_block(mode, "rx")),
                    f"{path} debe usar el bloque {radio_modes.radio_block(mode, 'rx')}",
                )
                self.assertEqual(len(_by_type(blocks, "osmosdr_source"))
                                 + len(_by_type(blocks, "bladeRF_source")), 1)

    def test_hackrf_usa_args_de_osmosdr(self):
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                if mode != "hackrf":
                    continue
                with self.subTest(direction=direction):
                    block = _only(_blocks_of(path), radio_modes.radio_block(mode, direction))
                    self.assertEqual(block["params"]["args"], radio_modes.osdr_args("hackrf"))
                    self.assertEqual(block["params"]["args"], "hackrf=0")

    def test_blade_no_usa_args_de_osmosdr(self):
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                if mode != "blade":
                    continue
                with self.subTest(direction=direction):
                    block = _only(_blocks_of(path), radio_modes.radio_block(mode, direction))
                    self.assertNotIn("args", block["params"])


class TestParametrosDeRadio(unittest.TestCase):
    """Los flowgraphs reflejan RADIO_PARAMS y SYMBOL_RATE de config.py."""

    def test_params_de_rf_coinciden_con_config(self):
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                with self.subTest(mode=mode, direction=direction):
                    block = _only(_blocks_of(path), radio_modes.radio_block(mode, direction))
                    for grc_key, value in radio_modes.grc_params(mode, direction).items():
                        self.assertIn(grc_key, block["params"],
                                      f"{path}: falta el parámetro {grc_key}")
                        self.assertEqual(
                            float(block["params"][grc_key]), float(value),
                            f"{path}: {grc_key}={block['params'][grc_key]} "
                            f"pero config dice {value}",
                        )

    def test_sps_del_flowgraph_deriva_de_la_tasa_de_simbolo(self):
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                with self.subTest(mode=mode, direction=direction):
                    sample_rate = float(
                        _only(_blocks_of(path), radio_modes.radio_block(mode, direction))
                        ["params"]["sample_rate"]
                    )
                    expected = radio_modes.gmsk_sps(sample_rate)
                    gmsk = _only(_blocks_of(path), radio_modes.GMSK_BLOCK[direction])
                    self.assertEqual(
                        float(gmsk["params"]["samples_per_symbol"]), float(expected),
                        f"{path}: samples_per_symbol no corresponde a "
                        f"{sample_rate} / {config.SYMBOL_RATE} = {expected}",
                    )

    def test_tasa_de_simbolo_coincide_entre_los_extremos_del_enlace(self):
        rates = {}
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                blocks = _blocks_of(path)
                rate = float(_only(blocks, radio_modes.radio_block(mode, direction))
                             ["params"]["sample_rate"])
                sps = float(_only(blocks, radio_modes.GMSK_BLOCK[direction])
                            ["params"]["samples_per_symbol"])
                rates[(mode, direction)] = rate / sps
        self.assertEqual(len(set(rates.values())), 1,
                         f"los flowgraphs demodulan tasas distintas: {rates}")

    def test_frecuencia_coincide_entre_los_extremos_del_enlace(self):
        for tx_mode, tx_path in TX_FILES:
            for rx_mode, rx_path in RX_FILES:
                if (tx_mode, rx_mode) not in radio_modes.SUPPORTED_LINKS:
                    continue   # hackrf→hackrf no es un enlace soportado
                with self.subTest(tx=tx_mode, rx=rx_mode):
                    tx_freq_key = radio_modes.param_name(tx_mode, "tx", "freq")
                    rx_freq_key = radio_modes.param_name(rx_mode, "rx", "freq")
                    tx_block = _only(_blocks_of(tx_path),
                                     radio_modes.radio_block(tx_mode, "tx"))
                    rx_block = _only(_blocks_of(rx_path),
                                     radio_modes.radio_block(rx_mode, "rx"))
                    self.assertEqual(float(tx_block["params"][tx_freq_key]),
                                     float(rx_block["params"][rx_freq_key]))

    def test_frecuencia_es_la_de_config_y_esta_en_la_banda_ism(self):
        for direction, files in (("tx", TX_FILES), ("rx", RX_FILES)):
            for mode, path in files:
                with self.subTest(mode=mode, direction=direction):
                    block = _only(_blocks_of(path), radio_modes.radio_block(mode, direction))
                    freq_key = radio_modes.param_name(mode, direction, "freq")
                    freq = float(block["params"][freq_key])
                    self.assertEqual(freq, config.RADIO_PARAMS[mode]["freq"])
                    self.assertTrue(2.4e9 <= freq <= 2.4835e9, freq)


class TestGmskEmparejado(unittest.TestCase):
    def test_gmsk_emparejado_por_modo(self):
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                mod = _only(_blocks_of(radio_modes.flowgraph_path(mode, "tx")),
                            "digital_gmsk_mod")
                demod = _only(_blocks_of(radio_modes.flowgraph_path(mode, "rx")),
                              "digital_gmsk_demod")
                self.assertEqual(mod["params"]["samples_per_symbol"],
                                 demod["params"]["samples_per_symbol"])
                # gr-bladeRF/GNURadio 3.10: gmsk_mod no tiene gain; do_unpack=False
                # exige bits 0/1 por byte, que es lo que saca el idle fill.
                self.assertNotIn("gain", mod["params"])
                self.assertNotIn("gain", demod["params"])
                self.assertEqual(mod["params"]["do_unpack"], "False")
                self.assertEqual(mod["params"]["bt"], "0.3")

    def test_tx_continuo_zmq_idle_fill_gmsk(self):
        # zmq -> idle fill -> gmsk_mod: el TX nunca se queda sin muestras (doc 14).
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                path = radio_modes.flowgraph_path(mode, "tx")
                fill = _only(_blocks_of(path), "epy_block")
                self.assertEqual(fill["params"]["id"], "idle_fill_0")
                self.assertEqual(fill["params"]["maxoutbuf"], "4096")
                self.assertEqual(_by_type(_blocks_of(path), "pdu_pdu_to_tagged_stream"), [])
                links = {(c[0], c[2]) for c in _connections_of(path)}
                self.assertIn(("zeromq_pull_msg_source_0", "idle_fill_0"), links)
                self.assertIn(("idle_fill_0", "digital_gmsk_mod_0"), links)

    def test_acceso_por_access_code_coincide_en_todos_los_rx(self):
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                correlator = _only(_blocks_of(radio_modes.flowgraph_path(mode, "rx")),
                                   "digital_correlate_access_code_xx_ts")
                self.assertEqual(correlator["params"]["access_code"],
                                 "digital.packet_utils.default_access_code")

    def test_el_access_code_del_framing_es_el_que_correlaciona_el_rx(self):
        # El header ya no lo arma el .grc sino radio/framing.py, asi que lo que
        # hay que comprobar es que sus 64 bits son los que correlaciona el RX.
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                generated = radio_modes.generated_path(mode, "rx").read_text()
                self.assertIn("digital.packet_utils.default_access_code",
                              generated)
                self.assertEqual(
                    DEFAULT_ACCESS_CODE_BITS,
                    "1010110011011101101001001110001011110010100011000010000011111100",
                    "el access code del framing tiene que ser el de GNU Radio")

    def test_el_generado_del_tx_no_crea_ningun_header_format(self):
        # El header_format_default solo servia para alimentar al
        # protocol_formatter_bb, que se come el payload. Ver radio/framing.py.
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                generated = radio_modes.generated_path(mode, "tx").read_text()
                self.assertNotIn("header_format_default", generated)
                self.assertNotIn("protocol_formatter", generated)


class TestCadenaTx(unittest.TestCase):
    def test_tx_no_tiene_formatter_ni_mux(self):
        # El TX es una sola cadena: idle fill -> gmsk_mod -> radio.
        # El mux sobra desde que solo hay una rama, y el formatter sobra porque
        # descarta el payload (el header lo arma radio/framing.py).
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                self.assertFalse(_by_type(blocks, "blocks_tagged_stream_mux"),
                                 f"{path} no deberia tener mux: ya hay una sola rama")
                self.assertFalse(_by_type(blocks, "digital_protocol_formatter_bb"),
                                 f"{path} no deberia tener formatter: se come el payload")
                self.assertFalse(_by_type(blocks, "variable_header_format_default"),
                                 f"{path} no deberia declarar header_format")

    def test_tx_cadena_idle_fill_directo_al_modulador(self):
        # idle fill -> gmsk_mod -> sink de radio. El PDU entra ya framed
        # (radio/framing.py) y el idle fill rellena entre tramas.
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                conns = _connections_of(path)
                fill = _only(blocks, "epy_block")["id"]
                mod = _only(blocks, "digital_gmsk_mod")["id"]
                self.assertIn((fill, "0", mod, "0"), conns)
                outs = [c for c in conns if c[0] == fill]
                self.assertEqual(len(outs), 1,
                                 "las tramas deben tener una sola salida")

    def test_rx_len_tag_y_tipo(self):
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                rx_pdu = _only(_blocks_of(radio_modes.flowgraph_path(mode, "rx")),
                               "pdu_tagged_stream_to_pdu")["params"]
                self.assertEqual(rx_pdu["tag"], "packet_len")
                self.assertEqual(rx_pdu["type"], "byte")


class TestCadenaRx(unittest.TestCase):
    def test_rx_correlator_y_repack_entre_demod_y_pdu(self):
        # El demod GMSK emite 1 bit por símbolo (un byte 0/1). El correlator
        # obtiene el access code + header (longitud en bytes), emite el payload
        # en bits y blocks_repack_bits_bb(1->8) vuelve a empaquetar bytes.
        for mode, path in RX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                conns = _connections_of(path)
                corr = _by_type(blocks, "digital_correlate_access_code_xx_ts")
                self.assertTrue(corr, f"{path} necesita digital_correlate_access_code_xx_ts")
                self.assertEqual(corr[0]["params"]["tagname"], "packet_len")
                repack = _by_type(blocks, "blocks_repack_bits_bb")
                self.assertTrue(repack, f"{path} necesita blocks_repack_bits_bb")
                self.assertEqual(repack[0]["params"]["k"], "1")
                self.assertEqual(repack[0]["params"]["l"], "8")
                self.assertEqual(repack[0]["params"]["len_tag_key"], "packet_len")
                demod_id = _only(blocks, "digital_gmsk_demod")["id"]
                corr_id = corr[0]["id"]
                repack_id = repack[0]["id"]
                pdu_id = _only(blocks, "pdu_tagged_stream_to_pdu")["id"]
                self.assertIn((demod_id, "0", corr_id, "0"), conns)
                self.assertIn((corr_id, "0", repack_id, "0"), conns)
                self.assertIn((repack_id, "0", pdu_id, "0"), conns)

    def test_rx_pdu_llega_al_sink_zmq(self):
        for mode, path in RX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                conns = _connections_of(path)
                pdu_id = _only(blocks, "pdu_tagged_stream_to_pdu")["id"]
                sink_id = _only(blocks, "zeromq_push_msg_sink")["id"]
                self.assertIn((pdu_id, "pdus", sink_id, "in"), conns)


class TestDspIdenticoEntreModos(unittest.TestCase):
    """La cadena de señal solo puede cambiar en el bloque de radio."""

    def test_tx_usa_la_misma_cadena_dsp(self):
        signatures = {
            mode: _dsp_signature(path, radio_modes.radio_block(mode, "tx"))
            for mode, path in TX_FILES
        }
        reference_mode = radio_modes.MODES[0]
        for mode in radio_modes.MODES[1:]:
            with self.subTest(mode=mode):
                self.assertEqual(
                    signatures[mode], signatures[reference_mode],
                    f"la cadena TX de {mode} difiere de la de {reference_mode}; "
                    "solo debe cambiar el bloque de radio",
                )

    def test_rx_usa_la_misma_cadena_dsp(self):
        signatures = {
            mode: _dsp_signature(path, radio_modes.radio_block(mode, "rx"))
            for mode, path in RX_FILES
        }
        reference_mode = radio_modes.MODES[0]
        for mode in radio_modes.MODES[1:]:
            with self.subTest(mode=mode):
                self.assertEqual(
                    signatures[mode], signatures[reference_mode],
                    f"la cadena RX de {mode} difiere de la de {reference_mode}; "
                    "solo debe cambiar el bloque de radio",
                )


class TestZmqEndpoints(unittest.TestCase):
    def test_tx_pull_connect_5555(self):
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                pull = _only(_blocks_of(path), "zeromq_pull_msg_source")["params"]
                self.assertEqual(pull["address"], radio_config.ZMQ_TX_ENDPOINT)
                self.assertEqual(pull["bind"], "False")
                self.assertEqual(pull["address"], "tcp://127.0.0.1:5555")

    def test_rx_push_bind_5556(self):
        for mode, path in RX_FILES:
            with self.subTest(mode=mode):
                push = _only(_blocks_of(path), "zeromq_push_msg_sink")["params"]
                self.assertEqual(push["address"], radio_config.ZMQ_RX_ENDPOINT)
                self.assertEqual(push["bind"], "True")
                self.assertEqual(push["address"], "tcp://127.0.0.1:5556")

    def test_roles_bind_connect_par(self):
        # Convención: exactamente un bind por puerto.
        # 5555: Python TX hace bind (ZMQ_TX_BIND=True) -> flowgraph TX conecta.
        self.assertTrue(radio_config.ZMQ_TX_BIND)
        # 5556: flowgraph RX hace bind -> Python RX conecta (ZMQ_RX_CONNECT=True).
        self.assertTrue(radio_config.ZMQ_RX_CONNECT)
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                self.assertEqual(
                    _only(_blocks_of(path), "zeromq_pull_msg_source")["params"]["bind"], "False")
        for mode, path in RX_FILES:
            with self.subTest(mode=mode):
                self.assertEqual(
                    _only(_blocks_of(path), "zeromq_push_msg_sink")["params"]["bind"], "True")

    def test_source_zmq_al_idle_fill(self):
        for mode, path in TX_FILES:
            with self.subTest(mode=mode):
                blocks = _blocks_of(path)
                conns = _connections_of(path)
                src_id = _only(blocks, "zeromq_pull_msg_source")["id"]
                fill_id = _only(blocks, "epy_block")["id"]
                self.assertIn((src_id, "out", fill_id, "pdus"), conns)


class TestGraphIntegrity(unittest.TestCase):
    def test_conexiones_referencian_bloques_existentes(self):
        files = glob.glob(f"{FLOWGRAPHS_DIR}/*.grc")
        self.assertGreater(len(files), 0)
        for f in files:
            blocks = _blocks_of(f)
            ids = [b["id"] for b in blocks]
            self.assertEqual(len(ids), len(set(ids)), f"IDs duplicados en {f}")
            id_set = set(ids)
            for src, _sk, dst, _dk in _connections_of(f):
                self.assertIn(src, id_set, f"{f}: source {src!r} no existe")
                self.assertIn(dst, id_set, f"{f}: sink {dst!r} no existe")


if __name__ == "__main__":
    unittest.main()
