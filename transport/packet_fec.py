"""FEC de paquetes: Reed-Solomon de borrado (Cauchy, GF(256)) sobre grupos de datagramas.

El RS de radio/framing.py corrige bits sueltos dentro de una trama, pero una ráfaga de
interferencia de ~400 us (Bluetooth salta por toda la banda ISM) se lleva la trama entera.
Sin canal de retorno no hay reenvío, así que por cada K datagramas de vídeo se mandan M de
paridad; el receptor reconstruye hasta M datagramas perdidos de cada grupo
(docs/understanding/14_VIDEO_RF.md).

El código es sistemático: los datagramas de datos salen tal cual (con una cabecera de 6
bytes) y el receptor los entrega en cuanto llegan; solo un datagrama perdido espera a la
paridad de su grupo. Un grupo se cierra al juntar K datagramas o pasado `flush_s`, para que
la paridad no espere al vídeo cuando hay poco tráfico.

Formato en el aire (big-endian), delante de cada datagrama o bloque de paridad:
    grupo u16 | índice u8 | k u8 | m u8 | reservado u8
índice < k: datos (el datagrama tal cual). índice >= k: paridad de los k datagramas,
calculada sobre [longitud u16 + datagrama] rellenado con ceros hasta el más largo.
"""

import struct
import time

import numpy as np

FEC_HEADER = struct.Struct("!HBBBB")
FEC_HEADER_NBYTES = FEC_HEADER.size
GROUP_MOD = 1 << 16
MAX_SYMBOLS = 255


class FecFormatError(ValueError):
    """Bytes que no son un paquete FEC válido."""


# --- GF(256), polinomio 0x11d -------------------------------------------------------------

_EXP = np.zeros(512, dtype=np.uint8)
_LOG = np.zeros(256, dtype=np.int32)
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
_EXP[255:510] = _EXP[:255]


def gf_mul(a, b):
    """Producto en GF(256) elemento a elemento (escalares o arrays uint8)."""
    a = np.asarray(a, dtype=np.uint8)
    b = np.asarray(b, dtype=np.uint8)
    out = _EXP[(_LOG[a] + _LOG[b]) % 255]
    return np.where((a == 0) | (b == 0), 0, out).astype(np.uint8)


def gf_inv(a):
    if a == 0:
        raise ZeroDivisionError("0 no tiene inverso en GF(256)")
    return int(_EXP[255 - _LOG[a]])


def cauchy_row(parity_index, k, m):
    """Fila de la matriz de Cauchy: coeficientes 1/(x_p + y_i) con x_p = p, y_i = m + i."""
    return np.array([gf_inv(parity_index ^ (m + i)) for i in range(k)], dtype=np.uint8)


def gf_solve(rows, rhs):
    """Resuelve rows · X = rhs en GF(256) (Gauss-Jordan). rows: k x k, rhs: k x L."""
    a = np.array(rows, dtype=np.uint8)
    b = np.array(rhs, dtype=np.uint8)
    k = a.shape[0]
    for col in range(k):
        pivot = next((r for r in range(col, k) if a[r, col]), None)
        if pivot is None:
            raise FecFormatError("matriz singular: índices de paridad repetidos")
        if pivot != col:
            a[[col, pivot]] = a[[pivot, col]]
            b[[col, pivot]] = b[[pivot, col]]
        inv = gf_inv(int(a[col, col]))
        a[col] = gf_mul(a[col], inv)
        b[col] = gf_mul(b[col], inv)
        for r in range(k):
            if r != col and a[r, col]:
                factor = int(a[r, col])
                a[r] ^= gf_mul(a[col], factor)
                b[r] ^= gf_mul(b[col], factor)
    return b


def _symbols(datagrams):
    """[longitud u16 + datagrama] rellenado con ceros: una fila por datagrama."""
    width = 2 + max(len(d) for d in datagrams)
    out = np.zeros((len(datagrams), width), dtype=np.uint8)
    for row, data in enumerate(datagrams):
        out[row, :2] = np.frombuffer(struct.pack("!H", len(data)), dtype=np.uint8)
        out[row, 2:2 + len(data)] = np.frombuffer(bytes(data), dtype=np.uint8)
    return out


def encode_parity(datagrams, m):
    """Las m filas de paridad de un grupo (bytes cada una)."""
    k = len(datagrams)
    if k + m > MAX_SYMBOLS:
        raise ValueError(f"k + m = {k + m} > {MAX_SYMBOLS}")
    data = _symbols(datagrams)
    parity = []
    for p in range(m):
        row = np.zeros(data.shape[1], dtype=np.uint8)
        for i, coef in enumerate(cauchy_row(p, k, m)):
            row ^= gf_mul(data[i], coef)
        parity.append(row.tobytes())
    return parity


