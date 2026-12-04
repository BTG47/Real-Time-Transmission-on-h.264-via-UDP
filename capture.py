"""Estación A (TX): captura vídeo, lo codifica en H.264 y lo manda por el transporte.

Uso (desde la raíz del repo):
    python capture.py                               # webcam, sin límite (Ctrl+C para parar)
    python capture.py --source lavfi --seconds 30   # patrón de prueba de ffmpeg
    python capture.py --source camera --out logs/video_x/tx

Con TRANSPORT="radio" necesita el flowgraph de TX corriendo (radio/run_radio.py --tx).
--out guarda sent.h264 (lo que salió del codificador) y tx_stats.json.
"""

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

import config
from ffmpeg_video_source import FfmpegVideoSource, has_libx264
from radio.zmq_pdu_transport import NoPeerError
from synthetic_video_source import SyntheticVideoSource
from transport.pacer import Pacer
from transport.transport_factory import get_transport
from video_sender import make_fec_encoder, run_sender, write_stats


def make_video_source(kind, seconds=None, out_dir=None):
    """Elige la fuente de video: camera | lavfi | test.

    "lavfi" y "test" permiten ejercitar todo el enlace sin webcam; "test" son NALUs
    sintéticos deterministas (no decodificables), "lavfi" es H.264 real.
    """
    if kind in ("camera", "lavfi"):
        if not has_libx264():
            raise RuntimeError(
                "este ffmpeg no trae libx264 (¿ffmpeg-free de Fedora?): "
                "sudo dnf swap ffmpeg-free ffmpeg --allowerasing")
        dump = str(Path(out_dir) / "sent.h264") if out_dir else None
        log = str(Path(out_dir) / "ffmpeg.log") if out_dir else None
        return FfmpegVideoSource(kind, duration=seconds, dump_path=dump, stderr_path=log)
    if kind == "test":
        print(f"Fuente de video sintética: {config.SYNTHETIC_FRAME_PAYLOAD}B por NALU, "
              f"{config.SYNTHETIC_FPS:g} fps\n")
        return SyntheticVideoSource(frame_payload=config.SYNTHETIC_FRAME_PAYLOAD,
                                    fps=config.SYNTHETIC_FPS)
    raise ValueError(f"VIDEO_SOURCE={kind!r} no válido; usa 'camera', 'lavfi' o 'test'")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="capture.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", choices=("camera", "lavfi", "test"),
                        default=os.environ.get("VIDEO_SOURCE", config.VIDEO_SOURCE).strip().lower())
    parser.add_argument("--seconds", type=float, help="duración (por defecto, hasta Ctrl+C)")
    parser.add_argument("--out", help="directorio para sent.h264 y tx_stats.json")
    parser.add_argument("--air-bps", type=float, default=config.RADIO_AIR_BUDGET_BPS,
                        help="presupuesto de bits en el aire (0 = sin pacer)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.out:
        Path(args.out).mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    pacer = Pacer(args.air_bps) if args.air_bps and config.TRANSPORT == "radio" else None
    transport = get_transport()
    source = None
    stats = None
    rc = 0
    print(f"TX vídeo: fuente={args.source} transporte={config.TRANSPORT} "
          f"{config.VIDEO_WIDTH}x{config.VIDEO_HEIGHT}@{config.VIDEO_FPS} "
          f"{config.VIDEO_BITRATE_KBPS} kbps, aire {args.air_bps / 1e3:.0f} kbps, "
          f"FEC de paquetes {config.VIDEO_FEC_K}+{config.VIDEO_FEC_M}", flush=True)
    try:
        source = make_video_source(args.source, args.seconds, args.out)
        fec = make_fec_encoder() if config.TRANSPORT == "radio" else None
        stats = run_sender(source, transport, pacer=pacer, stop=stop, seconds=args.seconds,
                           fec=fec)
    except NoPeerError as error:
        # El PUSH de ZMQ se queda esperando si nadie conectó al PULL (el flowgraph de TX).
        print(f"\n{error}", file=sys.stderr)
        rc = 2
    except KeyboardInterrupt:
        print("Acabando el proceso...")
    except RuntimeError as error:
        print(f"\n{error}", file=sys.stderr)
        rc = 2
    finally:
        if source:
            source.close()
        transport.close()
    if stats is not None:
        scheduler = getattr(stats, "scheduler", None)
        print(stats.summary(scheduler, pacer), flush=True)
        if args.out:
            write_stats(Path(args.out) / "tx_stats.json", stats, scheduler, pacer,
                        extra={"source": args.source, "fec_k": config.VIDEO_FEC_K,
                               "fec_m": config.VIDEO_FEC_M, "width": config.VIDEO_WIDTH,
                               "height": config.VIDEO_HEIGHT, "fps": config.VIDEO_FPS,
                               "bitrate_kbps": config.VIDEO_BITRATE_KBPS})
    return rc


if __name__ == "__main__":
    sys.exit(main())
