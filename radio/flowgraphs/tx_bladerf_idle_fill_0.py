"""TX continuo: tramas cuando las hay, relleno pseudoaleatorio (PN9) cuando no.

Sustituye a ``pdu_to_tagged_stream`` delante de ``gmsk_mod`` en los flowgraphs de TX.
Con ráfagas, el sumidero del bladeRF solo envía buffers llenos de 4096 muestras: una
trama que cruza el borde de un buffer sale partida por un hueco (≈ 896/4096 ≈ 22 % de
las tramas de la Fase 1, ver docs/understanding/13 e issue #2), y la recuperación de
reloj del RX tiene que volver a engancharse en cada ráfaga. Con este bloque el
modulador nunca se queda sin muestras: el sumidero marca el ritmo y lo que no es trama
es relleno.

El relleno es una secuencia PN9 (x^9 + x^5 + 1), no 0101: con BT 0,3 el 0101 sale casi como
una portadora pura que en el RX cae en DC; el quitador de DC (x - IIR, ~2 ms) la aprende y,
al llegar una trama, resta una "DC" vieja que la corrompe (medido: 31/60 tramas detectadas
con 0101 frente a 60/60 con PN9, CFO 0; docs/understanding/14). La PN9 tiene el espectro
de los datos. Un access code de 64 bits con umbral 4 casi nunca aparece por azar
(~4e-14 por bit) y además el RX exige que las dos longitudes del header coincidan.

Sale **un bit por byte** (``gmsk_mod`` con ``do_unpack=False``). El buffer mínimo de GNU
Radio es una página (4096 elementos): en bits son ~4 ms de relleno por delante de una
trama nueva, en bytes serían ~33 ms.

La cola de tramas está acotada: si el emisor manda más de lo que cabe en el aire, se
descartan las más antiguas (contadas en ``dropped``) en vez de acumular latencia.

Este archivo es a la vez el módulo que importan las pruebas y el código del bloque
``epy_block`` de los .grc (``radio/grc_sync.py`` lo copia), así que no puede importar
nada del repo: solo numpy, pmt y gnuradio.
"""

import collections
import threading

import numpy as np
import pmt
from gnuradio import gr

def _pn9():
    """Una vuelta (511 bits) de la PN9 x^9 + x^5 + 1, semilla 0x1FF."""
    state, out = 0x1FF, []
    for _ in range(511):
        out.append(state & 1)
        state = ((state << 1) | (((state >> 8) ^ (state >> 4)) & 1)) & 0x1FF
    return np.array(out, dtype=np.uint8)


IDLE_BITS = _pn9()


class blk(gr.sync_block):
    """Fuente de bits: PDUs de la entrada 'pdus' o relleno PN9 si no hay."""

    def __init__(self, max_queue=32):
        gr.sync_block.__init__(self, name="Idle fill (TX continuo)",
                               in_sig=None, out_sig=[np.uint8])
        self.max_queue = int(max_queue)
        self.message_port_register_in(pmt.intern("pdus"))
        self.set_msg_handler(pmt.intern("pdus"), self.handle_pdu)
        self._queue = collections.deque()
        self._lock = threading.Lock()
        self._current = None
        self._pos = 0
        self._idle_phase = 0
        self.frames_in = 0
        self.frames_out = 0
        self.dropped = 0
        self.idle_bits = 0
        self.bad_pdus = 0

    def handle_pdu(self, msg):
        try:
            data = pmt.u8vector_elements(pmt.cdr(msg))
        except Exception:                      # noqa: BLE001 - un PDU raro no tumba el TX
            self.bad_pdus += 1
            return
        bits = np.unpackbits(np.asarray(data, dtype=np.uint8))
        with self._lock:
            self.frames_in += 1
            self._queue.append(bits)
            while len(self._queue) > self.max_queue:
                self._queue.popleft()
                self.dropped += 1

    def _next_frame(self):
        with self._lock:
            if not self._queue:
                return None
            return self._queue.popleft()

    def work(self, input_items, output_items):
        out = output_items[0]
        n = len(out)
        i = 0
        while i < n:
            if self._current is None:
                self._current = self._next_frame()
                self._pos = 0
                if self._current is None:
                    break
            take = min(n - i, len(self._current) - self._pos)
            out[i:i + take] = self._current[self._pos:self._pos + take]
            i += take
            self._pos += take
            if self._pos >= len(self._current):
                self._current = None
                self.frames_out += 1
        if i < n:
            count = n - i
            phase = self._idle_phase
            out[i:n] = np.resize(np.roll(IDLE_BITS, -phase), count)
            self._idle_phase = (phase + count) % len(IDLE_BITS)
            self.idle_bits += count
        return n

    def stop(self):
        print(f"[idle_fill] tramas_in={self.frames_in} tramas_out={self.frames_out} "
              f"descartadas={self.dropped} pdus_malos={self.bad_pdus} "
              f"bits_relleno={self.idle_bits}", flush=True)
        return True


IdleFill = blk
