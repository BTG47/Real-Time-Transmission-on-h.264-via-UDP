"""Fuente única de verdad de los modos de radio soportados (blade / hackrf).

Resuelve, a partir de ``config.TX_MODE`` / ``config.RX_MODE``, qué bloque de radio
usa cada flowgraph, con qué parámetros de RF y bajo qué nombre aparecen en el
``.grc``. Los flowgraphs en sí son datos (XML) y se mantienen a mano en
``radio/flowgraphs/``; este módulo es lo que los mantiene alineados con ``config.py``.

Es Python puro a propósito: no importa ``gnuradio``/``bladeRF``/``osmosdr``, así la
suite de tests corre sin GNU Radio ni hardware. Los imports de radio se hacen
dentro de las funciones que abren los flowgraphs (``radio/run_radio.py``).
"""

import math
import os
from pathlib import Path

import config

FLOWGRAPHS_DIR = Path(__file__).resolve().parent / "flowgraphs"
DIRECTIONS = ("tx", "rx")

MODES = ("blade", "hackrf")

# El slug del archivo .grc no coincide con el nombre del modo ("blade" -> "bladerf")
# porque así se llaman los bloques de gr-bladeRF.
MODE_SLUG = {"blade": "bladerf", "hackrf": "hackrf"}

MODE_RADIO_BLOCKS = {
    "blade": {"tx": "bladeRF_sink", "rx": "bladeRF_source"},
    "hackrf": {"tx": "osmosdr_sink", "rx": "osmosdr_source"},
}

# gr-osmosdr selecciona el driver por "args"; gr-bladeRF no usa args.
MODE_OSDR_ARGS = {"blade": "bladerf", "hackrf": "hackrf=0"}

# HackRF es half-duplex: solo puede(link) transmitir o recibir, nunca ambas cosas.
UNSUPPORTED_LINKS = {("hackrf", "hackrf")}

SUPPORTED_LINKS = frozenset(
    (tx_mode, rx_mode)
    for tx_mode in MODES
    for rx_mode in MODES
    if (tx_mode, rx_mode) not in UNSUPPORTED_LINKS
)

MODE_PARAM_NAMES = {
    "blade": {
        "tx": {
            "sample_rate": "sample_rate",
            "freq": "freq",
            "bandwidth": "bw",
            "gain": "gain0",
            "if_gain": "if_gain0",
            "dc_offset_mode": "dc_offset_mode0",
            "iq_balance_mode": "iq_balance_mode0",
        },
        "rx": {
            "sample_rate": "sample_rate",
            "freq": "freq",
            "bandwidth": "bw",
            "gain": "gain0",
            "if_gain": "if_gain0",
            "dc_offset_mode": "dc_offset_mode0",
            "iq_balance_mode": "iq_balance_mode0",
        },
    },
    "hackrf": {
        "tx": {
            "sample_rate": "sample_rate",
            "freq": "freq0",
            "bandwidth": "bw0",
            "gain": "gain0",
            "if_gain": "if_gain0",
            "bb_gain": "bb_gain0",
        },
        "rx": {
            "sample_rate": "sample_rate",
            "freq": "freq0",
            "bandwidth": "bw0",
            "gain": "gain0",
            "if_gain": "if_gain0",
            "bb_gain": "bb_gain0",
        },
    },
}

MODE_CONFIG_VAR = {"tx": "TX_MODE", "rx": "RX_MODE"}
MODE_ENV_VAR = {"tx": "RADIO_TX_MODE", "rx": "RADIO_RX_MODE"}

GMSK_BLOCK = {"tx": "digital_gmsk_mod", "rx": "digital_gmsk_demod"}

# Filtro de canal del RX (opcional en el .grc). Sin él, gmsk_demod mete los 8 Msps enteros
# en el discriminador FM y el ruido de 8 MHz tumba la demodulación (docs/understanding/13).
# Se deriva de la tasa de símbolo: pasa ±0,75·Rs (la GMSK de BT 0,3 cabe en ~1,5·Rs) con
# una banda de transición de 0,5·Rs.
CHANNEL_FILTER_BLOCK = "low_pass_filter"
CHANNEL_FILTER_CUTOFF_SYMBOLS = 0.75
CHANNEL_FILTER_WIDTH_SYMBOLS = 0.5

# Parámetros comunes que solo existen en el receptor (no aplican al sink de TX).
RX_ONLY_PARAMS = frozenset({"dc_offset_mode", "iq_balance_mode"})

# La HackRF tiene tres etapas (RF/IF/BB); de ellas solo el RF existe en el sink de
# TX, así que if_gain/bb_gain solo se escriben en el flowgraph de RX.
HACKRF_RX_STAGE_PARAMS = frozenset({"if_gain", "bb_gain"})


class UnsupportedLinkError(ValueError):
    """Combinación de TX/RX que el proyecto no soporta."""


def validate_mode(mode):
    """Valida el nombre de un modo; devuelve el modo normalizado."""
    if mode not in MODES:
        raise ValueError(
            f"modo de radio desconocido: {mode!r}. Modos soportados: {', '.join(MODES)}"
        )
    return mode


def validate_direction(direction):
    if direction not in DIRECTIONS:
        raise ValueError(
            f"dirección desconocida: {direction!r}. Direcciones soportadas: {', '.join(DIRECTIONS)}"
        )
    return direction


def validate_link(tx_mode, rx_mode):
    """Valida la combinación del enlace completo (se llama una vez por enlace)."""
    validate_mode(tx_mode)
    validate_mode(rx_mode)
    if (tx_mode, rx_mode) in UNSUPPORTED_LINKS:
        raise UnsupportedLinkError(
            f"enlace hackrf→hackrf no soportado ({tx_mode}→{rx_mode}). "
            "Cada estación usa un único radio; el proyecto cubre blade→blade, "
            "blade→hackrf y hackrf→blade."
        )


