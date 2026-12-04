import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
from radio import grc_sync, radio_modes


class GrcSyncTestCase(unittest.TestCase):
    """Cada test trabaja sobre una copia del .grc real en un directorio temporal."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmpdir = Path(self._tmpdir.name)

    def copy_grc(self, mode, direction):
        source = radio_modes.flowgraph_path(mode, direction)
        target = self.tmpdir / source.name
        shutil.copy(source, target)
        return target


class TestFormatValue(GrcSyncTestCase):
    def test_enteros_y_booleanos(self):
        self.assertEqual(grc_sync.format_value(40), "40")
        self.assertEqual(grc_sync.format_value(True), "True")
        self.assertEqual(grc_sync.format_value(False), "False")

    def test_notacion_cientifica_estable(self):
        self.assertEqual(grc_sync.format_value(20e6), "20e6")
        self.assertEqual(grc_sync.format_value(2.45e9), "2.45e9")
        self.assertEqual(grc_sync.format_value(1e6), "1e6")
        self.assertEqual(grc_sync.format_value(0.0), "0")

    def test_no_parte_un_entero_por_punto_flotante(self):
        # El .grc ya dice "40": reescribirlo como "40.0" sería ruido en el diff.
        self.assertEqual(grc_sync.format_value(40.0), "40")


class TestFormatValueRoundTrip(GrcSyncTestCase):
    def test_valores_de_config_sobrevivan_el_ida_y_vuelta(self):
        for mode in radio_modes.MODES:
            for key, value in config.RADIO_PARAMS[mode].items():
                with self.subTest(mode=mode, key=key):
                    self.assertEqual(float(grc_sync.format_value(value)), float(value))


class TestReadParams(GrcSyncTestCase):
    def test_lee_bloque_radio_por_id(self):
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                with self.subTest(mode=mode, direction=direction):
                    path = self.copy_grc(mode, direction)
                    block_id = grc_sync.radio_block_id(path, mode, direction)
                    params = grc_sync.read_params(path, block_id)
                    expected = radio_modes.grc_params(mode, direction)
                    for key, value in expected.items():
                        self.assertIn(key, params)
                        self.assertEqual(float(params[key]), float(value))

    def test_lee_sps_del_bloque_gmsk(self):
        path = self.copy_grc("blade", "rx")
        params = grc_sync.read_params(path, grc_sync.gmsk_block_id(path, "rx"))
        self.assertEqual(float(params["samples_per_symbol"]), 8.0)

    def test_bloque_inexistente_falla_con_mensaje(self):
        path = self.copy_grc("blade", "tx")
        with self.assertRaises(ValueError) as ctx:
            grc_sync.read_params(path, "no_existe")
        self.assertIn("no_existe", str(ctx.exception))


class TestNeedsSync(GrcSyncTestCase):
    def test_los_cuatro_flowgraphs_ya_estan_alineados(self):
        # Guarda contra regresión: si alguien edita un .grc a mano y lo deja fuera
        # de sync con config.py, este test lo denuncia.
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                with self.subTest(mode=mode, direction=direction):
                    path = radio_modes.flowgraph_path(mode, direction)
                    self.assertFalse(
                        grc_sync.needs_sync(path, mode, direction),
                        f"{path.name} no coincide con RADIO_PARAMS[{mode!r}]",
                    )

    def test_detecta_sample_rate_editada_a_mano(self):
        path = self.copy_grc("hackrf", "rx")
        current = grc_sync.format_value(config.RADIO_PARAMS["hackrf"]["bandwidth"])
        text = path.read_text().replace(f"<value>{current}</value>", "<value>10e6</value>")
        self.assertNotEqual(text, path.read_text())
        path.write_text(text)
        self.assertTrue(grc_sync.needs_sync(path, "hackrf", "rx"))

    def test_no_reporta_sync_si_ya_esta_alineado(self):
        path = self.copy_grc("blade", "tx")
        self.assertFalse(grc_sync.needs_sync(path, "blade", "tx"))


class TestSyncFlowgraph(GrcSyncTestCase):
    def test_sincroniza_parametros_de_rf(self):
        path = self.copy_grc("hackrf", "rx")
        params = dict(config.RADIO_PARAMS["hackrf"], freq=2.4e9, gain=25)
        self.assertTrue(grc_sync.sync_flowgraph(path, "hackrf", "rx", params=params))

        block_id = grc_sync.radio_block_id(path, "hackrf", "rx")
        written = grc_sync.read_params(path, block_id)
        self.assertEqual(float(written["freq0"]), 2.4e9)
        self.assertEqual(float(written["gain0"]), 25.0)
        # Lo que no se tocó sigue igual.
        self.assertEqual(float(written["bw0"]), config.RADIO_PARAMS["hackrf"]["bandwidth"])

    def test_recalcula_sps_si_cambia_la_tasa_de_muestreo(self):
        path = self.copy_grc("hackrf", "tx")
        params = dict(config.RADIO_PARAMS["hackrf"], sample_rate=4e6)
        self.assertTrue(grc_sync.sync_flowgraph(path, "hackrf", "tx", params=params))

        gmsk = grc_sync.read_params(path, grc_sync.gmsk_block_id(path, "tx"))
        self.assertEqual(float(gmsk["samples_per_symbol"]), 4.0)

    def test_es_idempotente(self):
        path = self.copy_grc("blade", "rx")
        params = dict(config.RADIO_PARAMS["blade"], freq=2.4e9)
        self.assertTrue(grc_sync.sync_flowgraph(path, "blade", "rx", params=params))
        first = path.read_text()
        self.assertFalse(grc_sync.sync_flowgraph(path, "blade", "rx", params=params))
        self.assertEqual(path.read_text(), first)

    def test_no_reescribe_si_no_cambia_nada(self):
        path = self.copy_grc("blade", "tx")
        before = path.read_text()
        self.assertFalse(grc_sync.sync_flowgraph(path, "blade", "tx"))
        self.assertEqual(path.read_text(), before)

    def test_no_duplica_parametros(self):
        path = self.copy_grc("blade", "rx")
        params = dict(config.RADIO_PARAMS["blade"], freq=2.4e9)
        grc_sync.sync_flowgraph(path, "blade", "rx", params=params)
        grc_sync.sync_flowgraph(path, "blade", "rx", params=params)
        radio_block_id = grc_sync.radio_block_id(path, "blade", "rx")
        keys = grc_sync.block_keys(path, radio_block_id)
        self.assertEqual(len(keys), len(set(keys)), "quedaron parámetros duplicados")

    def test_conserva_el_resto_del_archivo(self):
        path = self.copy_grc("blade", "rx")
        before = path.read_text()
        params = dict(config.RADIO_PARAMS["blade"], gain=55)
        grc_sync.sync_flowgraph(path, "blade", "rx", params=params)
        after = path.read_text()
        # Solo cambia la línea del parámetro tocado.
        self.assertEqual(len(before.splitlines()), len(after.splitlines()))
        diff = [b for b, a in zip(before.splitlines(), after.splitlines()) if b != a]
        self.assertEqual(len(diff), 1, f"cambió más de un parámetro: {diff}")

    def test_sincroniza_todos_los_modos_y_direcciones(self):
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                with self.subTest(mode=mode, direction=direction):
                    path = self.copy_grc(mode, direction)
                    params = dict(config.RADIO_PARAMS[mode], freq=2.46e9)
                    self.assertTrue(grc_sync.needs_sync(path, mode, direction, params=params))
                    self.assertTrue(grc_sync.sync_flowgraph(
                        path, mode, direction, params=params))
                    self.assertFalse(grc_sync.needs_sync(path, mode, direction, params=params))
                    block = grc_sync.read_params(
                        path, grc_sync.radio_block_id(path, mode, direction))
                    key = radio_modes.param_name(mode, direction, "freq")
                    self.assertEqual(float(block[key]), 2.46e9)

    def test_no_reescribe_un_valor_equivalente_con_otro_formato(self):
        # "3500000.0" y "3.5e6" son el mismo número: el .grc debe quedarse como está.
        path = self.copy_grc("hackrf", "tx")
        bandwidth = config.RADIO_PARAMS["hackrf"]["bandwidth"]
        current = grc_sync.format_value(bandwidth)
        other = repr(float(bandwidth))
        self.assertNotEqual(current, other)
        text = path.read_text().replace(f"<value>{current}</value>", f"<value>{other}</value>")
        path.write_text(text)
        self.assertFalse(grc_sync.sync_flowgraph(path, "hackrf", "tx"))
        self.assertIn(f"<value>{other}</value>", path.read_text())

    def test_ignora_params_solo_rx_en_tx(self):
        path = self.copy_grc("blade", "tx")
        params = dict(config.RADIO_PARAMS["blade"])
        self.assertFalse(grc_sync.sync_flowgraph(path, "blade", "tx", params=params))
        # dc_offset_mode / iq_balance_mode no existen en el sink de TX: se ignoran.
        self.assertNotIn("dc_offset_mode0", grc_sync.block_keys(
            path, grc_sync.radio_block_id(path, "blade", "tx")))


class TestSpsConsistencia(GrcSyncTestCase):
    def test_sps_invalido_falla_antes_de_tocar_el_archivo(self):
        path = self.copy_grc("blade", "rx")
        before = path.read_text()
        with self.assertRaises(ValueError):
            grc_sync.sync_flowgraph(path, "blade", "rx",
                                    params=dict(config.RADIO_PARAMS["blade"],
                                                sample_rate=3.5e6))
        self.assertEqual(path.read_text(), before)

    def test_todos_los_modos_terminan_con_sps_entero(self):
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                with self.subTest(mode=mode, direction=direction):
                    path = self.copy_grc(mode, direction)
                    gmsk = grc_sync.read_params(path, grc_sync.gmsk_block_id(path, direction))
                    expected = radio_modes.sps_for(mode)
                    self.assertEqual(float(gmsk["samples_per_symbol"]), float(expected))


if __name__ == "__main__":
    unittest.main()


class TestFiltroDeCanalSync(GrcSyncTestCase):
    """El filtro del RX lleva samp_rate/corte/transición derivados de config.py."""

    def test_channel_filter_params_derivados_de_la_tasa_de_simbolo(self):
        params = radio_modes.channel_filter_params(8e6, symbol_rate=1e6)
        self.assertEqual(params, {"samp_rate": 8e6, "cutoff_freq": 750e3, "width": 500e3})

    def test_detecta_el_filtro_desalineado(self):
        path = self.copy_grc("hackrf", "rx")
        edited = path.read_text().replace(
            "<value>7.5e5</value>", "<value>2e6</value>")
        self.assertNotEqual(edited, path.read_text())
        path.write_text(edited)
        self.assertTrue(grc_sync.needs_sync(path, "hackrf", "rx"))

    def test_sync_corrige_el_filtro_cuando_cambia_la_tasa(self):
        path = self.copy_grc("hackrf", "rx")
        params = dict(radio_modes.params_for("hackrf"), sample_rate=4e6)
        self.assertTrue(grc_sync.sync_flowgraph(path, "hackrf", "rx", params))
        values = grc_sync.read_params(path, grc_sync._filter_block_id(path.read_text()))
        self.assertEqual(float(values["samp_rate"]), 4e6)
        self.assertFalse(grc_sync.needs_sync(path, "hackrf", "rx", params))

    def test_tx_no_tiene_filtro_y_no_se_toca(self):
        path = self.copy_grc("hackrf", "tx")
        self.assertIsNone(grc_sync._filter_block_id(path.read_text()))
        self.assertFalse(grc_sync.sync_flowgraph(path, "hackrf", "tx"))


class TestIdleFillEmbebido(GrcSyncTestCase):
    """El epy_block de los TX lleva una copia de radio/gr_blocks/idle_fill.py."""

    def test_los_tx_llevan_el_codigo_del_modulo(self):
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                path = radio_modes.flowgraph_path(mode, "tx")
                text = path.read_text()
                block_id = grc_sync._epy_block_id(text)
                self.assertEqual(block_id, "idle_fill_0")
                self.assertEqual(grc_sync._epy_source_in(text, block_id, path.name),
                                 grc_sync.idle_fill_source())

    def test_los_rx_no_llevan_idle_fill(self):
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                text = radio_modes.flowgraph_path(mode, "rx").read_text()
                self.assertIsNone(grc_sync._epy_block_id(text))

    def test_detecta_y_corrige_un_codigo_desalineado(self):
        path = self.copy_grc("blade", "tx")
        path.write_text(path.read_text().replace("max_queue=32", "max_queue=99", 1))
        self.assertTrue(grc_sync.needs_sync(path, "blade", "tx"))
        self.assertTrue(grc_sync.sync_flowgraph(path, "blade", "tx"))
        self.assertFalse(grc_sync.needs_sync(path, "blade", "tx"))
        text = path.read_text()
        self.assertEqual(grc_sync._epy_source_in(text, "idle_fill_0", path.name),
                         grc_sync.idle_fill_source())

    def test_el_codigo_se_guarda_escapado_como_xml(self):
        import xml.etree.ElementTree as ET
        for mode in radio_modes.MODES:
            with self.subTest(mode=mode):
                ET.parse(radio_modes.flowgraph_path(mode, "tx"))
