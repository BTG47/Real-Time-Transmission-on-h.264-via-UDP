"""Reordenación por secuencia en el receptor, con plazo.

Con FEC de paquetes un datagrama perdido llega reconstruido unos ms después que los
siguientes. El decodificador H.264 necesita los slices en orden, así que se retienen los que
llegan detrás de un hueco hasta que el hueco se llena o vence el plazo (y entonces se da
por perdido). Sin huecos no añade latencia.
"""

import time


class ReorderBuffer:
    def __init__(self, deadline_s=0.15, clock=time.monotonic):
        self.deadline_s = deadline_s
        self._clock = clock
        self._next = None
        self._held = {}             # seq -> (llegada, datagrama)
        self.skipped = 0
        self.late = 0

    def push(self, seq, item):
        """Lo que se puede entregar en orden tras recibir `seq`."""
        if self._next is None:
            self._next = seq
        if seq < self._next:
            self.late += 1           # ya se dio por perdido: llega tarde
            return []
        self._held.setdefault(seq, (self._clock(), item))
        return self._release()

    def poll(self):
        """Entrega lo retenido cuyo hueco venció el plazo."""
        return self._release()

    def _release(self):
        out = []
        now = self._clock()
        while self._held:
            if self._next in self._held:
                out.append(self._held.pop(self._next)[1])
                self._next += 1
                continue
            oldest = min(arrived for arrived, _ in self._held.values())
            if now - oldest < self.deadline_s:
                break
            # El hueco no se llenó a tiempo: se salta hasta el siguiente retenido.
            following = min(self._held)
            self.skipped += following - self._next
            self._next = following
        return out

    def flush(self):
        out = [self._held[s][1] for s in sorted(self._held)]
        self._held.clear()
        return out
