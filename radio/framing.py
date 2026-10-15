"""Framing de la capa física: cabecera + payload, tal como espera el RX.

Por qué existe esto en Python y no con un bloque de GNU Radio
-------------------------------------------------------------
El flowgraph de TX usaba ``digital.protocol_formatter_bb``, que es lo que
sugiere el nombre, pero ese bloque **descarta el payload**. Su ``work()``
solo escribe la cabecera, mientras que el ``tagged_stream_block`` que lo
envuelve consume el PDU entero:

    gnuradio-runtime/lib/tagged_stream_block.cc  -> consume(d_n_input_items_reqd[i])
    gr-digital/lib/protocol_formatter_bb_impl.cc -> memcpy(out, data, len) con len = 12

Comprobado empíricamente: un PDU de 23 B salía como 12 B (solo cabecera) y el
modulador nunca veía un byte de vídeo. Por eso el enlace se caía siempre.

Aquí se arma la trama completa, que es lo que el correlator del RX ya sabe
deshacer: access code, dos campos de 16 bits con la longitud del payload, y
después el payload. ``header_format_default`` escribe la longitud dos veces
(``add_field16(nbytes_in)`` dos veces seguidas), así que aquí se replica ese
layout para que el RX no cambie.
"""

import functools
import struct
import zlib

# Cabecera que genera digital.header_format_default(ac, threshold, bps):
#   access code de 64 bits + uint16(nbytes_in) + uint16(nbytes_in)
# Es el mismo que correlaciona el RX (digital.packet_utils.default_access_code).
DEFAULT_ACCESS_CODE_BITS = (
    "1010110011011101101001001110001011110010100011000010000011111100"
)

ACCESS_CODE_NBYTES = len(DEFAULT_ACCESS_CODE_BITS) // 8
LENGTH_NBYTES = 2
HEADER_NBYTES = ACCESS_CODE_NBYTES + 2 * LENGTH_NBYTES  # 8 + 2 + 2 = 12

# Relleno tras el payload. El modulador GMSK es causal: el pulso gaussiano de los
# últimos símbolos solo sale cuando llegan símbolos nuevos. En ráfagas (la trama va
# sola, con silencio detrás) esa cola se pierde y los 1–2 últimos bits del payload
# llegan corruptos aunque no haya ruido (medido en docs/understanding/13). Un byte
# de relleno la deja salir; el RX lo ignora porque el header declara la longitud.
TAIL_PAD_BYTE = 0xAA
TAIL_PAD_BYTES = 1

# Preámbulo delante del access code: 0x55 = 0101..., la secuencia con más
# transiciones, la que mejor entrena la recuperación de reloj (M&M) del RX antes
# de que llegue el access code. En TX continuo el reloj ya viene enganchado por el
# relleno PN9; el preámbulo cubre la primera trama tras un hueco o una pérdida de enganche.
PREAMBLE_BYTE = 0x55
PREAMBLE_NBYTES = 4

# CRC32 (zlib, big-endian) dentro del payload que declara la longitud: el
# correlator del RX lo entrega junto al payload y el receptor lo comprueba. Sin
# él, un bit erróneo llega al decodificador de vídeo sin que nadie lo note.
CRC_NBYTES = 4

# FEC Reed-Solomon sobre payload + CRC: bloques de hasta 255 bytes con
# `fec_nsym` bytes de paridad cada uno. Corrige hasta fec_nsym/2 bytes por bloque;
# el CRC detecta lo que el RS no pueda (o corrija mal). Por defecto el de config.
RS_BLOCK = 255


def default_fec_nsym() -> int:
    import config
    return int(getattr(config, "LINK_FEC_NSYM", 0))


# El campo de longitud es de 16 bits y cubre payload + CRC (+ paridad), así que un
# payload mayor no cabe en una trama. El packetizer ya divide los NALU en
# datagramas mucho más pequeños, así que esto es una red de seguridad.
MAX_PAYLOAD = 0xFFFF - CRC_NBYTES


class FramingError(ValueError):
    """El payload no cabe en el campo de longitud de 16 bits del header."""


class CrcError(FramingError):
    """El CRC32 de la trama recibida no coincide: hay bits erróneos."""


class FecError(FramingError):
    """El Reed-Solomon no pudo corregir la trama: demasiados bytes erróneos."""


_CODECS = {}


