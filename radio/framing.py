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

import struct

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

# El campo de longitud es de 16 bits, así que un payload mayor no cabe en una
# trama. El packetizer ya divide los NALU en datagramas mucho más pequeños, así
# que esto es una red de seguridad, no un límite alcanzable en la práctica.
MAX_PAYLOAD = 0xFFFF


class FramingError(ValueError):
    """El payload no cabe en el campo de longitud de 16 bits del header."""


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


def build_frame(payload: bytes,
                access_code_bits: str = DEFAULT_ACCESS_CODE_BITS,
                tail_pad: int = TAIL_PAD_BYTES) -> bytes:
    """Devuelve cabecera + payload + relleno de cola, listo para gmsk_mod.

    El RX espera el access code, luego dos campos de 16 bits con la longitud
    del payload, luego el payload. Al revés que un simple prefijo de longitud,
    pero es lo que hace ``header_format_default`` y lo que el correlator de
    ``rx_*.grc`` ya verifica.
    """
    if len(payload) > MAX_PAYLOAD:
        raise FramingError(
            f"payload de {len(payload)} B: el header solo declara 16 bits "
            f"({MAX_PAYLOAD} B máx.)")
    prefix = access_code_bytes(access_code_bits)
    length_field = struct.pack(">H", len(payload))
    return (prefix + length_field + length_field + bytes(payload)
            + bytes([TAIL_PAD_BYTE]) * tail_pad)


def frame_overhead() -> int:
    """Bytes que cada trama añade al payload (cabecera + relleno de cola)."""
    return HEADER_NBYTES + TAIL_PAD_BYTES


def strip_frame_header(data: bytes,
                       access_code_bits: str = DEFAULT_ACCESS_CODE_BITS
                       ) -> bytes:
    """Quita la cabecera y devuelve el payload. Inverso de build_frame.

    En el enlace real esto lo hace el hardware: el correlator del RX descarta el
    access code y el repack de bits lee la longitud. Aquí está en Python para
    poder comprobar el contrato sin radio, y para decodificar capturas.
    """
    prefix = access_code_bytes(access_code_bits)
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
