from abc import ABC, abstractmethod
from packets.packetizer import NALUPacket

class Transport(ABC):

    @abstractmethod
    def send_packet(self, packet:NALUPacket) -> int:
        pass

    @abstractmethod
    def send_bytes(self, data: bytes) -> int:
        """Envía bytes crudos por el camino que elija config.TRANSPORT.

        Sin VideoHeader ni packetizer: es la ruta de la Fase 1 (1 byte) y de la
        Fase 2 (4 bytes) de send_only_4_bytes/. send_packet sigue siendo la
        ruta de vídeo y no cambia.
        """
        pass

    @abstractmethod
    def close(self) -> None:
        pass


