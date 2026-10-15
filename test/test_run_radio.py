import contextlib
import io
import os
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

import config
import radio.run_radio as run_radio
from radio import grc_sync, radio_modes


class RunRadioTestCase(unittest.TestCase):
    """Cada test trabaja sobre copias de los .grc/.py en un directorio temporal."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)

        # Los tests no pueden depender de los valores por defecto de config.py:
        # si alguien cambia TX_MODE/RX_MODE, los tests que nombran archivos
        # concretos (p. ej. el generado del RX) empiezan a fallar sin que el
        # código bajo prueba haya cambiado nada. Fijamos los dos modos y
        # neutralizamos los overrides del entorno para que el enlace bajo prueba
        # sea siempre blade→hackrf.
        for attr, value in (("TX_MODE", "blade"), ("RX_MODE", "hackrf")):
            patcher = mock.patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env_patcher = mock.patch.dict(os.environ)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for env_var in radio_modes.MODE_ENV_VAR.values():
            os.environ.pop(env_var, None)

        self.real_flowgraph_path = radio_modes.flowgraph_path
        self.real_generated_path = radio_modes.generated_path
        patcher = mock.patch.object(
            radio_modes, "flowgraph_path",
            side_effect=lambda m, d: self.tmp / f"{m}_{d}.grc")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            radio_modes, "generated_path",
            side_effect=lambda m, d: self.tmp / f"{m}_{d}.py")
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_grcs(self):
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                (self.tmp / f"{mode}_{direction}.grc").write_text(
                    self.real_flowgraph_path(mode, direction).read_text())

    def make_generated(self, mode, direction, marker="generated"):
        path = self.tmp / f"{mode}_{direction}.py"
        path.write_text(f"# {marker}\n")
        return path

    def touch(self, path, when):
        os.utime(path, (when, when))


class TestPlan(RunRadioTestCase):
    def test_usa_los_modos_de_config(self):
        plan = run_radio.build_plan(["--tx"], {})
        self.assertEqual(plan.direction, "tx")
        self.assertEqual(plan.tx_mode, config.TX_MODE)
        self.assertEqual(plan.rx_mode, config.RX_MODE)

    def test_respeta_los_overrides_de_entorno(self):
        plan = run_radio.build_plan(["--rx"], {"RADIO_RX_MODE": "hackrf"})
        self.assertEqual(plan.rx_mode, "hackrf")

    def test_check_no_tiene_direccion(self):
        plan = run_radio.build_plan(["--check"], {})
        self.assertIsNone(plan.direction)
        self.assertEqual(plan.action, "check")

    def test_tx_y_rx_son_mutuamente_excluyentes(self):
        with self.assertRaises(run_radio.UsageError):
            run_radio.build_plan(["--tx", "--rx"], {})

    def test_check_no_se_combina_con_tx_ni_rx(self):
        with self.assertRaises(run_radio.UsageError):
            run_radio.build_plan(["--check", "--tx"], {})

    def test_debug_es_un_atajo_de_radigo_debug(self):
        plan = run_radio.build_plan(["--tx", "--debug"], {})
        self.assertTrue(plan.debug)
        self.assertEqual(plan.direction, "tx")

    def test_debug_tambien_admite_check(self):
        self.assertTrue(run_radio.build_plan(["--check", "--debug"], {}).debug)

    def test_debug_por_defecto_esta_apagado(self):
        self.assertFalse(run_radio.build_plan(["--tx"], {}).debug)
        self.assertFalse(run_radio.build_plan(["--check"], {}).debug)

    def test_ninguna_accion_por_defecto_es_check(self):
        self.assertEqual(run_radio.build_plan([], {}).action, "check")

    def test_enlace_hackrf_hackrf_se_rechaza(self):
        with self.assertRaises(run_radio.LinkError):
            run_radio.build_plan(["--tx"], {"RADIO_TX_MODE": "hackrf",
                                            "RADIO_RX_MODE": "hackrf"})

    def test_enlace_blade_hackrf_se_acepta(self):
        plan = run_radio.build_plan(["--tx"], {"RADIO_TX_MODE": "blade",
                                               "RADIO_RX_MODE": "hackrf"})
        self.assertEqual((plan.tx_mode, plan.rx_mode), ("blade", "hackrf"))

    def test_modo_invalido_falla_con_mensaje(self):
        with self.assertRaises(run_radio.LinkError) as ctx:
            run_radio.build_plan(["--tx"], {"RADIO_TX_MODE": "sdr"})
        self.assertIn("sdr", str(ctx.exception))

    def test_es_enlace_soportado_si_esta_en_la_matriz(self):
        plan = run_radio.build_plan(["--rx"], {"RADIO_TX_MODE": "hackrf",
                                               "RADIO_RX_MODE": "blade"})
        self.assertTrue(plan.supported)


class TestCheck(RunRadioTestCase):
    def setUp(self):
        super().setUp()
        self.make_grcs()
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                grc = self.tmp / f"{mode}_{direction}.grc"
                generated = self.make_generated(mode, direction)
                self.touch(grc, 1000)
                self.touch(generated, 2000)

    def test_sin_problemas_devuelve_lista_vacia(self):
        problems = run_radio.check("blade", "hackrf")
        self.assertEqual(problems, [])

    def test_detecta_grc_desalineado_con_config(self):
        path = self.tmp / "hackrf_rx.grc"
        current = grc_sync.format_value(config.RADIO_PARAMS["hackrf"]["freq"])
        path.write_text(path.read_text().replace(
            f"<value>{current}</value>", "<value>2.4e9</value>"))
        problems = run_radio.check("blade", "hackrf")
        self.assertTrue(any("rx" in p and "sync" in p.lower() for p in problems), problems)

    def test_detecta_py_generado_mas_viejo_que_el_grc(self):
        grc = self.tmp / "hackrf_rx.grc"
        generated = self.tmp / "hackrf_rx.py"
        self.touch(grc, 3000)
        self.touch(generated, 2000)
        problems = run_radio.check("blade", "hackrf")
        self.assertTrue(any("hackrf_rx.py" in p for p in problems), problems)

    def test_detecta_py_generado_inexistente(self):
        (self.tmp / "blade_tx.py").unlink()
        problems = run_radio.check("blade", "hackrf")
        self.assertTrue(any("blade_tx.py" in p for p in problems), problems)

    def test_detecta_frecuencias_distintas_entre_tx_y_rx(self):
        original = config.RADIO_PARAMS["hackrf"]["freq"]
        self.addCleanup(config.RADIO_PARAMS["hackrf"].__setitem__, "freq", original)
        config.RADIO_PARAMS["hackrf"]["freq"] = 2.4e9
        problems = run_radio.check("blade", "hackrf")
        self.assertTrue(any("frecuencia" in p.lower() for p in problems), problems)

    def test_reporta_sps_inconsistente(self):
        original = config.RADIO_PARAMS["hackrf"]["sample_rate"]
        self.addCleanup(config.RADIO_PARAMS["hackrf"].__setitem__, "sample_rate", original)
        config.RADIO_PARAMS["hackrf"]["sample_rate"] = 15e6   # sps no entero
        problems = run_radio.check("blade", "hackrf")
        self.assertTrue(any("sps" in p.lower() for p in problems), problems)

    def test_el_check_no_ejecuta_nada(self):
        with mock.patch.object(subprocess, "run") as run:
            run_radio.check("blade", "hackrf")
        run.assert_not_called()

    def test_el_check_no_escribe_en_los_grc(self):
        before = {p.name: p.read_text() for p in self.tmp.glob("*.grc")}
        run_radio.check("blade", "hackrf")
        self.assertEqual(before, {p.name: p.read_text() for p in self.tmp.glob("*.grc")})

    def test_todos_los_enlaces_soportados_pasan_el_check(self):
        for tx_mode in radio_modes.MODES:
            for rx_mode in radio_modes.MODES:
                if (tx_mode, rx_mode) not in radio_modes.SUPPORTED_LINKS:
                    continue
                with self.subTest(tx=tx_mode, rx=rx_mode):
                    self.assertEqual(run_radio.check(tx_mode, rx_mode), [])


class TestPrepare(RunRadioTestCase):
    def setUp(self):
        super().setUp()
        self.make_grcs()

    def test_sincroniza_y_compila_cuando_falta_el_py(self):
        path = self.tmp / "blade_tx.py"
        self.assertFalse(path.exists())
        with mock.patch.object(subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            compiled = run_radio.prepare("blade", "tx")
        self.assertTrue(compiled)
        command = run.call_args[0][0]
        self.assertIn(str(self.tmp / "blade_tx.grc"), command)
        self.assertIn(str(self.tmp), command)
        self.assertEqual(command[0], run_radio.find_grcc())

    def test_no_recompila_si_el_py_ya_esta_al_dia(self):
        grc = self.tmp / "blade_tx.grc"
        generated = self.make_generated("blade", "tx")
        self.touch(grc, 1000)
        self.touch(generated, 2000)
        with mock.patch.object(subprocess, "run") as run:
            compiled = run_radio.prepare("blade", "tx")
        self.assertFalse(compiled)
        run.assert_not_called()

    def test_recompila_si_el_grc_es_mas_nuevo(self):
        grc = self.tmp / "hackrf_rx.grc"
        generated = self.make_generated("hackrf", "rx")
        self.touch(grc, 3000)
        self.touch(generated, 2000)
        with mock.patch.object(subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            self.assertTrue(run_radio.prepare("hackrf", "rx"))
        run.assert_called_once()

    def test_sync_revierte_una_edicion_manual_del_grc(self):
        path = self.tmp / "blade_tx.grc"
        current = grc_sync.format_value(config.RADIO_PARAMS["blade"]["freq"])
        path.write_text(path.read_text().replace(
            f"<value>{current}</value>", "<value>2.4e9</value>"))
        original = config.RADIO_PARAMS["blade"]["freq"]
        self.addCleanup(config.RADIO_PARAMS["blade"].__setitem__, "freq", original)
        config.RADIO_PARAMS["blade"]["freq"] = 2.43e9
        with mock.patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            run_radio.prepare("blade", "tx")
        radio = grc_sync.read_params(
            path, grc_sync.radio_block_id(path, "blade", "tx"))
        self.assertEqual(float(radio["freq"]), 2.43e9)
        run.assert_called_once()

    def test_error_de_compilacion_lleva_el_codigo_de_salida(self):
        with mock.patch.object(subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=3, stdout="", stderr="boom")
            with self.assertRaises(run_radio.CompileError) as ctx:
                run_radio.prepare("blade", "tx")
        self.assertEqual(ctx.exception.code, 3)

    def test_grcc_no_encontrado_da_instrucciones(self):
        with mock.patch.object(run_radio, "find_grcc", return_value=None):
            with self.assertRaises(run_radio.CompileError) as ctx:
                run_radio.prepare("blade", "tx")
        self.assertIn("GRCC", str(ctx.exception))


class TestRun(RunRadioTestCase):
    def setUp(self):
        super().setUp()
        self.make_grcs()

    def test_ejecuta_el_py_del_modo_indicado(self):
        with mock.patch.object(run_radio, "prepare") as prepare, \
                mock.patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=0)
            code = run_radio.run("hackrf", "tx")
        prepare.assert_called_once_with("hackrf", "tx", None)
        command = run.call_args[0][0]
        self.assertEqual(Path(command[1]), self.tmp / "hackrf_tx.py")
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(code, 0)

    def test_propaga_el_codigo_de_salida_del_flowgraph(self):
        with mock.patch.object(run_radio, "prepare"), \
                mock.patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            run.return_value = mock.Mock(returncode=7)
            self.assertEqual(run_radio.run("blade", "rx"), 7)

    def test_no_ejecuta_si_la_compilacion_falla(self):
        with mock.patch.object(run_radio, "prepare",
                               side_effect=run_radio.CompileError("boom", 4)), \
                mock.patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_radio.run("blade", "tx"), 4)
        run.assert_not_called()


class TestMain(RunRadioTestCase):
    def setUp(self):
        super().setUp()
        self.make_grcs()
        for mode in radio_modes.MODES:
            for direction in radio_modes.DIRECTIONS:
                grc = self.tmp / f"{mode}_{direction}.grc"
                generated = self.make_generated(mode, direction)
                self.touch(grc, 1000)
                self.touch(generated, 2000)

    def test_check_sin_problemas_devuelve_cero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_radio.main(["--check"]), 0)

    def test_check_con_problemas_devuelve_uno(self):
        # Borra el generado del RX efectivo: es el archivo que --check inspecciona.
        radio_modes.generated_path(config.RX_MODE, "rx").unlink()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_radio.main(["--check"]), 1)

    def test_check_con_problemas_por_generado_faltante_lo_dice(self):
        radio_modes.generated_path(config.RX_MODE, "rx").unlink()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            run_radio.main(["--check"])
        self.assertIn(f"falta el generado {config.RX_MODE}_rx.py", stderr.getvalue())

    def test_tx_delega_en_run(self):
        with mock.patch.object(run_radio, "run", return_value=0) as run:
            self.assertEqual(run_radio.main(["--tx"]), 0)
        self.assertEqual(run.call_args[0], (config.TX_MODE, "tx"))

    def test_rx_delega_en_run_con_el_modo_de_rx(self):
        with mock.patch.object(run_radio, "run", return_value=0) as run:
            self.assertEqual(run_radio.main(["--rx"]), 0)
        self.assertEqual(run.call_args[0], (config.RX_MODE, "rx"))

    def test_uso_incorrecto_devuelve_dos(self):
        self.assertEqual(run_radio.main(["--tx", "--rx"]), 2)

    def test_enlace_no_soportado_devuelve_uno(self):
        with mock.patch.dict(os.environ, {"RADIO_TX_MODE": "hackrf",
                                           "RADIO_RX_MODE": "hackrf"}, clear=False), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_radio.main(["--tx"]), 1)

    def test_modo_invalido_devuelve_uno(self):
        with mock.patch.dict(os.environ, {"RADIO_TX_MODE": "sdr"}, clear=False), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_radio.main(["--check"]), 1)

    def test_imprime_el_resumen_del_check(self):
        buffer = mock.MagicMock()
        with mock.patch("builtins.print", buffer):
            run_radio.main(["--check"])
        printed = " ".join(str(c) for c in buffer.call_args_list)
        self.assertIn(config.TX_MODE, printed)
        self.assertIn(config.RX_MODE, printed)


if __name__ == "__main__":
    unittest.main()
