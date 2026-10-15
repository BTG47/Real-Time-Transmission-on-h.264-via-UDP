#!/usr/bin/env python3
"""Barrido de ganancias TX/RX para elegir el mejor punto @ la frecuencia fija.

Levanta el enlace completo Fase 1 (``send_only_4_bytes/run_phase1.sh``) para cada
combinación de ganancia, parsea los resúmenes ``RESUMEN_TX`` / ``RESUMEN_RX`` /
``PERDIDA`` y guarda una fila por punto (tabla + JSON).

Las ganancias se aplican **sin tocar config.py**: ``radio_modes.params_for`` ya
traduce ``RADIO_BLADE_GAIN``, ``RADIO_BLADE_IF_GAIN`` y ``RADIO_HACKRF_GAIN`` al
.grc, y este script precincroniza/recompila los flowgraphs antes de que el
``--check`` de ``run_phase1.sh`` se queje.

Uso:
    python radio/bench_gains.py pass_a --seconds 15 --interval 0.1
    python radio/bench_gains.py pass_b --best-tx 10 --seconds 15 --interval 0.1
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
RUN_PHASE1 = ROOT / "send_only_4_bytes" / "run_phase1.sh"
BENCH_LOG_DIR = ROOT / "send_only_4_bytes" / "logs"

PASS_A_TX_DEFAULT = [-23.75, -10, 0, 10, 20, 30, 40]
PASS_A_RX_DEFAULT = 0
PASS_B_RX_DEFAULT = [0, 14, 28, 40]

_TOKEN_RE = re.compile(r"(\w+)=(-?[\d.]+)")

__all__ = ["parse_resumenes"]


def _config_freq():
    """Frecuencia de config.py (la de TX), para dejarla en el bench.json."""
    import config
    return config.RADIO_PARAMS[config.TX_MODE]["freq"]


def _to_number(text):
    value = float(text)
    return int(value) if value.is_integer() else value


def _resumen_line(lines, header):
    """Línea RESUMEN del header que empieza con clave=valor (descarta los fallbacks)."""
    pattern = re.compile(rf"^{re.escape(header)}\s+\w+=")
    for line in lines:
        if pattern.match(line):
            return line
    return None


def parse_resumenes(output_text):
    """Extrae RESUMEN_TX, RESUMEN_RX y PERDIDA de la salida de run_phase1.sh."""
    lines = output_text.splitlines()
    resumen = {}
    for header, key in (("RESUMEN_TX", "tx"), ("RESUMEN_RX", "rx"), ("PERDIDA", "perdida")):
        line = _resumen_line(lines, header)
        if line:
            tokens = {m.group(1): _to_number(m.group(2)) for m in _TOKEN_RE.finditer(line)}
            resumen[key] = tokens
        elif any(candidate.startswith(header) for candidate in lines):
            resumen[key] = {}
    return resumen


def base_env(pass_kind, tx_gain, rx_gain, tx_if=None, rx_if=None, rx_bb=None):
    overrides = {
        "RADIO_BLADE_GAIN": str(tx_gain),
        "RADIO_HACKRF_GAIN": str(rx_gain),
    }
    if tx_if is not None:
        overrides["RADIO_BLADE_IF_GAIN"] = str(tx_if)
    if rx_if is not None:
        overrides["RADIO_HACKRF_IF_GAIN"] = str(rx_if)
    if rx_bb is not None:
        overrides["RADIO_HACKRF_BB_GAIN"] = str(rx_bb)
    return overrides


def prepare_link():
    """Prepara ambos flowgraphs (sync .grc + compilar) para el env actual."""
    from radio import run_radio
    for mode, direction in (("blade", "tx"), ("hackrf", "rx")):
        run_radio.prepare(mode, direction)


def run_point(pass_kind, tx_gain, rx_gain, seconds, interval, tx_if=None,
              rx_if=None, rx_bb=None):
    """Ejecuta run_phase1 con las ganancias dadas y devuelve {fila, resumen}."""
    overrides = base_env(pass_kind, tx_gain, rx_gain, tx_if=tx_if,
                         rx_if=rx_if, rx_bb=rx_bb)
    applied = {}
    for key, value in overrides.items():
        applied[key] = os.environ.get(key)
        os.environ[key] = value
    try:
        prepare_link()
        result = subprocess.run(
            [str(RUN_PHASE1), str(seconds), str(interval)],
            capture_output=True, text=True, cwd=ROOT)
    finally:
        for key, value in applied.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value

    resumen = parse_resumenes(result.stdout)
    row = {
        "pass": pass_kind,
        "tx_gain": tx_gain,
        "rx_gain": rx_gain,
        "tx_if": tx_if if tx_if is not None else "-",
        "rx_if": rx_if if rx_if is not None else "-",
        "rx_bb": rx_bb if rx_bb is not None else "-",
        "enviados": resumen.get("tx", {}).get("enviados"),
        "recibidos": resumen.get("rx", {}).get("recibidos"),
        "coinciden": resumen.get("rx", {}).get("coinciden"),
        "rx_perdidos": resumen.get("rx", {}).get("perdidos"),
        "rx_perdidos_pct": resumen.get("rx", {}).get("perdidos_pct"),
        "discontinuidades": resumen.get("rx", {}).get("discontinuidades"),
        "corruptos": resumen.get("rx", {}).get("corruptos"),
        "duplicados": resumen.get("rx", {}).get("duplicados"),
        "orden": resumen.get("rx", {}).get("orden", "-"),
        "perdida_pct": resumen.get("perdida", {}).get("pct"),
        "rc": result.returncode,
        "logdir": _logdir(result.stdout),
        "veredicto": _veredicto(result.stdout),
    }
    return row, resumen


def _logdir(output_text):
    for line in output_text.splitlines():
        if line.startswith("logs: "):
            return line[len("logs: "):].strip()
    return None


def _veredicto(output_text):
    for line in output_text.splitlines():
        if line.startswith("VEREDICTO: "):
            return line[len("VEREDICTO: "):].strip()
    return None


TABLE_COLUMNS = (
    ("#", None),
    ("tx_dB", "tx_gain"),
    ("rx_dB", "rx_gain"),
    ("tx_if", "tx_if"),
    ("enviados", "enviados"),
    ("recibidos", "recibidos"),
    ("rec", "coinciden"),
    ("perdida%", "perdida_pct"),
    ("disc", "discontinuidades"),
    ("orden", "orden"),
)


def _cell_value(column_key, row, index):
    if column_key is None:
        return str(index)
    value = row.get(column_key)
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def print_table(rows):
    cells = [
        [_cell_value(key, row, index) for index, (header, key) in enumerate(TABLE_COLUMNS)]
        for row in rows
    ]
    headers = [header for header, _ in TABLE_COLUMNS]
    widths = [max(len(headers[i]), *(len(cells[r][i]) for r in range(len(cells))))
              for i in range(len(headers))]
    fmt = "  ".join(f"{{{i}:<{w}}}" for i, w in enumerate(widths))
    print(fmt.format(*headers))
    for index, row in enumerate(rows, start=1):
        cells = [_cell_value(key, row, index) for header, key in TABLE_COLUMNS]
        print(fmt.format(*cells))


def restore_flowgraphs():
    """Devuelve los flowgraphs al estado config.RADIO_PARAMS (tras un barrido)."""
    for key in list(os.environ):
        if key.startswith("RADIO_") and key.endswith(("_GAIN", "_IF_GAIN", "_BB_GAIN")):
            os.environ.pop(key, None)
    from radio import run_radio
    for mode, direction in (("blade", "tx"), ("hackrf", "rx")):
        run_radio.prepare(mode, direction)


def run_pass(pass_kind, args):
    if pass_kind == "a":
        tx_gains = [float(v) for v in (args.tx_gains or PASS_A_TX_DEFAULT)]
        rx_gains = [float(args.rx_gain)] if args.rx_gain is not None else [PASS_A_RX_DEFAULT]
        tx_if = args.tx_if
    else:
        if args.best_tx is None:
            raise SystemExit("pass_b necesita --best-tx (ganancia TX elegida en pass_a)")
        tx_gains = [float(args.best_tx)]
        rx_gains = [float(v) for v in (args.rx_gains or PASS_B_RX_DEFAULT)]
        tx_if = args.tx_if

    stamp = subprocess.run(["date", "+%Y%m%d_%H%M%S"],
                           capture_output=True, text=True).stdout.strip()
    out_dir = BENCH_LOG_DIR / f"bench_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for tx_gain in tx_gains:
        for rx_gain in rx_gains:
            print(f"\n=== pass_{pass_kind}: tx={tx_gain} rx={rx_gain} "
                  f"({args.seconds}s @ {1.0 / float(args.interval)} Hz) ===")
            row, resumen = run_point(pass_kind, tx_gain, rx_gain,
                                     args.seconds, float(args.interval), tx_if=tx_if,
                                     rx_if=args.rx_if, rx_bb=args.rx_bb)
            rows.append(row)
            print(f"  {row['rc']=} enviados={row['enviados']} recibidos={row['recibidos']} "
                  f"perdida={row['perdida_pct']} logdir={row['logdir']}")
            print(f"  veredicto: {row['veredicto']}")

    meta = {
        "pass": pass_kind,
        "freq": float(os.environ.get("RADIO_BLADE_FREQ", 0)) or _config_freq(),
        "sample_rate": 8e6,
        "symbol_rate": 1e6,
        "sps": 8,
        "seconds": args.seconds,
        "interval": float(args.interval),
    }
    with (out_dir / "bench.json").open("w", encoding="utf-8") as handle:
        json.dump({"meta": meta, "rows": rows}, handle, indent=2, ensure_ascii=False)
    with (out_dir / "bench.txt").open("w", encoding="utf-8") as handle:
        handle.write(f"meta: {json.dumps(meta)}\n\n")
        header = ("#", "tx_dB", "rx_dB", "tx_if", "enviados", "recibidos", "rec",
                  "perdida%", "disc", "orden", "veredicto")
        handle.write(" | ".join(map(str, header)) + "\n")
        for index, row in enumerate(rows, start=1):
            values = (index, row["tx_gain"], row["rx_gain"], row["tx_if"], row["enviados"],
                      row["recibidos"], row["coinciden"], row["perdida_pct"],
                      row["discontinuidades"], row["orden"], row["veredicto"])
            handle.write(" | ".join(str(v) for v in values) + "\n")

    print("\n=== tabla pass_%s (%s) ===" % (pass_kind, out_dir))
    print_table(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bench_gains.py", description=__doc__)
    parser.add_argument("pass_name",
                        choices=("pass_a", "pass_b", "restore"))
    parser.add_argument("--seconds", type=float, default=15.0)
    parser.add_argument("--interval", type=float, default=0.1)
    parser.add_argument("--tx-gains", nargs="*", help="ganancias TX (pass_a)")
    parser.add_argument("--rx-gain", type=float, default=None, help="RX fijo (pass_a)")
    parser.add_argument("--best-tx", type=float, default=None, help="TX fijo (pass_b)")
    parser.add_argument("--rx-gains", nargs="*", help="ganancias RX (pass_b)")
    parser.add_argument("--tx-if", type=float, default=None, help="blade TX if_gain")
    parser.add_argument("--rx-if", type=float, default=None, help="hackrf RX IF gain")
    parser.add_argument("--rx-bb", type=float, default=None, help="hackrf RX BB gain")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    if args.pass_name == "restore":
        restore_flowgraphs()
        print("flowgraphs restaurados a config.RADIO_PARAMS")
        return 0
    run_pass("a" if args.pass_name == "pass_a" else "b", args)
    return 0


if __name__ == "__main__":
    sys.exit(main())