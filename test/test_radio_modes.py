import os
import sys
import unittest
from unittest import mock

import config
from radio import radio_modes
from radio.radio_modes import UnsupportedLinkError


class TestRegistry(unittest.TestCase):
    def test_modos_soportados(self):
        self.assertEqual(radio_modes.MODES, ("blade", "hackrf"))

    def test_cada_modo_tiene_bloque_radio_por_direccion(self):
        self.assertEqual(radio_modes.radio_block("blade", "tx"), "bladeRF_sink")
        self.assertEqual(radio_modes.radio_block("blade", "rx"), "bladeRF_source")
        self.assertEqual(radio_modes.radio_block("hackrf", "tx"), "osmosdr_sink")
        self.assertEqual(radio_modes.radio_block("hackrf", "rx"), "osmosdr_source")

    def test_args_de_osmosdr_por_modo(self):
        self.assertEqual(radio_modes.osdr_args("blade"), "bladerf")
        self.assertEqual(radio_modes.osdr_args("hackrf"), "hackrf=0")

    def test_flowgraphs_de_cada_modo_y_direccion_existen(self):
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                path = radio_modes.flowgraph_path(mode, direction)
                self.assertTrue(path.is_file(), f"falta el flowgraph {path}")

    def test_flowgraphs_generados_de_cada_modo_existen(self):
        # El .py que produce grcc se commitea: si falta, alguien no compiló o no commiteó.
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                path = radio_modes.generated_path(mode, direction)
                self.assertTrue(path.is_file(), f"falta el flowgraph generado {path}")

    def test_todo_modo_tiene_params_de_rf(self):
        for mode in radio_modes.MODES:
            self.assertIn(mode, config.RADIO_PARAMS)
            self.assertTrue(radio_modes.params_for(mode))

    def test_toda_clave_de_radio_params_tiene_nombre_grc_por_direccion(self):
        # Si se agrega una clave a RADIO_PARAMS sin mapear, el flowgraph quedaría
        # desalineado en silencio: debe fallar acá y no en la estación.
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                for key in config.RADIO_PARAMS[mode]:
                    self.assertTrue(
                        radio_modes.param_name(mode, direction, key),
                        f"falta mapear {mode}/{direction}/{key} a un param del .grc",
                    )


class TestValidate(unittest.TestCase):
    def test_modo_invalido_error_nombrando_validos(self):
        with self.assertRaises(ValueError) as ctx:
            radio_modes.validate_mode("rtl")
        self.assertIn("rtl", str(ctx.exception))
        self.assertIn("blade", str(ctx.exception))
        self.assertIn("hackrf", str(ctx.exception))

    def test_direccion_invalida_error(self):
        with self.assertRaises(ValueError) as ctx:
            radio_modes.radio_block("blade", "rx2")
        self.assertIn("rx2", str(ctx.exception))

    def test_combinaciones_validas(self):
        for tx_mode, rx_mode in (("blade", "blade"), ("blade", "hackrf"), ("hackrf", "blade")):
            radio_modes.validate_link(tx_mode, rx_mode)

    def test_hackrf_hackrf_no_soportado(self):
        with self.assertRaises(UnsupportedLinkError) as ctx:
            radio_modes.validate_link("hackrf", "hackrf")
        self.assertIn("hackrf", str(ctx.exception))

    def test_enlace_invalido_con_modo_desconocido(self):
        with self.assertRaises(ValueError):
            radio_modes.validate_link("blade", "etl")


class TestConfiguredMode(unittest.TestCase):
    def test_usa_config_por_defecto(self):
        with mock.patch.object(config, "TX_MODE", "hackrf"):
            self.assertEqual(radio_modes.configured_mode("tx"), "hackrf")

    def test_env_gana_sobre_config(self):
        env = {"RADIO_TX_MODE": "blade", "RADIO_RX_MODE": "hackrf"}
        with mock.patch.object(config, "TX_MODE", "hackrf"), \
             mock.patch.object(config, "RX_MODE", "blade"):
            self.assertEqual(radio_modes.configured_mode("tx", environ=env), "blade")
            self.assertEqual(radio_modes.configured_mode("rx", environ=env), "hackrf")

    def test_env_por_defecto_es_environ(self):
        with mock.patch.dict(os.environ, {"RADIO_RX_MODE": "hackrf"}), \
             mock.patch.object(config, "RX_MODE", "blade"):
            self.assertEqual(radio_modes.configured_mode("rx"), "hackrf")

    def test_env_con_modo_invalido_falla(self):
        with self.assertRaises(ValueError):
            radio_modes.configured_mode("rx", environ={"RADIO_RX_MODE": "rtl"})


class TestGmskSps(unittest.TestCase):
    def test_sps_20msps(self):
        self.assertEqual(radio_modes.gmsk_sps(20e6), 8)

    def test_sps_10msps_misma_tasa_de_simbolo(self):
        self.assertEqual(radio_modes.gmsk_sps(10e6), 4)

    def test_sps_desde_params_de_config(self):
        for mode in radio_modes.MODES:
            params = config.RADIO_PARAMS[mode]
            self.assertEqual(radio_modes.sps_for(mode), params["sample_rate"] / config.SYMBOL_RATE)

    def test_tasa_de_simbolo_consistente_entre_modos(self):
        # TX y RX pueden ser de radios distintos, pero deben demodular la misma tasa.
        rates = {
            mode: config.RADIO_PARAMS[mode]["sample_rate"] / radio_modes.gmsk_sps(
                config.RADIO_PARAMS[mode]["sample_rate"]
            )
            for mode in radio_modes.MODES
        }
        self.assertEqual(len(set(rates.values())), 1, rates)

    def test_muestra_no_entera_falla(self):
        with self.assertRaises(ValueError):
            radio_modes.gmsk_sps(3e6)

    def test_sps_menor_que_uno_falla(self):
        with self.assertRaises(ValueError):
            radio_modes.gmsk_sps(1e6)


class TestParamNames(unittest.TestCase):
    def test_blade_usa_nombres_grc_bladerf(self):
        self.assertEqual(radio_modes.param_name("blade", "rx", "freq"), "freq")
        self.assertEqual(radio_modes.param_name("blade", "rx", "bandwidth"), "bw")
        self.assertEqual(radio_modes.param_name("blade", "tx", "gain"), "gain0")

    def test_hackrf_usa_nombres_por_canal_de_osmosdr(self):
        self.assertEqual(radio_modes.param_name("hackrf", "rx", "freq"), "freq0")
        self.assertEqual(radio_modes.param_name("hackrf", "rx", "bandwidth"), "bw0")

    def test_clave_no_mapeada_falla(self):
        with self.assertRaises(ValueError) as ctx:
            radio_modes.param_name("hackrf", "tx", "if_gain")
        self.assertIn("if_gain", str(ctx.exception))


class TestNoGnuradioImport(unittest.TestCase):
    def test_importar_radio_modes_no_trae_gnuradio(self):
        # La suite corre sin GNU Radio ni hardware: el registry no debe importar
        # gnuradio/bladeRF/osmosdr al importarse.
        for name in ("gnuradio", "bladeRF", "osmosdr"):
            self.assertNotIn(name, sys.modules, f"{name} no debe importarse al cargar radio_modes")


if __name__ == "__main__":
    unittest.main()
