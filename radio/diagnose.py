#!/usr/bin/env python3
"""Medidor de diagnóstico para la radio del RX, sin tocar los flowgraphs.

Responde a las tres preguntas que aparecen cuando el video no llega:

``power``   ¿hay señal? ¿cuánta? ¿estoy saturando el ADC?
            Vuelve a imprimir RMS y pico en dBFS, que es lo que permite
            distinguir "no llega nada" de "llega pero no se demodula".
``sweep``   ¿en qué frecuencia está la señal? Escanea un rango y devuelve el
            nivel por frecuencia, para no tener que adivinar si TX y RX
            están sincronizados.
``tap``     guarda las muestras I/Q crudas a disco para mirarlas aparte.

No modifica los .grc ni los .py generados: solo abre la radio, mide y cierra.

Ejemplos::

    python radio/diagnose.py power --radio hackrf --rounds 10 --interval 0.5
    python radio/diagnose.py sweep --radio hackrf --start 2.440e9 --stop 2.460e9 --step 500e3
    python radio/diagnose.py tap --radio hackrf --out /tmp/iq.bin --seconds 2
"""

import argparse
import math
import struct
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from radio import radio_modes

# Saturación del ADC: por encima de esto el conversor entra en recorte y
# cualquier modulación que dependa de amplitud deja de ser recuperable.
SATURATION_DBFS = -1.0
# Por debajo de esto el conversor apenas llena su rango: se puede subir ganancia.
QUIET_DBFS = -60.0

_BLADE_ARGS = ("numchan=1,metadata=False,bladerf=0,verbosity=warning,"
               "feature=default,sample_format=16bit,buflen=4096,buffers=512,"
               "in_clk=ONBOARD,out_clk=False,use_dac=False,lpf_mode=disabled,"
               "smb=38400000,dc_calibration=LPF_TUNING")


class DeviceError(Exception):
    """No se pudo abrir o configurar la radio."""


def make_source(mode, params):
    """Fuente de la radio en modo `mode`, con los parámetros ya aplicados.

    Los argumentos del constructor y el orden de los setters son copia de los
    flowgraphs generados (radio/flowgraphs/rx_*.py), que son la referencia.
    """
    try:
        if mode == "blade":
            import bladeRF
            source = bladeRF.source(args=_BLADE_ARGS)
        else:
            import osmosdr
            source = osmosdr.source(args="numchan=1 hackrf=0")
    except ImportError as error:
        raise DeviceError(f"falta el módulo GNU Radio para {mode!r}: {error}") from error
    except Exception as error:
        raise DeviceError(f"no se pudo abrir la radio {mode!r}: {error}") from error

    try:
        source.set_sample_rate(params["sample_rate"])
        source.set_center_freq(params["freq"], 0)
        source.set_bandwidth(params["bandwidth"], 0)
        source.set_gain_mode(False, 0)
        source.set_gain(params["gain"], 0)
        source.set_freq_corr(params.get("freq_corr", 0.0), 0)
    except Exception as error:
        raise DeviceError(
            f"la radio {mode!r} no aceptó la configuración "
            f"{params}: {error}") from error
    return source


def _dbfs(amplitude):
    return 20.0 * math.log10(amplitude) if amplitude > 0 else -math.inf


def measure(sink):
    """RMS y pico en dBFS de lo acumulado en `sink`, y lo vacía.

    GNU Radio entrega las muestras de int16 ya normalizadas a float, así que
    |x| == 1 es el fondo de escala del conversor y el resultado es dBFS real.
    """
    samples = sink.data()
    sink.reset()
    if not samples:
        return None
    total = 0.0
    peak = 0.0
    for sample in samples:
        magnitude = abs(sample)
        total += magnitude * magnitude
        if magnitude > peak:
            peak = magnitude
    rms = math.sqrt(total / len(samples))
    return {"n": len(samples), "rms_dbfs": _dbfs(rms), "peak_dbfs": _dbfs(peak)}


def _flowgraph(source):
    from gnuradio import blocks, gr

    top = gr.top_block("diagnose")
    sink = blocks.vector_sink_c()
    top.connect(source, sink)
    return top, sink


def cmd_power(args):
    from gnuradio import gr

    params = _params(args)
    source = make_source(args.radio, params)
    top, sink = _flowgraph(source)
    print(f"radio={args.radio} freq={params['freq']/1e6:g}MHz "
          f"Fs={params['sample_rate']/1e6:g}MHz BW={params['bandwidth']/1e6:g}MHz "
          f"gain={params['gain']:g}dB")
    top.start()
    try:
        for round_number in range(1, args.rounds + 1):
            time.sleep(args.interval)
            result = measure(sink)
            if result is None:
                print(f"{round_number:3d}  (sin muestras)")
                continue
            print(f"{round_number:3d}  n={result['n']:<7d} "
                  f"rms={result['rms_dbfs']:7.1f} dBFS  pico={result['peak_dbfs']:7.1f} dBFS"
                  f"  {_verdict(result)}")
    except KeyboardInterrupt:
        print("\ninterrumpido")
    finally:
        top.stop()
        top.wait()
    return 0


