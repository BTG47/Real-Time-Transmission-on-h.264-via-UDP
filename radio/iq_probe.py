#!/usr/bin/env python3
"""Mide una captura I/Q cruda (HackRF int8 o int16) sin depender de GNU Radio.

Reemplaza al probe_level.py que citaba la doc 12 y no existe. Da cifras que sí
son dBFS de amplitud (|x| = 1 es el fondo de escala, así que nada sale > +3 dB),
el DC aparte, el porcentaje de muestras en los topes del ADC y la potencia en
una banda estrecha, que es lo único que ve una portadora continua con claridad.

Ejemplos::

    python3 radio/iq_probe.py cap.bin --rate 8e6 --tone 1e6
    python3 radio/iq_probe.py cap.bin --rate 8e6 --tone 1e6 --off baseline.bin
    python3 radio/iq_probe.py gmsk.bin --band 1.5e6 --off baseline.bin   # SNR del TX continuo
"""

import argparse
import json
import sys

import numpy as np

SKIP_SAMPLES = 100_000          # arranque del USB: se descarta
RAIL = 0.99                     # |componente| >= RAIL cuenta como tope del ADC


def load(path, fmt="int8"):
    """Lee el archivo y devuelve un vector complejo normalizado a fondo de escala 1."""
    dtype, scale = (np.int8, 128.0) if fmt == "int8" else (np.int16, 32768.0)
    raw = np.fromfile(path, dtype=dtype).astype(np.float32) / scale
    n = len(raw) // 2
    iq = raw[0:2 * n:2] + 1j * raw[1:2 * n:2]
    return iq[SKIP_SAMPLES:]


def db(power):
    return 10.0 * np.log10(max(float(power), 1e-20))


def psd(iq, rate, nfft=65536):
    """PSD de Welch (Hann, 50 % solape) en dBFS por bin, eje de frecuencias centrado."""
    window = np.hanning(nfft)
    step = nfft // 2
    acc = np.zeros(nfft)
    count = 0
    for start in range(0, len(iq) - nfft, step):
        segment = iq[start:start + nfft] * window
        acc += np.abs(np.fft.fft(segment)) ** 2
        count += 1
    if count == 0:
        raise ValueError("captura demasiado corta para la PSD")
    # Normalizado para que la suma de todos los bins sea la potencia media (Parseval).
    acc /= count * np.sum(window ** 2) * nfft
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / rate))
    return freqs, np.fft.fftshift(acc)


def band_power_db(freqs, spectrum, center, width):
    mask = np.abs(freqs - center) <= width / 2
    return db(spectrum[mask].sum()) if mask.any() else float("-inf")


DC_GUARD_HZ = 50e3              # el LO del HackRF: se excluye de la potencia de banda


def band_power_no_dc_db(freqs, spectrum, width):
    """Potencia en ±width/2 alrededor del centro, sin los ±50 kHz del DC."""
    mask = (np.abs(freqs) <= width / 2) & (np.abs(freqs) > DC_GUARD_HZ)
    return db(spectrum[mask].sum()) if mask.any() else float("-inf")


def analyse(iq, rate, tone=None, tone_width=20e3, band=None):
    power = float(np.mean(np.abs(iq) ** 2))
    dc = complex(iq.mean())
    ac_power = max(power - abs(dc) ** 2, 1e-20)
    rails = float(np.mean((np.abs(iq.real) >= RAIL) | (np.abs(iq.imag) >= RAIL)))
    freqs, spectrum = psd(iq, rate)
    # El pico se busca fuera del DC (±50 kHz) para no confundirlo con el LO.
    search = np.abs(freqs) > 50e3
    peak_index = np.argmax(np.where(search, spectrum, 0.0))
    result = {
        "n": int(len(iq)),
        "rms_dbfs": db(power),
        "dc_dbfs": db(abs(dc) ** 2),
        "ac_rms_dbfs": db(ac_power),
        "peak_abs_dbfs": db(np.max(np.abs(iq)) ** 2),
        "rails_pct": 100.0 * rails,
        "spectral_peak_hz": float(freqs[peak_index]),
        "spectral_peak_dbfs": db(spectrum[peak_index]),
        "noise_floor_dbfs_per_bin": db(np.median(spectrum[search])),
    }
    if tone is not None:
        result["tone_band_dbfs"] = band_power_db(freqs, spectrum, tone, tone_width)
        mirror = band_power_db(freqs, spectrum, -tone, tone_width)
        result["tone_minus_mirror_db"] = result["tone_band_dbfs"] - mirror
        # SNR en 1,5 MHz (ancho aproximado de la GMSK de 1 Msym/s): potencia de la
        # portadora frente al piso de ruido por bin llevado a esa banda.
        bin_hz = rate / len(freqs)
        noise_db = result["noise_floor_dbfs_per_bin"] + 10 * np.log10(1.5e6 / bin_hz)
        result["snr_1p5mhz_db"] = result["tone_band_dbfs"] - noise_db
    if band is not None:
        result["band_dbfs"] = band_power_no_dc_db(freqs, spectrum, band)
    return result


def band_snr_db(on_dbfs, off_dbfs):
    """SNR de una señal ancha (GMSK continua) a partir de la banda con y sin TX."""
    on, off = 10 ** (on_dbfs / 10), 10 ** (off_dbfs / 10)
    return db(max(on - off, 1e-20) / off)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("capture")
    parser.add_argument("--rate", type=float, default=8e6, help="Fs de la captura (Hz)")
    parser.add_argument("--format", choices=("int8", "int16"), default="int8")
    parser.add_argument("--tone", type=float, help="offset esperado de la portadora (Hz, banda base)")
    parser.add_argument("--off", help="captura de referencia con el TX apagado")
    parser.add_argument("--band", type=float,
                        help="ancho (Hz) de la señal continua centrada en el LO; con --off da su SNR")
    parser.add_argument("--json", action="store_true", help="salida en JSON")
    args = parser.parse_args(argv)

    on = analyse(load(args.capture, args.format), args.rate, args.tone, band=args.band)
    report = {"capture": on}
    if args.off:
        off = analyse(load(args.off, args.format), args.rate, args.tone, band=args.band)
        report["reference"] = off
        if args.tone is not None:
            report["tone_over_reference_db"] = on["tone_band_dbfs"] - off["tone_band_dbfs"]
        if args.band is not None:
            report["band_snr_db"] = band_snr_db(on["band_dbfs"], off["band_dbfs"])

    if args.json:
        json.dump(report, sys.stdout, indent=2)
        print()
    else:
        for name, values in report.items():
            if isinstance(values, dict):
                print(f"[{name}]")
                for key, value in values.items():
                    print(f"  {key:26s} {value:.2f}" if isinstance(value, float)
                          else f"  {key:26s} {value}")
            else:
                print(f"{name}: {values:.2f} dB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
