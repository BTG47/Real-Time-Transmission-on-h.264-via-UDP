"""Sincronización de los flowgraphs .grc con ``config.RADIO_PARAMS``.

``config.py`` es la fuente de verdad de los parámetros de RF (frecuencia, tasa de
muestreo, ancho de banda, ganancia). Los ``.grc`` son datos que GNU Radio necesita
para generar el ``.py``, así que este módulo los reescribe en el sitio: con
``radio/run_radio.py`` no hace falta editar el .grc a mano ni acordarse de
recompilar.

Solo se tocan los parámetros del bloque de radio, el ``samples_per_symbol`` del
bloque GMSK (que se deriva de ``sample_rate / SYMBOL_RATE``), si el .grc lo lleva,
la tasa/corte/transición del filtro de canal del RX y, en TX, el código del bloque
idle fill (``epy_block``), que se copia de ``radio/gr_blocks/idle_fill.py``. El resto del archivo
se preserva byte a byte: el parche es textual, así que GNU Radio Companion puede
seguir abriendo y guardando los .grc sin reformatearlos.
"""

import math
import re
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from radio import radio_modes

BLOCK_RE = re.compile(r"<block>.*?</block>", re.S)
PARAM_RE = re.compile(r"<param>.*?</param>", re.S)
KEY_RE = re.compile(r"<key>(.*?)</key>", re.S)
VALUE_RE = re.compile(r"<value>(.*?)</value>", re.S)

IDLE_FILL_SOURCE = Path(__file__).resolve().parent / "gr_blocks" / "idle_fill.py"
EPY_BLOCK = "epy_block"
EPY_SOURCE_KEY = "_source_code"


def _parse_params(block_text):
    params = {}
    for param in PARAM_RE.findall(block_text):
        key = KEY_RE.search(param)
        value = VALUE_RE.search(param)
        if key and value:
            params[key.group(1)] = value.group(1)
    return params


def _blocks_with_offsets(text):
    """[(match, tipo, id)] de cada <block> del documento, en orden."""
    found = []
    for match in BLOCK_RE.finditer(text):
        block_text = match.group(0)
        keys = KEY_RE.findall(block_text)
        params = _parse_params(block_text)
        found.append((match, keys[0] if keys else "", params.get("id", "")))
    return found


def _find_block(text, predicate, description, path_name):
    for match, block_type, block_id in _blocks_with_offsets(text):
        if predicate(block_type, block_id):
            return match, block_type, block_id
    raise ValueError(f"{path_name}: no se encontró {description}")


def _block_id_by_type(text, block_type, path_name):
    match, _type, block_id = _find_block(
        text, lambda t, _i: t == block_type, f"el bloque {block_type}", path_name)
    if not block_id:
        raise ValueError(f"{path_name}: el bloque {block_type} no tiene parámetro 'id'")
    return block_id


def _block_match_by_id(text, block_id, path_name):
    match, _type, _id = _find_block(
        text, lambda _t, found: found == block_id,
        f"ningún bloque con id {block_id!r}", path_name)
    return match


def radio_block_id(path, mode, direction):
    """id del bloque de radio de un .grc (bladeRF_*, osmosdr_*)."""
    block_type = radio_modes.radio_block(mode, direction)
    return _block_id_by_type(path.read_text(), block_type, path.name)


def gmsk_block_id(path, direction):
    """id del bloque GMSK (mod en TX, demod en RX) de un .grc."""
    return _block_id_by_type(path.read_text(),
                             radio_modes.GMSK_BLOCK[direction],
                             path.name)


def read_params(path, block_id):
    """Parámetros {clave: valor} de un bloque del .grc."""
    text = path.read_text()
    match = _block_match_by_id(text, block_id, path.name)
    return _parse_params(match.group(0))


def block_keys(path, block_id):
    """Claves de <param> presentes en un bloque, en orden y con repeticiones."""
    text = path.read_text()
    block_text = _block_match_by_id(text, block_id, path.name).group(0)
    keys = []
    for param in PARAM_RE.findall(block_text):
        key = KEY_RE.search(param)
        if key:
            keys.append(key.group(1))
    return keys


