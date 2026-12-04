# EL objetivo de este código es obtener el flujo de bytes
# Y con este flujo pasarlo a chunks comprobados
import shlex
import subprocess

import config
from config import LECTURE_SIZE
from packets.nalu_parser import extract_nalus_chunk


def x264_args(bitrate_kbps=None, fps=None, keyint=None, slice_max_size=None):
    """Opciones de libx264 para un enlace sin canal de retorno (docs/understanding/14).

    - baseline + zerolatency: sin B-frames ni lookahead, cada frame sale en cuanto se codifica.
    - CBR con VBV de medio segundo: el pacer del aire no puede absorber picos grandes.
    - intra-refresh: en vez de IDR enormes cada keyint, una columna intra que barre la imagen;
      un receptor que llega tarde (o pierde tramas) se recupera en keyint frames.
    - repeat-headers: SPS/PPS con cada keyframe, para engancharse a mitad del flujo.
    - slice-max-size: un slice cabe en un datagrama de radio, así una trama perdida solo
      estropea un trozo de un frame y no hay fragmentación.
    - aud: un delimitador (NAL 9, 2 bytes) al empezar cada frame. Si se pierde el primer
      slice de un frame, el decodificador sigue sabiendo dónde empieza el siguiente (sin él
      se inventaba frames de más y el PSNR del informe salía desalineado).
    """
    bitrate = int(bitrate_kbps if bitrate_kbps is not None else config.VIDEO_BITRATE_KBPS)
    fps = fps if fps is not None else config.VIDEO_FPS
    keyint = int(keyint if keyint is not None else config.VIDEO_KEYINT)
    if slice_max_size is None:
        slice_max_size = config.RADIO_DATAGRAM_BYTES - config.REAL_HEADER_SIZE
    params = (f"slice-max-size={int(slice_max_size)}:intra-refresh=1:keyint={keyint}:"
              f"min-keyint={keyint}:repeat-headers=1:scenecut=0:aud=1")
    return [
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-profile:v", "baseline", "-pix_fmt", "yuv420p",
        "-b:v", f"{bitrate}k", "-maxrate", f"{bitrate}k", "-bufsize", f"{max(bitrate // 2, 1)}k",
        "-r", f"{fps:g}", "-x264-params", params,
    ]


def ffmpeg_command(kind, width=None, height=None, fps=None, duration=None, **x264):
    """argv de ffmpeg que produce H.264 Annex-B por stdout.

    kind: "camera" (webcam v4l2) o "lavfi" (patrón de prueba de ffmpeg, determinista).
    """
    width = int(width if width is not None else config.VIDEO_WIDTH)
    height = int(height if height is not None else config.VIDEO_HEIGHT)
    fps = fps if fps is not None else config.VIDEO_FPS
    if kind == "camera":
        source = shlex.split(config.VIDEO_CAMERA_INPUT) + ["-i", config.VIDEO_CAMERA_DEVICE]
    elif kind == "lavfi":
        pattern = f"{config.VIDEO_LAVFI_PATTERN}=size={width}x{height}:rate={fps:g}"
        # -re: el patrón sale a ritmo real, como una cámara.
        source = ["-re", "-f", "lavfi", "-i", pattern]
    else:
        raise ValueError(f"fuente de ffmpeg desconocida: {kind!r} (camera|lavfi)")
    limit = ["-t", f"{duration:g}"] if duration else []
    scale = ["-vf", f"scale={width}:{height},fps={fps:g}"]
    return (["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin"] + source
            + limit + scale + x264_args(fps=fps, **x264) + ["-f", "h264", "pipe:1"])


def has_libx264(ffmpeg="ffmpeg"):
    """True si el ffmpeg instalado trae libx264 (el ffmpeg-free de Fedora no)."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return " libx264 " in out


class FfmpegVideoSource():
    def __init__(self, kind="camera", duration=None, dump_path=None, stderr_path=None, **x264):
        self.command = ffmpeg_command(kind, duration=duration, **x264)
        self._stderr = open(stderr_path, "wb") if stderr_path else subprocess.DEVNULL
        self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=self._stderr)
        self.stream_buffer = bytearray()
        self.remain_buffer = 0
        self.stdout = None
        # Copia del flujo tal cual sale del codificador: la referencia para medir la
        # pérdida de frames y la calidad (PSNR/SSIM) en el receptor.
        self._dump = open(dump_path, "wb") if dump_path else None

    # Nota, esta función se va a estar ejecutando dentro de un while en el código capture
    def read_chunk(self):
        if self.stdout is None:
            self.stdout = self.process.stdout
            if self.stdout is None:
                raise RuntimeError("Failed to open process stdout")

        chunk = self.stdout.read1(LECTURE_SIZE) if hasattr(self.stdout, "read1") \
            else self.stdout.read(LECTURE_SIZE)
        if not chunk:
            return None
        if self._dump is not None:
            self._dump.write(chunk)
        return chunk

    def obtain_nalus_from_chunk(self, chunk):
        if chunk is None:
            return None
        # process chunk (append to buffer)
        self.stream_buffer.extend(chunk)
        nalus, remain_buffer = extract_nalus_chunk(self.stream_buffer)
        # Obtener el resto del buffer cortando la lista hasta la última posible nalu
        self.stream_buffer = self.stream_buffer[-remain_buffer:] if remain_buffer else bytearray()

        return nalus

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self._dump is not None:
            self._dump.close()
            self._dump = None
        if self._stderr is not subprocess.DEVNULL:
            self._stderr.close()
