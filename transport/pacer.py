"""Token bucket de bits en el aire.

El TX continuo emite a la tasa de símbolo fija (1 Mbit/s); si el emisor de vídeo manda más,
las tramas se acumulan en la cola del idle fill (latencia) y luego se descartan. El pacer
limita lo que sale de la aplicación al presupuesto de config.RADIO_AIR_BUDGET_BPS, contando
los bits reales en el aire (datagrama + preámbulo + cabecera + CRC + paridad RS).
"""

import time


class Pacer:
    def __init__(self, rate_bps, burst_bits=None, clock=time.monotonic, sleep=time.sleep):
        if rate_bps <= 0:
            raise ValueError("rate_bps debe ser > 0")
        self.rate_bps = float(rate_bps)
        # Por defecto, 50 ms de ráfaga: absorbe los NALU de un frame sin dejar crecer la cola.
        self.burst_bits = float(burst_bits if burst_bits is not None else rate_bps * 0.05)
        self._clock = clock
        self._sleep = sleep
        self._tokens = self.burst_bits
        self._last = clock()
        self.waited_s = 0.0
        self.bits = 0

    def _refill(self):
        now = self._clock()
        self._tokens = min(self.burst_bits, self._tokens + (now - self._last) * self.rate_bps)
        self._last = now

    def wait(self, nbits):
        """Bloquea hasta poder gastar `nbits` y los gasta. Devuelve los segundos esperados."""
        self._refill()
        waited = 0.0
        if self._tokens < nbits:
            # Una trama mayor que la ráfaga entera también pasa: espera a tener la ráfaga.
            need = min(nbits, self.burst_bits) - self._tokens
            if need > 0:
                delay = need / self.rate_bps
                self._sleep(delay)
                waited = delay
                self._refill()
        self._tokens -= nbits
        self.bits += nbits
        self.waited_s += waited
        return waited