def _rs_module():
    """creedsolo (extensión C, ~4x más rápida) si está; si no, reedsolo puro. Mismo código."""
    try:
        import creedsolo
        return creedsolo
    except ImportError:
        pass
    try:
        import reedsolo
        return reedsolo
    except ImportError as error:
        raise FramingError(
            "LINK_FEC_NSYM > 0 necesita reedsolo: sudo dnf install python3-reedsolo "
            "(o pip install -r requirements-radio.txt)") from error


def _codec(nsym):
    """RSCodec cacheado por número de símbolos de paridad."""
    if nsym not in _CODECS:
        _CODECS[nsym] = _rs_module().RSCodec(nsym, nsize=RS_BLOCK)
    return _CODECS[nsym]


def fec_encode(data: bytes, nsym: int) -> bytes:
    """data + paridad RS intercalada por bloques de 255 (nsym=0: igual)."""
    if nsym <= 0:
        return bytes(data)
    return bytes(_codec(nsym).encode(bytearray(data)))


def fec_decode(data: bytes, nsym: int) -> bytes:
    """Inverso de fec_encode: corrige y quita la paridad. FecError si no puede."""
    if nsym <= 0:
        return bytes(data)
    try:
        decoded = _codec(nsym).decode(bytearray(data))[0]
    except _rs_module().ReedSolomonError as error:
        raise FecError(f"RS({RS_BLOCK},{RS_BLOCK - nsym}) no corrige: {error}") from error
    return bytes(decoded)