def configured_mode(direction, environ=None):
    """Modo efectivo de una dirección: variable de entorno > config.TX_MODE/RX_MODE."""
    validate_direction(direction)
    env = os.environ if environ is None else environ
    override = env.get(MODE_ENV_VAR[direction])
    mode = override or getattr(config, MODE_CONFIG_VAR[direction])
    return validate_mode(mode)


def params_for(mode, environ=None):
    """Copia de los parámetros de RF de un modo, validados contra el registry.

    Cualquier clave del modo se puede sobrescribir con una variable de entorno
    ``RADIO_<MODO>_<CLAVE>`` (p.ej. ``RADIO_BLADE_GAIN=2.5``). Sin variables la
    copia es idéntica a ``config.RADIO_PARAMS``; el valor tiene que ser un número.
    """
    validate_mode(mode)
    environ = os.environ if environ is None else environ
    try:
        params = config.RADIO_PARAMS[mode]
    except KeyError:
        raise ValueError(
            f"config.RADIO_PARAMS no tiene entrada para el modo {mode!r}; "
            f"revisa que tenga exactamente: {', '.join(MODES)}"
        ) from None
    if not isinstance(params, dict) or not params:
        raise ValueError(f"config.RADIO_PARAMS[{mode!r}] debe ser un dict no vacío")
    values = dict(params)
    for key in list(values):
        env_name = f"RADIO_{mode.upper()}_{key.upper()}"
        raw = environ.get(env_name)
        if raw is None:
            continue
        try:
            values[key] = float(raw)
        except ValueError:
            raise ValueError(
                f"{env_name}={raw!r} debe ser un número para sobrescribir {mode}/{key}"
            ) from None
    return values


def radio_block(mode, direction):
    """Nombre del bloque GRC de radio para un modo y dirección."""
    validate_mode(mode)
    validate_direction(direction)
    return MODE_RADIO_BLOCKS[mode][direction]


def osdr_args(mode):
    """Argumentos de selección de driver para gr-osmosdr."""
    validate_mode(mode)
    return MODE_OSDR_ARGS[mode]


def param_name(mode, direction, key):
    """Nombre del parámetro tal como aparece en el .grc para un modo/dirección."""
    validate_mode(mode)
    validate_direction(direction)
    mapping = MODE_PARAM_NAMES[mode][direction]
    try:
        return mapping[key]
    except KeyError:
        raise ValueError(
            f"el parámetro {key!r} no existe para {mode}→{direction} "
            f"(disponibles: {', '.join(sorted(mapping))})"
        ) from None


def grc_params(mode, direction, params=None):
    """Traduce RADIO_PARAMS al gramo de parámetros {param .grc: valor}."""
    validate_mode(mode)
    validate_direction(direction)
    values = params_for(mode) if params is None else params
    translated = {}
    for key, value in values.items():
        if key in RX_ONLY_PARAMS and direction == "tx":
            # El sink de TX no expone corrección de DC/IQ; se ignora en vez de fallar.
            continue
        if mode == "hackrf" and key in HACKRF_RX_STAGE_PARAMS and direction == "tx":
            # El sink osmosdr de TX de la HackRF no tiene IF/BB; se ignoran.
            continue
        translated[param_name(mode, direction, key)] = value
    return translated


def gmsk_sps(sample_rate=None, symbol_rate=None):
    """Muestras por símbolo de GMSK: sps = sample_rate / symbol_rate (entero >= 1)."""
    if sample_rate is None:
        raise ValueError("gmsk_sps necesita sample_rate")
    if symbol_rate is None:
        symbol_rate = config.SYMBOL_RATE
    sps = sample_rate / symbol_rate
    if not math.isfinite(sps) or sps < 1 or not float(sps).is_integer():
        raise ValueError(
            f"sample_rate={sample_rate} / SYMBOL_RATE={symbol_rate} = {sps}; "
            "debe ser un entero >= 1 para que TX y RX compartan la tasa de símbolo"
        )
    return int(sps)


def channel_filter_params(sample_rate, symbol_rate=None):
    """{param .grc: valor} del filtro de canal del RX, derivado de la config."""
    if symbol_rate is None:
        symbol_rate = config.SYMBOL_RATE
    return {
        "samp_rate": sample_rate,
        "cutoff_freq": CHANNEL_FILTER_CUTOFF_SYMBOLS * symbol_rate,
        "width": CHANNEL_FILTER_WIDTH_SYMBOLS * symbol_rate,
    }


def sps_for(mode, params=None):
    """sps que le corresponde a un modo con su sample_rate configurado."""
    values = params_for(mode) if params is None else params
    return gmsk_sps(values["sample_rate"])


def flowgraph_path(mode, direction):
    validate_mode(mode)
    validate_direction(direction)
    return FLOWGRAPHS_DIR / f"{direction}_{MODE_SLUG[mode]}.grc"


def generated_path(mode, direction):
    validate_mode(mode)
    validate_direction(direction)
    return FLOWGRAPHS_DIR / f"{direction}_{MODE_SLUG[mode]}.py"


def describe(direction, environ=None):
    """Resumen legible de una dirección, para `run_radio.py --check`."""
    mode = configured_mode(direction, environ=environ)
    params = params_for(mode)
    return {
        "direction": direction,
        "mode": mode,
        "block": radio_block(mode, direction),
        "flowgraph": flowgraph_path(mode, direction),
        "generated": generated_path(mode, direction),
        "sps": sps_for(mode),
        "symbol_rate": config.SYMBOL_RATE,
        "params": params,
    }
