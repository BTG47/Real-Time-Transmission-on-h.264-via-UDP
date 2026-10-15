import time
from typing import Optional
from transport.video_header import VideoHeader

# Un NALU incompleto no se puede reconstruir si se perdió un fragmento: sin canal de
# retorno nadie lo reenvía. Se descarta pasado este tiempo, o cuando hay demasiados
# pendientes, en vez de crecer sin límite.
MAX_PENDING_NALUS = 64
MAX_PENDING_AGE_S = 2.0


class Reassembler:
    def __init__(self, max_pending=MAX_PENDING_NALUS, max_age_s=MAX_PENDING_AGE_S,
                 clock=time.monotonic):
        self.pending_nalus = {}
        self.max_pending = max_pending
        self.max_age_s = max_age_s
        self._clock = clock
        self.evicted = 0

    @property
    def pending_count(self) -> int:
        return len(self.pending_nalus)

    def _evict(self):
        now = self._clock()
        for nalu_id in [k for k, v in self.pending_nalus.items()
                        if now - v["first_seen"] > self.max_age_s]:
            del self.pending_nalus[nalu_id]
            self.evicted += 1
        while len(self.pending_nalus) > self.max_pending:
            oldest = min(self.pending_nalus, key=lambda k: self.pending_nalus[k]["first_seen"])
            del self.pending_nalus[oldest]
            self.evicted += 1

    def feed(self, header: VideoHeader, payload: bytes) -> Optional[bytes]:
        nalu_id = header.nalu_id
        index = header.fragment_index
        count = header.fragment_count

        if count <= 0:
            return None
        if not 0 <= index < count:
            return None
        if header.payload_size != len(payload):
            return None

        # Atajo: un NALU de un solo fragmento (lo normal con slice-max-size) no se guarda.
        if count == 1:
            self._evict()
            return payload

        entry = self.pending_nalus.get(nalu_id)
        if entry is None:
            entry = {"fragment_count": count, "fragments": {}, "first_seen": self._clock()}
            self.pending_nalus[nalu_id] = entry
        elif entry["fragment_count"] != count:
            return None

        entry["fragments"][index] = payload

        if len(entry["fragments"]) == entry["fragment_count"]:
            final_nalu = b"".join(entry["fragments"][i] for i in range(entry["fragment_count"]))
            del self.pending_nalus[nalu_id]
            return final_nalu
        self._evict()
        return None