def fec_encoded_size(nbytes: int, nsym: int) -> int:
    """Tamaño de fec_encode() para nbytes de entrada."""
    if nsym <= 0:
        return nbytes
    data_per_block = RS_BLOCK - nsym
    return nbytes + nsym * -(-nbytes // data_per_block)


def access_code_bytes(access_code_bits: str = DEFAULT_ACCESS_CODE_BITS) -> bytes:
    """Convierte el access code en bits al prefijo de 8 bytes de la trama."""
    if len(access_code_bits) % 8:
        raise FramingError(
            f"el access code debe ser múltiplo de 8 bits, "
            f"se dieron {len(access_code_bits)}")
    try:
        return bytes(int(access_code_bits[i:i + 8], 2)
                     for i in range(0, len(access_code_bits), 8))
    except ValueError as error:
        raise FramingError(
            f"access code no binario: {access_code_bits!r}") from error


def append_crc(payload: bytes) -> bytes:
    """payload + CRC32 big-endian de 4 bytes."""
    return bytes(payload) + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def check_and_strip_crc(data: bytes) -> bytes:
    """Inverso de append_crc: comprueba el CRC32 y devuelve el payload.

    Es lo que hace el receptor con lo que entrega el correlator del RX.
    """
    if len(data) < CRC_NBYTES:
        raise CrcError(f"trama de {len(data)} B: no cabe el CRC de {CRC_NBYTES} B")
    payload, received = data[:-CRC_NBYTES], data[-CRC_NBYTES:]
    expected = struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
    if received != expected:
        raise CrcError(f"CRC {received.hex()} != {expected.hex()} ({len(payload)} B de payload)")
    return payload


def build_frame(payload: bytes,
                access_code_bits: str = DEFAULT_ACCESS_CODE_BITS,
                tail_pad: int = TAIL_PAD_BYTES,
                preamble: int = PREAMBLE_NBYTES,
                crc: bool = True,
                fec_nsym: int = None) -> bytes:
    """Devuelve preámbulo + cabecera + payload + CRC + relleno de cola, listo para gmsk_mod.

    El RX espera el access code, luego dos campos de 16 bits con la longitud
    de lo que sigue (payload + CRC), luego ese bloque. Al revés que un simple
    prefijo de longitud, pero es lo que hace ``header_format_default`` y lo que
    el correlator de ``rx_*.grc`` ya verifica.

    Con CRC, el bloque payload + CRC lleva además la paridad Reed-Solomon de
    ``fec_nsym`` (por defecto ``config.LINK_FEC_NSYM``).

    ``preamble=0, crc=False`` reproduce la trama de la Fase 1 (13 B para 1 byte),
    que es la que usan las medidas de ``l1_offline.py``.
    """
    nsym = (default_fec_nsym() if fec_nsym is None else fec_nsym) if crc else 0
    limit = max_payload(nsym) if crc else 0xFFFF
    if len(payload) > limit:
        raise FramingError(
            f"payload de {len(payload)} B: el header solo declara 16 bits "
            f"({limit} B máx.{' con el CRC' if crc else ''})")
    body = fec_encode(append_crc(payload), nsym) if crc else bytes(payload)
    prefix = access_code_bytes(access_code_bits)
    length_field = struct.pack(">H", len(body))
    return (bytes([PREAMBLE_BYTE]) * preamble
            + prefix + length_field + length_field + body
            + bytes([TAIL_PAD_BYTE]) * tail_pad)


def max_payload(fec_nsym: int = None) -> int:
    """Payload más grande que cabe en el campo de longitud con CRC y FEC."""
    return _max_payload(default_fec_nsym() if fec_nsym is None else fec_nsym)


@functools.lru_cache(maxsize=None)
def _max_payload(nsym: int) -> int:
    size = MAX_PAYLOAD
    while fec_encoded_size(size + CRC_NBYTES, nsym) > 0xFFFF:
        size -= 1
    return size


def frame_overhead(payload_size: int = 0, fec_nsym: int = None) -> int:
    """Bytes que cada trama añade a un payload de `payload_size` bytes.

    Preámbulo + cabecera + CRC + relleno de cola, más la paridad RS (que depende
    del tamaño: fec_nsym bytes por cada bloque de 255 - fec_nsym).
    """
    nsym = default_fec_nsym() if fec_nsym is None else fec_nsym
    parity = fec_encoded_size(payload_size + CRC_NBYTES, nsym) - (payload_size + CRC_NBYTES)
    return PREAMBLE_NBYTES + HEADER_NBYTES + CRC_NBYTES + TAIL_PAD_BYTES + parity


def decode_body(data: bytes, fec_nsym: int = None) -> bytes:
    """Lo que entrega el flowgraph de RX -> payload: corrige con RS y comprueba el CRC.

    Lanza FecError o CrcError (ambas FramingError) si la trama no es fiable.
    """
    nsym = default_fec_nsym() if fec_nsym is None else fec_nsym
    return check_and_strip_crc(fec_decode(data, nsym))


def strip_frame_header(data: bytes,
                       access_code_bits: str = DEFAULT_ACCESS_CODE_BITS
                       ) -> bytes:
    """Quita preámbulo y cabecera y devuelve lo que declara la longitud.

    Es lo que entrega el flowgraph de RX: el correlator descarta preámbulo y
    access code y el repack de bits lee la longitud. Con CRC (lo normal) el
    resultado aún lleva el CRC y la paridad RS; ``deframe`` hace las dos cosas.
    Aquí está en Python para poder comprobar el contrato sin radio.
    """
    prefix = access_code_bytes(access_code_bits)
    data = bytes(data)
    while data[:1] == bytes([PREAMBLE_BYTE]) and not data.startswith(prefix):
        data = data[1:]
    if not data.startswith(prefix):
        raise FramingError(
            f"la trama no empieza por el access code {prefix.hex(' ')}; "
            f"empieza por {data[:len(prefix)].hex(' ')}")
    if len(data) < HEADER_NBYTES:
        raise FramingError(
            f"trama de {len(data)} B: más corta que la cabecera "
            f"({HEADER_NBYTES} B)")
    length = struct.unpack(">H", data[ACCESS_CODE_NBYTES:ACCESS_CODE_NBYTES + 2])[0]
    declared_second = struct.unpack(">H", data[ACCESS_CODE_NBYTES + 2:HEADER_NBYTES])[0]
    if length != declared_second:
        raise FramingError(
            f"los dos campos de longitud no coinciden: {length} y {declared_second}")
    payload = data[HEADER_NBYTES:]
    if len(payload) < length:
        raise FramingError(
            f"el header declara {length} B de payload pero la trama solo trae "
            f"{len(payload)} B (última trama truncada, es normal al final del flujo)")
    return payload[:length]


def deframe(data: bytes, access_code_bits: str = DEFAULT_ACCESS_CODE_BITS,
            fec_nsym: int = None) -> bytes:
    """Trama completa -> payload: lo que hacen el flowgraph de RX y el receptor juntos.

    Para pruebas sin radio, donde el PDU del TX llega tal cual al receptor.
    """
    return decode_body(strip_frame_header(data, access_code_bits), fec_nsym)
