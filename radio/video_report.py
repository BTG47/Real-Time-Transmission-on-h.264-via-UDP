"""Informe de una corrida de vídeo por radio.

Solo con el directorio del RX (lo único disponible en la estación B si hay dos máquinas):
pérdida de paquetes por huecos de secuencia, tramas descartadas por CRC/FEC, goodput,
latencia y frames que el decodificador saca de received.h264.

Con el directorio del TX al lado (automático en una máquina; copiado a mano con dos):
pérdida de frames de vídeo (decodificados en RX frente a codificados en TX) y PSNR/SSIM
de received.h264 frente a sent.h264.

Uso:
    python radio/video_report.py logs/video_x/rx [logs/video_x/tx]
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

PER_OK_PCT = 2.0
FRAME_LOSS_OK_PCT = 5.0


def count_frames(path):
    """Frames que ffmpeg consigue decodificar (con ocultación de errores)."""
    if not Path(path).exists() or Path(path).stat().st_size == 0 or not shutil.which("ffprobe"):
        return 0
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-err_detect", "ignore_err", "-count_frames",
         "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0",
         str(path)], capture_output=True, text=True, timeout=300)
    text = result.stdout.strip().split(",")[0]
    return int(text) if text.isdigit() else 0


def decode_errors(path):
    """Líneas de error del decodificador: slices que faltan, referencias rotas..."""
    if not Path(path).exists() or not shutil.which("ffmpeg"):
        return None
    result = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"],
                            capture_output=True, text=True, timeout=300)
    return len([line for line in result.stderr.splitlines() if line.strip()])


def quality(received, sent):
    """PSNR y SSIM medios de received frente a sent (alineados por orden de frame).

    Si se pierden frames enteros la alineación se corre y la cifra baja de más: es una
    cota inferior, útil para comparar corridas, no una medida perceptual exacta.
    """
    if not shutil.which("ffmpeg"):
        return {}
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(received), "-i", str(sent), "-lavfi",
         "[0:v][1:v]psnr;[0:v][1:v]ssim", "-f", "null", "-"],
        capture_output=True, text=True, timeout=600)
    out = {}
    psnr = re.search(r"PSNR .*?average:([0-9.]+|inf)", result.stderr)
    ssim = re.search(r"SSIM .*?All:([0-9.]+)", result.stderr)
    if psnr:
        out["psnr_db"] = float(psnr.group(1)) if psnr.group(1) != "inf" else 99.0
    if ssim:
        out["ssim"] = float(ssim.group(1))
    return out


def build_report(rx_dir, tx_dir=None):
    rx_dir = Path(rx_dir)
    report = {"rx_dir": str(rx_dir)}
    stats_path = rx_dir / "rx_stats.json"
    if stats_path.exists():
        report["rx"] = json.loads(stats_path.read_text())
    received = rx_dir / "received.h264"
    report["rx_frames_decoded"] = count_frames(received)
    report["rx_decode_errors"] = decode_errors(received)
    if tx_dir:
        tx_dir = Path(tx_dir)
        report["tx_dir"] = str(tx_dir)
        tx_stats = tx_dir / "tx_stats.json"
        if tx_stats.exists():
            report["tx"] = json.loads(tx_stats.read_text())
        sent = tx_dir / "sent.h264"
        sent_frames = count_frames(sent)
        report["tx_frames_encoded"] = sent_frames
        if sent_frames:
            lost = max(sent_frames - report["rx_frames_decoded"], 0)
            report["frame_loss_pct"] = round(100 * lost / sent_frames, 2)
            if report["rx_frames_decoded"]:
                report.update(quality(received, sent))
    report["verdict"] = verdict(report)
    return report


def verdict(report):
    rx = report.get("rx") or {}
    if not rx.get("packets"):
        return "SIN_ENLACE: no llegó ningún paquete de vídeo"
    per = rx.get("per_pct") or 0.0
    frame_loss = report.get("frame_loss_pct")
    if per <= PER_OK_PCT and (frame_loss is None or frame_loss <= FRAME_LOSS_OK_PCT):
        return f"OK: PER {per}%" + (f", frames perdidos {frame_loss}%" if frame_loss is not None else "")
    return (f"DEGRADADO: PER {per}%" + (f", frames perdidos {frame_loss}%" if frame_loss is not None else "")
            + f" (umbral PER {PER_OK_PCT}%, frames {FRAME_LOSS_OK_PCT}%)")


def print_report(report, out=sys.stdout):
    rx = report.get("rx") or {}
    tx = report.get("tx") or {}
    print("=== INFORME DE VÍDEO POR RADIO ===", file=out)
    if tx:
        print(f"TX: {tx.get('packets_sent')} paquetes, {tx.get('goodput_kbps')} kbps de vídeo, "
              f"{tx.get('air_kbps')} kbps en el aire, descartados por el scheduler "
              f"{tx.get('scheduler_dropped')}", file=out)
    if rx:
        print(f"RX: {rx.get('packets')}/{rx.get('expected')} paquetes, PER {rx.get('per_pct')}%, "
              f"CRC {rx.get('crc_fail')} / FEC {rx.get('fec_fail')} descartadas, "
              f"{rx.get('goodput_kbps')} kbps, latencia p50 {rx.get('latency_ms_p50')} ms "
              f"p95 {rx.get('latency_ms_p95')} ms", file=out)
    frames = f"frames decodificados {report.get('rx_frames_decoded')}"
    if "tx_frames_encoded" in report:
        frames += f" de {report['tx_frames_encoded']} ({report.get('frame_loss_pct')}% perdidos)"
    print(frames + f", errores del decodificador {report.get('rx_decode_errors')}", file=out)
    if "psnr_db" in report:
        print(f"calidad: PSNR {report['psnr_db']:.1f} dB, SSIM {report.get('ssim', 0):.3f}", file=out)
    print(f"VEREDICTO: {report['verdict']}", file=out)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="video_report.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("rx_dir")
    parser.add_argument("tx_dir", nargs="?")
    args = parser.parse_args(argv)
    report = build_report(args.rx_dir, args.tx_dir)
    print_report(report)
    target = Path(args.rx_dir).parent / "report.json" if args.tx_dir else Path(args.rx_dir) / "report.json"
    target.write_text(json.dumps(report, indent=2))
    return 0 if report["verdict"].startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
