import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Ejecuta el script sin disparar main(): aísla la fase de imports, que es donde
# fallaba cuando el script se lanzaba desde dentro de radio/.
PROBE = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='probe')"


def run_script_from(cwd):
    script = REPO_ROOT / "radio" / "reciever_radio.py"
    return subprocess.run([sys.executable, "-c", PROBE, str(script)],
                          cwd=str(cwd), capture_output=True, text=True)


class TestRecieverRadioSmoke(unittest.TestCase):
    def test_modulo_importa_y_compila(self):
        result = subprocess.run([sys.executable, "-m", "py_compile", "radio/reciever_radio.py"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        import radio.reciever_radio  # noqa: F401

    def test_importa_como_script_desde_la_raiz_del_repo(self):
        result = run_script_from(REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_importa_como_script_desde_dentro_de_radio(self):
        # Regresión: con cwd=radio/, `import radio.zmq_pdu_receiver` no resolvía
        # porque la raíz del repo no estaba en sys.path → ModuleNotFoundError.
        result = run_script_from(REPO_ROOT / "radio")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bootstrap_no_duplica_la_raiz_en_sys_path(self):
        probe = ("import runpy, sys; "
                 "runpy.run_path(sys.argv[1], run_name='probe'); "
                 "print(sys.path.count(sys.argv[2]))")
        result = subprocess.run(
            [sys.executable, "-c", probe, str(REPO_ROOT / "radio" / "reciever_radio.py"),
             str(REPO_ROOT)], cwd=str(REPO_ROOT / "radio"),
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "1")


if __name__ == "__main__":
    unittest.main()
