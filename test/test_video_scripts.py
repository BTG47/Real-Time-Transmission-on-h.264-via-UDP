"""Scripts de estación (video_rx.sh, video_tx.sh, video_link.sh) e informe final."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def run(*args):
    return subprocess.run(list(args), cwd=ROOT, capture_output=True, text=True, timeout=120)


class TestScriptsEnSeco(unittest.TestCase):
    def test_rx_es_independiente_del_tx(self):
        out = run("./video_rx.sh", "--dry-run", "--seconds", "10", "--no-play", "--radio", "hackrf")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("radio/run_radio.py --rx", out.stdout)
        self.assertIn("video_receiver.py", out.stdout)
        self.assertIn("--no-play", out.stdout)
        self.assertIn("rx_mode: hackrf", out.stdout)
        self.assertNotIn("--tx", out.stdout)

    def test_tx_es_independiente_del_rx(self):
        out = run("./video_tx.sh", "--dry-run", "--source", "camera", "--radio", "blade")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("radio/run_radio.py --tx", out.stdout)
        self.assertIn("capture.py --source camera", out.stdout)
        self.assertIn("tx_mode: blade", out.stdout)
        self.assertNotIn("--rx", out.stdout)

    def test_fuente_invalida(self):
        out = run("./video_tx.sh", "--dry-run", "--source", "rtsp")
        self.assertEqual(out.returncode, 2)

    def test_link_encadena_rx_tx_e_informe(self):
        out = run("./video_link.sh", "--dry-run", "--seconds", "20")
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        rx = next(i for i, l in enumerate(lines) if l.startswith("receptor:"))
        tx = next(i for i, l in enumerate(lines) if l.startswith("emisor:"))
        self.assertLess(rx, tx)                     # escuchar primero
        self.assertIn("--seconds 50", lines[rx])    # el RX cubre el arranque del TX
        self.assertIn("video_report.py", out.stdout)

    def test_sintaxis_bash(self):
        for script in ("video_rx.sh", "video_tx.sh", "video_link.sh"):
            with self.subTest(script=script):
                self.assertEqual(run("bash", "-n", script).returncode, 0)


@unittest.skipUnless(HAS_FFMPEG, "hace falta ffmpeg")
class TestInforme(unittest.TestCase):
    def make_run(self, tmp, drop_frames=0):
        rx, tx = Path(tmp) / "rx", Path(tmp) / "tx"
        rx.mkdir(); tx.mkdir()
        encoder = "libx264" if "libx264" in run("ffmpeg", "-hide_banner", "-encoders").stdout else "mpeg4"
        if encoder != "libx264":
            self.skipTest("hace falta libx264")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
                        "-t", "2", "-c:v", "libx264", "-bsf:v", "h264_mp4toannexb", "-f", "h264",
                        str(tx / "sent.h264")], check=True, timeout=60)
        if drop_frames:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(tx / "sent.h264"), "-frames:v",
                            str(20 - drop_frames), "-c", "copy", "-f", "h264",
                            str(rx / "received.h264")], check=True, timeout=60)
        else:
            shutil.copy(tx / "sent.h264", rx / "received.h264")
        (rx / "rx_stats.json").write_text(json.dumps({"packets": 100, "expected": 101, "per_pct": 0.99,
                                                      "crc_fail": 1, "fec_fail": 0}))
        (tx / "tx_stats.json").write_text(json.dumps({"packets_sent": 101}))
        return rx, tx

    def test_solo_rx(self):
        from radio.video_report import build_report
        with tempfile.TemporaryDirectory() as tmp:
            rx, _tx = self.make_run(tmp)
            report = build_report(rx)
            self.assertEqual(report["rx_frames_decoded"], 20)
            self.assertNotIn("frame_loss_pct", report)
            self.assertTrue(report["verdict"].startswith("OK"))

    def test_rx_y_tx_sin_perdidas(self):
        from radio.video_report import build_report
        with tempfile.TemporaryDirectory() as tmp:
            rx, tx = self.make_run(tmp)
            report = build_report(rx, tx)
            self.assertEqual(report["frame_loss_pct"], 0.0)
            self.assertGreater(report["psnr_db"], 60)

    def test_frames_perdidos(self):
        from radio.video_report import build_report
        with tempfile.TemporaryDirectory() as tmp:
            rx, tx = self.make_run(tmp, drop_frames=5)
            report = build_report(rx, tx)
            self.assertEqual(report["frame_loss_pct"], 25.0)
            self.assertTrue(report["verdict"].startswith("DEGRADADO"))

    def test_sin_paquetes_es_sin_enlace(self):
        from radio.video_report import verdict
        self.assertTrue(verdict({"rx": {"packets": 0}}).startswith("SIN_ENLACE"))


if __name__ == "__main__":
    unittest.main()