def cmd_sweep(args):
    from gnuradio import gr

    source = make_source(args.radio, _params(args))
    top, sink = _flowgraph(source)
    top.start()
    rows = []
    try:
        frequency = args.start
        while frequency <= args.stop + 1:
            source.set_center_freq(frequency, 0)
            time.sleep(args.settle)          # que el LO se estabilice
            sink.reset()
            time.sleep(args.interval)
            result = measure(sink)
            if result is None:
                rows.append((frequency, None, None))
                print(f"{frequency/1e6:10.3f} MHz   (sin muestras)")
            else:
                rows.append((frequency, result["rms_dbfs"], result["peak_dbfs"]))
                print(f"{frequency/1e6:10.3f} MHz   rms={result['rms_dbfs']:7.1f} dBFS"
                      f"  pico={result['peak_dbfs']:7.1f} dBFS")
            frequency += args.step
    except KeyboardInterrupt:
        print("\ninterrumpido")
    finally:
        top.stop()
        top.wait()

    valid = [row for row in rows if row[1] is not None and row[1] > -math.inf]
    if valid:
        best = max(valid, key=lambda row: row[1])
        print(f"\nmáximo en {best[0]/1e6:.3f} MHz con {best[1]:.1f} dBFS")
    return 0


def cmd_tap(args):
    from gnuradio import gr

    params = _params(args)
    source = make_source(args.radio, params)
    top, sink = _flowgraph(source)
    print(f"radio={args.radio} freq={params['freq']/1e6:g}MHz "
          f"Fs={params['sample_rate']/1e6:g}MHz -> {args.out} "
          f"({args.seconds:g}s, int16 I/Q interleaved)")
    top.start()
    deadline = time.monotonic() + args.seconds
    written = 0
    try:
        with open(args.out, "wb") as handle:
            while time.monotonic() < deadline:
                time.sleep(min(0.2, args.seconds))
                chunk = sink.data()
                sink.reset()
                if not chunk:
                    continue
                packed = struct.pack(f"<{2 * len(chunk)}h",
                                     *[int(round(v * 32767)) for value in chunk
                                       for v in (value.real, value.imag)])
                handle.write(packed)
                written += len(packed)
    except KeyboardInterrupt:
        print("\ninterrumpido")
    finally:
        top.stop()
        top.wait()
    print(f"escritos {written} bytes")
    return 0


def _verdict(result):
    if result["peak_dbfs"] >= SATURATION_DBFS:
        return "SATURADO: baja ganancia o aléjalo del TX"
    if result["rms_dbfs"] <= QUIET_DBFS:
        return "casi vacío: sube ganancia o revisa antennas/frecuencia"
    return "en rango"


def _params(args):
    """Parámetros de RF: config.RADIO_PARAMS por defecto, con overrides del CLI."""
    params = radio_modes.params_for(args.radio)
    for key, attr in (("freq", "freq"), ("sample_rate", "rate"),
                      ("bandwidth", "bw"), ("gain", "gain")):
        value = getattr(args, attr)
        if value is not None:
            params[key] = value
    params.setdefault("freq_corr", 0.0)
    if args.freq_corr is not None:
        params["freq_corr"] = args.freq_corr
    return params


def _add_common(parser):
    parser.add_argument("--radio", choices=radio_modes.MODES,
                        default=None,
                        help="radio a abrir (por defecto, config.RX_MODE)")
    parser.add_argument("--freq", type=float, help="Hz; por defecto RADIO_PARAMS")
    parser.add_argument("--rate", type=float, help="Fs en Hz; por defecto RADIO_PARAMS")
    parser.add_argument("--bw", type=float, help="ancho de banda en Hz")
    parser.add_argument("--gain", type=float, help="ganancia en dB")
    parser.add_argument("--freq-corr", type=float, dest="freq_corr",
                        help="corrección de frecuencia en ppm del propio oscilador")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="diagnose.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    power = subparsers.add_parser("power", help="nivel de señal en vivo (dBFS)")
    _add_common(power)
    power.add_argument("--rounds", type=int, default=10, help="número de lecturas")
    power.add_argument("--interval", type=float, default=0.5, help="segundos por lectura")
    power.set_defaults(func=cmd_power)

    sweep = subparsers.add_parser("sweep", help="nivel por frecuencia, para encontrar el TX")
    _add_common(sweep)
    sweep.add_argument("--start", type=float, required=True, help="Hz inicial")
    sweep.add_argument("--stop", type=float, required=True, help="Hz final")
    sweep.add_argument("--step", type=float, default=500e3, help="Hz por paso")
    sweep.add_argument("--settle", type=float, default=0.15,
                       help="espera tras cambiar de frecuencia")
    sweep.add_argument("--interval", type=float, default=0.4, help="segundos de medición")
    sweep.set_defaults(func=cmd_sweep)

    tap = subparsers.add_parser("tap", help="guarda I/Q crudo a disco")
    _add_common(tap)
    tap.add_argument("--out", required=True, help="archivo de salida")
    tap.add_argument("--seconds", type=float, default=2.0, help="duración de la captura")
    tap.set_defaults(func=cmd_tap)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    if args.radio is None:
        args.radio = __import__("config").RX_MODE
    try:
        return args.func(args)
    except DeviceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