def recover(k, m, received):
    """Datagramas de datos a partir de k filas cualesquiera del grupo.

    received: {índice: bytes} con al menos k entradas (datos tal cual, paridad como fila).
    Devuelve {índice de datos: datagrama} para los k datos.
    """
    if len(received) < k:
        raise FecFormatError(f"faltan filas: {len(received)} de {k}")
    width = max(len(v) + 2 if i < k else len(v) for i, v in received.items())
    chosen = sorted(received)[:k]
    rows, rhs = [], []
    for index in chosen:
        if index < k:
            row = np.zeros(k, dtype=np.uint8)
            row[index] = 1
            symbol = _symbols([received[index]])[0]
        else:
            row = cauchy_row(index - k, k, m)
            symbol = np.frombuffer(received[index], dtype=np.uint8)
        padded = np.zeros(width, dtype=np.uint8)
        padded[:len(symbol)] = symbol
        rows.append(row)
        rhs.append(padded)
    solved = gf_solve(np.array(rows), np.array(rhs))
    out = {}
    for i in range(k):
        length = struct.unpack("!H", solved[i, :2].tobytes())[0]
        if length > width - 2:
            raise FecFormatError(f"longitud reconstruida imposible: {length}")
        out[i] = solved[i, 2:2 + length].tobytes()
    return out


# --- emisor y receptor ---------------------------------------------------------------------

class FecEncoder:
    """Agrupa datagramas y añade M de paridad por grupo de hasta K."""

    def __init__(self, k, m, flush_s=0.1, clock=time.monotonic):
        if not 1 <= k or k + m > MAX_SYMBOLS or m < 0:
            raise ValueError(f"k={k}, m={m} fuera de rango")
        self.k, self.m, self.flush_s = k, m, flush_s
        self._clock = clock
        self.group = 0
        self._pending = []
        self._opened = None
        self.data_packets = 0
        self.parity_packets = 0

    def add(self, datagram):
        """Paquetes a enviar ya: el de datos y, si el grupo se llenó, su paridad."""
        if not self._pending:
            self._opened = self._clock()
        index = len(self._pending)
        self._pending.append(bytes(datagram))
        self.data_packets += 1
        out = [FEC_HEADER.pack(self.group, index, 0, self.m, 0) + bytes(datagram)]
        if len(self._pending) >= self.k:
            out += self._close()
        return out

    def poll(self):
        """Cierra el grupo abierto si lleva más de flush_s; devuelve su paridad (o [])."""
        if self._pending and self._clock() - self._opened >= self.flush_s:
            return self._close()
        return []

    def flush(self):
        return self._close() if self._pending else []

    def _close(self):
        k = len(self._pending)
        out = []
        if self.m:
            for p, row in enumerate(encode_parity(self._pending, self.m)):
                out.append(FEC_HEADER.pack(self.group, k + p, k, self.m, 0) + row)
            self.parity_packets += self.m
        self._pending = []
        self.group = (self.group + 1) % GROUP_MOD
        return out


class FecDecoder:
    """Entrega datagramas en cuanto llegan y reconstruye los perdidos con la paridad."""

    def __init__(self, max_groups=64):
        self.max_groups = max_groups
        self._groups = {}
        self._order = []
        self.data_received = 0
        self.parity_received = 0
        self.recovered = 0
        self.unrecoverable = 0
        self.bad = 0

    def push(self, packet):
        """Datagramas nuevos que se pueden entregar a partir de este paquete."""
        if len(packet) < FEC_HEADER_NBYTES:
            self.bad += 1
            return []
        group, index, k, m, _ = FEC_HEADER.unpack_from(packet)
        body = bytes(packet[FEC_HEADER_NBYTES:])
        state = self._groups.get(group)
        if state is None:
            state = {"rows": {}, "k": None, "m": m, "delivered": set(), "done": False}
            self._groups[group] = state
            self._order.append(group)
            self._expire()
        if k:                                       # paridad: ahora se sabe el tamaño del grupo
            state["k"] = k
            self.parity_received += 1
        out = []
        if not k:
            self.data_received += 1
            if index not in state["delivered"]:
                state["delivered"].add(index)
                out.append(body)
        state["rows"][index] = body
        if state["k"] is not None and not state["done"]:
            out += self._try_recover(state)
        return out

    def _try_recover(self, state):
        k, m = state["k"], state["m"]
        missing = [i for i in range(k) if i not in state["delivered"]]
        if not missing:
            state["done"] = True
            return []
        if len(state["rows"]) < k:
            return []
        try:
            data = recover(k, m, state["rows"])
        except FecFormatError:
            self.bad += 1
            state["done"] = True
            return []
        state["done"] = True
        out = []
        for i in missing:
            state["delivered"].add(i)
            out.append(data[i])
            self.recovered += 1
        return out

    def _expire(self):
        while len(self._order) > self.max_groups:
            old = self._order.pop(0)
            state = self._groups.pop(old, None)
            if state and state["k"] is not None and not state["done"]:
                self.unrecoverable += sum(1 for i in range(state["k"])
                                          if i not in state["delivered"])

    def stats(self):
        return {"fec_data": self.data_received, "fec_parity": self.parity_received,
                "fec_recovered": self.recovered, "fec_unrecoverable": self.unrecoverable,
                "fec_bad": self.bad}
