"""Fuente de video sintética con la misma interfaz que :mod:`ffmpeg_video_source`.

Sirve para probar el enlace completo (paquetización, scheduler, ZMQ, TX, RF, RX)
sin depender de la webcam. Cada "frame" es un flujo H.264 Annex-B con los mismos
tipos de NALU que produce el encoder real (SPS, PPS, IDR y non-IDR), para que el
clasificador de prioridad y el scheduler reciban la misma mezcla.

El contenido es determinista: el mismo índice de frame produce siempre los mismos
bytes, así una prueba puede comparar TX y RX byte a byte.
"""

import time

from config import LECTURE_SIZE
from packets.nalu_parser import extract_nalus_chunk

START_CODE = b"\x00\x00\x00\x01"

# Cabecera NALU real: forbidden_zero_bit=0, nal_ref_idc, type.
#   0x67 -> SPS (type 7, nri 3),  0x68 -> PPS (type 8, nri 3)
#   0x65 -> IDR (type 5, nri 3),  0x41 -> non-IDR (type 1, nri 2)
NALU_HEADERS = {
    7: b"\x67",
    8: b"\x68",
    5: b"\x65",
    1: b"\x41",
}


def _payload(size, salt):
    """Relleno determinista y no trivial: una racha de zeros compressing en
    silencio puede demodularse como trama inválida y falsear el diagnóstico."""
    if size <= 0:
        return b""
    repeats = bytes((salt + i) % 251 + 1 for i in range(251))
    return (repeats * (size // 251 + 1))[:size]


class SyntheticVideoSource:
    """Genera un flujo H.264 Annex-B sintético a ritmo de `fps`.

    Misma interfaz que FfmpegVideoSource, con lo que capture.py la puede usar
    como sustituto sin cambios: read_chunk(), obtain_nalus_from_chunk() y close().
    """

    def __init__(self, frame_payload=1024, fps=30.0, lecture_size=LECTURE_SIZE):
        if frame_payload < 1:
            raise ValueError("frame_payload debe ser >= 1")
        if fps <= 0:
            raise ValueError("fps debe ser > 0")
        self.frame_payload = frame_payload
        self.fps = fps
        self.lecture_size = lecture_size
        self._frame_index = 0
        self._unread = bytearray()        # generado y aún no entregado en read_chunk
        self._stream_buffer = bytearray() # recibido y aún no parseado en NALUs
        self._next_deadline = time.monotonic()
        self._closed = False
        self.frames_emitted = 0

    def build_frame(self, index):
        """SPS + PPS + IDR + non-IDR, cada uno con start code de 4 bytes."""
        salt = index % 251
        parts = [START_CODE, NALU_HEADERS[7], _payload(32, salt)]
        parts += [START_CODE, NALU_HEADERS[8], _payload(8, salt + 7)]
        parts += [START_CODE, NALU_HEADERS[5],
                  _payload(self.frame_payload, salt + 13)]
        parts += [START_CODE, NALU_HEADERS[1],
                  _payload(self.frame_payload, salt + 29)]
        return b"".join(parts)

    def read_chunk(self):
        if self._closed:
            return None
        if not self._unread:
            self._emit_frame()
        take = min(self.lecture_size, len(self._unread))
        chunk = bytes(self._unread[:take])
        del self._unread[:take]
        return chunk or None

    def _emit_frame(self):
        # Mantiene el ritmo para no saturar el enlace con datos sintéticos.
        now = time.monotonic()
        if self._next_deadline > now:
            time.sleep(self._next_deadline - now)
        self._unread.extend(self.build_frame(self._frame_index))
        self._frame_index += 1
        self.frames_emitted += 1
        self._next_deadline = max(now, self._next_deadline) + 1.0 / self.fps

    def obtain_nalus_from_chunk(self, chunk):
        if chunk is None:
            return None
        self._stream_buffer.extend(chunk)
        nalus, remaining = extract_nalus_chunk(self._stream_buffer)
        # Lo que sobra se queda para el siguiente chunk (mismo criterio que la webcam).
        self._stream_buffer = self._stream_buffer[-remaining:] if remaining else bytearray()
        return nalus

    def close(self):
        self._closed = True
        self._unread = bytearray()
        self._stream_buffer = bytearray()
