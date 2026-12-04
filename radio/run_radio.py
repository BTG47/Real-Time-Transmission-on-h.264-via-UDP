#!/usr/bin/env python3
"""Punto de entrada único para el enlace de radio (TX y/o RX).

El modo de cada extremo sale de ``config.TX_MODE`` / ``config.RX_MODE`` (o de las
variables de entorno ``RADIO_TX_MODE`` / ``RADIO_RX_MODE``). A partir de ahí este
script se encarga de lo que hay que hacer siempre y en el mismo orden:

1. validar que el enlace (TX_MODE, RX_MODE) está soportado;
2. alinear el ``.grc`` con ``config.RADIO_PARAMS`` (ver :mod:`radio.grc_sync`);
3. recompilar con ``grcc`` solo si el ``.grc`` cambió o el ``.py`` no existe;
4. ejecutar el ``.grc`` generado.

``--check`` hace el mismo diagnóstico sin escribir ni ejecutar nada, que es lo que
hay que correr antes de tocar una radio.

``--debug`` es un atajo de ``RADIO_DEBUG=1`` que además se propaga al proceso del
flowgraph, para ver los conteos de tramas de TX/RX sin tener que exportar la
variable a mano.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import grc_sync, radio_modes
    from .config_radio import RADIO_DEBUG_ENV, debug_enabled
else:                                    # ejecución directa: python radio/run_radio.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from radio import grc_sync, radio_modes
    from radio.config_radio import RADIO_DEBUG_ENV, debug_enabled

RADIO_DIR = Path(__file__).resolve().parent


class UsageError(Exception):
    """Llamada incorrecta (acciones incompatibles o ausente)."""


class LinkError(Exception):
    """Modos no soportados o inválidos para el enlace pedido."""


class CompileError(Exception):
    """No se pudo localizar o ejecutar grcc, o grcc falló."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class Plan:
    """Resolución de la invocación: qué se va a correr y con qué modos."""

    def __init__(self, action, direction, tx_mode, rx_mode, debug=False):
        self.action = action
        self.direction = direction
        self.tx_mode = tx_mode
        self.rx_mode = rx_mode
        self.debug = debug

    @property
    def supported(self):
        return (self.tx_mode, self.rx_mode) in radio_modes.SUPPORTED_LINKS

    @property
    def mode(self):
        return self.tx_mode if self.direction == "tx" else self.rx_mode

    def __repr__(self):
        return (f"Plan(action={self.action!r}, direction={self.direction!r}, "
                f"tx_mode={self.tx_mode!r}, rx_mode={self.rx_mode!r}, "
                f"debug={self.debug!r})")


def build_plan(argv, environ=None):
    """Interpreta los argumentos y devuelve el :class:`Plan`."""
    parser = argparse.ArgumentParser(
        prog="run_radio.py",
        description="Corre el flowgraph de TX o de RX según config.TX_MODE / RX_MODE.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tx", action="store_true", help="transmitir")
    group.add_argument("--rx", action="store_true", help="recibir")
    group.add_argument("--check", action="store_true",
                       help="diagnostica el enlace sin escribir ni ejecutar")
    # --debug es un modificador, no una acción: se puede combinar con cualquiera.
    parser.add_argument("--debug", action="store_true",
                        help="igual que RADIO_DEBUG=1: vuelca conteos y hex de tramas")
    args = _parse_args(parser, argv)

    if args.tx and args.rx:
        raise UsageError("no se puede transmitir y recibir a la vez: usa --tx o --rx")

    direction = "tx" if args.tx else ("rx" if args.rx else None)
    action = "run" if direction else "check"

    environ = os.environ if environ is None else environ
    try:
        tx_mode = radio_modes.configured_mode("tx", environ)
        rx_mode = radio_modes.configured_mode("rx", environ)
    except ValueError as error:
        raise LinkError(str(error)) from error
    plan = Plan(action, direction, tx_mode, rx_mode, debug=args.debug)
    if not plan.supported:
        raise LinkError(
            f"enlace {tx_mode}→{rx_mode} no soportado; "
            f"soportados: {_format_links()}")
    return plan


def _parse_args(parser, argv):
    """Como parse_args, pero los errores de uso salen como UsageError."""
    try:
        return parser.parse_args(argv)
    except SystemExit as error:
        if error.code == 0:        # --help y compañía
            raise
        raise UsageError(
            f"llamada inválida ({' '.join(argv) or 'sin argumentos'}): "
            "usa --tx, --rx o --check (con --debug opcional)") from error


def _format_links():
    return ", ".join(f"{tx}→{rx}"
                     for tx in radio_modes.MODES
                     for rx in radio_modes.MODES
                     if (tx, rx) in radio_modes.SUPPORTED_LINKS)


def _generated_is_current(mode, direction):
    """El .py es más nuevo que el .grc: no hace falta recompilar."""
    generated = radio_modes.generated_path(mode, direction)
    flowgraph = radio_modes.flowgraph_path(mode, direction)
    if not generated.exists():
        return False
    return generated.stat().st_mtime >= flowgraph.stat().st_mtime


