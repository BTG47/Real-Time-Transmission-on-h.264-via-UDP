"""Volcado de diagnóstico del enlace de radio.

Solo escribe cuando RADIO_DEBUG=1 (ver radio.config_radio.debug_enabled).
Todo va a stderr para no mezclarse con los datos que viajan por stdout.

La idea es que, cuando el video no llega, estas líneas digan si el problema es
de TX (no sale nada por ZMQ), de RF (llegan bytes que no son datagramas) o de
reenensamblado (llegan datagramas pero nunca se cierra un NALU).
"""
import sys
import time

from radio.config_radio import debug_enabled


def hexdump(data, limit=24):
    """Bytes en hexadecimal, separados por espacios, recortados a `limit`."""
    shown = bytes(data[:limit])
    text = " ".join(f"{b:02x}" for b in shown)
    if len(data) > limit:
        text += " ..."
    return text


class DebugReporter:
    """Contadores del enlace + volcado de las primeras tramas.

    name        etiqueta de la línea ("TX" / "RX")
    period      cada cuántos segundos se imprime el resumen acumulado
    head        cuántas tramas iniciales se vuelcan en hexadecimal
    environ     se puede inyectar un dict para probar sin tocar os.environ
    out         destino (stderr por defecto)
    clock       time.monotonic inyectable para pruebas deterministas
    """

    def __init__(self, name, environ=None, period=2.0, head=3, out=None, clock=None):
        self.name = name
        self.period = period
        self.head_limit = head
        self.counts = {}
        self._env = environ
        self._out = out
        self._clock = clock or time.monotonic
        self._t0 = self._clock()
        self._last_summary = self._t0
        self._head_left = head
        self._head_done = False

    @property
    def enabled(self):
        return debug_enabled(self._env)

    @property
    def elapsed(self):
        return self._clock() - self._t0

    def _emit(self, text):
        print(f"[{self.name}] {text}", file=self._out or sys.stderr, flush=True)

    def note(self, text):
        """Línea suelta de diagnóstico (errores de demodulación, avisos)."""
        if self.enabled:
            self._emit(str(text))

    def incr(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n

    def get(self, key, default=0):
        return self.counts.get(key, default)

    def head(self, label, data):
        """Vuelca la trama en hexadecimal las primeras `head` veces."""
        if not self.enabled or self._head_done:
            return
        if self._head_left <= 0:
            self._head_done = True
            self._emit(f"{label}: no se vuelcan más tramas (--head exhausted)")
            return
        self._head_left -= 1
        self._emit(f"#{self.get('tramas')} {label}: {hexdump(data)}")
        if self._head_left == 0:
            self._head_done = True
            self._emit(f"(solo las primeras {self.head_limit} tramas en hexadecimal)")

    def _rate(self, key):
        elapsed = self.elapsed
        if elapsed <= 0:
            return 0.0
        return self.get(key) / elapsed

    def summary(self, force=False, note=None):
        """Resumen de contadores. Se imprime solo cada `period` segundos,
        salvo que se fuerce (para el cierre)."""
        if not self.enabled:
            return False
        now = self._clock()
        if not force and (now - self._last_summary) < self.period:
            return False
        self._last_summary = now
        elapsed = self.elapsed
        parts = [f"{elapsed:6.1f}s"]
        for key in sorted(self.counts):
            parts.append(f"{key}={self.counts[key]}")
        parts.append(f"tramas/s={self._rate('tramas'):.1f}")
        if note:
            parts.append(str(note))
        self._emit(" | ".join(parts))
        return True