def format_value(value):
    """Serializa un valor de config.py como lo escribiría GRC en el .grc."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if number == 0:
        return "0"
    if number.is_integer() and abs(number) < 1e3:
        return str(int(number))
    return _format_exponent(number)


def _format_exponent(number):
    """Notación científica legible: 2.45e9, 20e6, 1e6 (nada de 2.0e+07)."""
    exponent = int(math.floor(math.log10(abs(number))))
    mantissa = number / (10 ** exponent)
    if mantissa.is_integer() and 2 <= mantissa < 10:
        shifted = int(mantissa) * 10
        if shifted < 100:
            return f"{shifted}e{exponent - 1}"
    if mantissa.is_integer():
        return f"{int(mantissa)}e{exponent}"
    text = f"{mantissa:.6f}".rstrip("0").rstrip(".")
    return f"{text}e{exponent}"


def _numeric_equal(current_text, value):
    try:
        return float(current_text) == float(value)
    except (TypeError, ValueError):
        return current_text == format_value(value)


def _rf_values(mode, direction, params):
    """{clave .grc: valor} del bloque de radio, según el modo y la dirección."""
    return dict(radio_modes.grc_params(mode, direction, params=params))


def _sps_value(mode, params):
    """samples_per_symbol del bloque GMSK, derivado de la tasa de símbolo."""
    return radio_modes.gmsk_sps(params["sample_rate"])


def _filter_block_id(text):
    """id del filtro de canal del .grc, o None si ese flowgraph no lo lleva."""
    for _match, block_type, block_id in _blocks_with_offsets(text):
        if block_type == radio_modes.CHANNEL_FILTER_BLOCK:
            return block_id
    return None


def _epy_block_id(text):
    """id del bloque idle fill (epy_block) del .grc, o None si no lo lleva."""
    for _match, block_type, block_id in _blocks_with_offsets(text):
        if block_type == EPY_BLOCK:
            return block_id
    return None


def idle_fill_source():
    """Código que debe llevar el epy_block: el módulo del repo, tal cual."""
    return IDLE_FILL_SOURCE.read_text()


def _epy_source_in(text, block_id, path_name):
    """Código fuente (sin escapar) del epy_block del .grc."""
    block_text = _block_match_by_id(text, block_id, path_name).group(0)
    match = re.search(r"<key>" + EPY_SOURCE_KEY + r"</key>\s*<value>(.*?)</value>", block_text, re.S)
    if not match:
        raise ValueError(f"{path_name}: el epy_block {block_id!r} no tiene {EPY_SOURCE_KEY}")
    return unescape(match.group(1))


def _sync_epy_source(text, path_name):
    """Devuelve el texto con el código del idle fill al día (o igual si ya lo estaba)."""
    block_id = _epy_block_id(text)
    if not block_id:
        return text
    wanted = idle_fill_source()
    if _epy_source_in(text, block_id, path_name) == wanted:
        return text
    match = _block_match_by_id(text, block_id, path_name)
    pattern = re.compile(r"(<key>" + EPY_SOURCE_KEY + r"</key>\s*<value>)(.*?)(</value>)", re.S)
    block_text = pattern.sub(lambda m: m.group(1) + escape(wanted) + m.group(3),
                             match.group(0), count=1)
    return text[:match.start()] + block_text + text[match.end():]


def sync_flowgraph(path, mode, direction, params=None):
    """Alinea un .grc con RADIO_PARAMS. Devuelve True si el archivo cambió.

    Es idempotente y de diff mínimo: un parámetro cuyo valor ya es el correcto no
    se reescribe, así el .grc conserva su formato original.
    """
    values = radio_modes.params_for(mode) if params is None else params
    rf = _rf_values(mode, direction, values)

    # Se valida el sps antes de escribir nada: con una tasa de muestreo que no deja
    # un sps entero, el archivo queda intacto.
    sps = _sps_value(mode, values)

    text = path.read_text()
    radio_id = _block_id_by_type(text, radio_modes.radio_block(mode, direction), path.name)
    gmsk_id = _block_id_by_type(text, radio_modes.GMSK_BLOCK[direction], path.name)

    updated = text
    targets = [(radio_id, rf), (gmsk_id, {"samples_per_symbol": sps})]
    filter_id = _filter_block_id(text)
    if filter_id:
        targets.append((filter_id, radio_modes.channel_filter_params(values["sample_rate"])))
    for block_id, wanted in targets:
        match = _block_match_by_id(updated, block_id, path.name)
        block_text = match.group(0)
        for key, value in wanted.items():
            block_text = _patch_param(block_text, key, value)
        updated = updated[:match.start()] + block_text + updated[match.end():]
    updated = _sync_epy_source(updated, path.name)

    if updated == text:
        return False
    path.write_text(updated)
    return True


def needs_sync(path, mode, direction, params=None):
    """True si el .grc no coincide con RADIO_PARAMS."""
    values = radio_modes.params_for(mode) if params is None else params
    try:
        radio = read_params(path, radio_block_id(path, mode, direction))
        gmsk = read_params(path, gmsk_block_id(path, direction))
    except ValueError:
        return True
    wanted = dict(_rf_values(mode, direction, values))
    wanted["samples_per_symbol"] = _sps_value(mode, values)
    current = dict(gmsk)
    current.update(radio)   # el bloque de radio manda si una clave se repite
    for key, value in wanted.items():
        if key not in current or not _numeric_equal(current[key], value):
            return True
    text = path.read_text()
    epy_id = _epy_block_id(text)
    if epy_id and _epy_source_in(text, epy_id, path.name) != idle_fill_source():
        return True
    filter_id = _filter_block_id(text)
    if filter_id:
        filter_now = read_params(path, filter_id)
        for key, value in radio_modes.channel_filter_params(values["sample_rate"]).items():
            if key not in filter_now or not _numeric_equal(filter_now[key], value):
                return True
    return False


def _patch_param(block_text, key, value):
    """Reescribe el valor de un <param> existente. Falla si la clave no existe."""
    pattern = re.compile(
        r"(<key>" + re.escape(key) + r"</key>\s*<value>)(.*?)(</value>)", re.S)
    match = pattern.search(block_text)
    if not match:
        raise ValueError(
            f"el bloque no tiene el parámetro {key!r}: agrégalo en GRC o quítalo "
            "de RADIO_PARAMS en config.py para no dejar el .grc desalineado"
        )
    if _numeric_equal(match.group(2), value):
        return block_text    # ya es el valor correcto: no se reformatea
    return pattern.sub(lambda m: m.group(1) + format_value(value) + m.group(3),
                       block_text, count=1)