def check(tx_mode, rx_mode):
    """Devuelve la lista de problemas del enlace (vacía si todo está bien)."""
    problems = []
    sps = {}

    for mode in (tx_mode, rx_mode):
        try:
            sps[mode] = radio_modes.sps_for(mode)
        except ValueError as error:
            problems.append(f"{mode}: {error}")
            continue
        if sps[mode] < 1 or int(sps[mode]) != sps[mode]:
            sample_rate = radio_modes.params_for(mode)["sample_rate"]
            problems.append(
                f"{mode}: sample_rate={sample_rate:g} da sps={sps[mode]:g}, "
                "que no es un entero >= 1")

    try:
        tx_freq = radio_modes.params_for(tx_mode)["freq"]
        rx_freq = radio_modes.params_for(rx_mode)["freq"]
        if float(tx_freq) != float(rx_freq):
            problems.append(
                f"frecuencia distinta entre TX ({tx_mode}) y RX ({rx_mode}): "
                "TX y RX deben escuchar la misma frecuencia")
    except KeyError:
        problems.append("falta 'freq' en RADIO_PARAMS de TX o de RX")

    if len(sps) == 2 and sps[tx_mode] != sps[rx_mode]:
        problems.append(
            f"sps distinto entre TX ({sps[tx_mode]:g}) y RX ({sps[rx_mode]:g}): "
            "la tasa de símbolo tiene que coincidir en los dos extremos")

    for direction, mode in (("tx", tx_mode), ("rx", rx_mode)):
        flowgraph = radio_modes.flowgraph_path(mode, direction)
        generated = radio_modes.generated_path(mode, direction)
        if not flowgraph.exists():
            problems.append(f"falta el flowgraph {flowgraph}")
            continue
        if grc_sync.needs_sync(flowgraph, mode, direction):
            problems.append(
                f"{flowgraph.name} fuera de sync con RADIO_PARAMS[{mode!r}]: "
                "se sincronizará al correr")
        if not generated.exists():
            problems.append(f"falta el generado {generated.name}: se creará al correr")
        elif not _generated_is_current(mode, direction):
            problems.append(
                f"{generated.name} está más viejo que {flowgraph.name}: "
                "se recompilará al correr")

    return problems


def find_grcc(environ=None):
    """Ubica grcc: $GRCC, el PATH, o junto al intérprete de este entorno."""
    environ = os.environ if environ is None else environ
    override = environ.get("GRCC")
    if override:
        return override
    alongside = Path(sys.executable).resolve().parent / "grcc"
    if alongside.exists():
        return str(alongside)
    import shutil
    return shutil.which("grcc")


def compile_flowgraph(mode, direction, environ=None):
    """Regenera el .py con grcc. Lanza CompileError si grcc falla."""
    grcc = find_grcc(environ)
    if not grcc:
        raise CompileError(
            "no se encontró grcc: instálalo (conda install -c conda-forge gnuradio) "
            "o apunta la variable GRCC al ejecutable")
    flowgraph = radio_modes.flowgraph_path(mode, direction)
    command = [grcc, "-o", str(flowgraph.parent), str(flowgraph)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    if result.returncode != 0:
        raise CompileError(
            f"grcc falló con código {result.returncode} para {flowgraph.name}",
            result.returncode)
    return True


def prepare(mode, direction, environ=None):
    """Sincroniza el .grc y recompila si hace falta.

    Devuelve True si tuvo que recompilar, False si el .py ya estaba al día.
    """
    flowgraph = radio_modes.flowgraph_path(mode, direction)
    changed = grc_sync.sync_flowgraph(flowgraph, mode, direction)
    if changed:
        print(f"{flowgraph.name}: sincronizado con RADIO_PARAMS[{mode!r}]")
    if not changed and _generated_is_current(mode, direction):
        return False
    generated = radio_modes.generated_path(mode, direction)
    print(f"{flowgraph.name}: regenerando {generated.name}")
    compile_flowgraph(mode, direction, environ)
    return True


def run(mode, direction, environ=None):
    """Prepara y ejecuta el flowgraph. Devuelve su código de salida."""
    try:
        prepare(mode, direction, environ)
    except CompileError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.code
    generated = radio_modes.generated_path(mode, direction)
    print(f"ejecutando {generated.name} ({mode}/{direction})")
    child_env = dict(environ if environ is not None else os.environ)
    if debug_enabled(child_env):
        print("debug activo: se volcarán conteos y hex de tramas")
    return subprocess.run([sys.executable, str(generated)],
                          env=child_env).returncode


def _report(plan):
    sps_tx = radio_modes.sps_for(plan.tx_mode)
    sps_rx = radio_modes.sps_for(plan.rx_mode)
    print(f"TX: {plan.tx_mode}  bloque={radio_modes.radio_block(plan.tx_mode, 'tx')}"
          f"  sps={sps_tx:g}")
    print(f"RX: {plan.rx_mode}  bloque={radio_modes.radio_block(plan.rx_mode, 'rx')}"
          f"  sps={sps_rx:g}")
    print(f"enlace: {plan.tx_mode}→{plan.rx_mode}")
    for direction, mode in (("tx", plan.tx_mode), ("rx", plan.rx_mode)):
        flowgraph = radio_modes.flowgraph_path(mode, direction)
        generated = radio_modes.generated_path(mode, direction)
        state = "al día" if _generated_is_current(mode, direction) else "por compilar"
        print(f"  {direction}: {flowgraph.name} + {generated.name} ({state})")


def main(argv=None):
    try:
        plan = build_plan(argv if argv is not None else sys.argv[1:])
    except UsageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except LinkError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if plan.debug:
        # Atajo de RADIO_DEBUG=1: se propaga al proceso del flowgraph y a los
        # módulos que leen la variable (radio.debug_log la consulta en cada llamada).
        os.environ[RADIO_DEBUG_ENV] = "1"

    if plan.action == "check":
        problems = check(plan.tx_mode, plan.rx_mode)
        _report(plan)
        if problems:
            print("\nproblemas encontrados:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        print("\nenlace listo para operar")
        return 0

    try:
        return run(plan.mode, plan.direction)
    except CompileError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
