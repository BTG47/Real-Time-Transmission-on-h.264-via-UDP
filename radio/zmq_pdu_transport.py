try:
    import zmq
except ImportError:
    zmq = None
from transport.transport import Transport
from transport.datagram import build_datagram
from radio.pmt_codec import encode_u8vector_pdu
from radio.framing import build_frame
import time

from radio.config_radio import ZMQ_TX_ENDPOINT, ZMQ_TX_BIND, ZMQ_PEER_WAIT_MS
from radio.debug_log import DebugReporter
from packets.packetizer import NALUPacket

SNDTIMEOUT_EXCEPTION = getattr(zmq, "Again", TimeoutError)
POLL_INTERVAL_S = 0.1


class NoPeerError(RuntimeError):
    """El PUSH no tiene ningún PULL conectado tras varios intentos."""


class ZMQPduTransport(Transport):
    def __init__(self, endpoint=None, context=None, socket=None, bind=None, reporter=None):
        self._owns_socket = socket is None
        self._owns_context = context is None
        self._context = context if context is not None else zmq.Context()
        self._socket = socket
        self.endpoint = endpoint if endpoint is not None else ZMQ_TX_ENDPOINT
        self.debug = reporter if reporter is not None else DebugReporter("TX")
        if self._socket is None:
            self._socket = self._context.socket(zmq.PUSH)
            if bind if bind is not None else ZMQ_TX_BIND:
                self._socket.bind(self.endpoint)
            else:
                self._socket.connect(self.endpoint)
            
    def send_packet(self, packet: NALUPacket) -> int:
        datagram = build_datagram(packet)
        # La cabecera se arma aquí, no con un bloque del flowgraph: el
        # protocol_formatter_bb de GNU Radio se come el payload y el TX
        # transmitía solo cabeceras. Ver radio/framing.py.
        frame = encode_u8vector_pdu(build_frame(datagram))
        self.debug.incr("intentos")
        # El volcado va ANTES del envío a propósito: send() se bloquea si no hay
        # PULL conectado, y en ese caso es justo cuando hay que ver qué se intentó.
        self.debug.head(f"pdu {len(frame)}B datagrama {len(datagram)}B", datagram)
        self._send(frame)
        self.debug.incr("tramas")
        self.debug.incr("bytes", len(datagram))
        self.debug.summary()
        return len(datagram)

    def send_bytes(self, data: bytes) -> int:
        """Payload crudo, sin VideoHeader. Sigue pasando por radio/framing.py.

        El RX necesita el access code delante para que el correlator dispare:
        lo que se omite aquí es solo la cabecera de vídeo, no la de RF.
        """
        frame = encode_u8vector_pdu(build_frame(data))
        self.debug.incr("intentos")
        self.debug.head(f"pdu {len(frame)}B crudo {len(data)}B", data)
        self._send(frame)
        self.debug.incr("tramas")
        self.debug.incr("bytes", len(data))
        self.debug.summary()
        return len(data)

    def has_peer(self) -> bool:
        """True si hay al menos un PULL conectado.

        Un PUSH con bind no bloquea en send() hasta llenarse su cola, así que el
        primer síntoma del flowgraph de TX caído es un silencio de varios
        segundos. Con ZMQ_EVENTS se puede preguntar antes: sin suscriptores,
        POLLOUT no está activo.
        """
        if self._socket is None or zmq is None:
            return False
        try:
            return bool(self._socket.getsockopt(zmq.EVENTS) & zmq.POLLOUT)
        except zmq.ZMQError:
            return False

    def _no_peer_error(self, cause=None):
        return NoPeerError(
            f"nadie está escuchando en {self.endpoint} tras esperar "
            f"{ZMQ_PEER_WAIT_MS} ms; ¿está corriendo el flowgraph de TX? "
            f"(run_radio.py --tx)")

    def _wait_for_peer(self) -> bool:
        """Espera a que aparezca un PULL conectado, hasta ZMQ_PEER_WAIT_MS.

        Preguntar con ZMQ_EVENTS es barato; el send() bloqueado no lo es: se
        queda dentro de poll() y además enmascara el síntoma (la cola local se
        llena y el proceso parece vivo sin avanzar).
        """
        started = time.monotonic()
        deadline = started + ZMQ_PEER_WAIT_MS / 1000.0
        while True:
            now = time.monotonic()
            if self.has_peer():
                waited_ms = int((now - started) * 1000)
                if waited_ms:
                    self.debug.incr("espera_peer_ms", waited_ms)
                    self.debug.note(f"apareció un PULL conectado tras {waited_ms} ms")
                return True
            if now >= deadline:
                waited_ms = int((now - started) * 1000)
                self.debug.incr("sin_destino")
                self.debug.incr("espera_peer_ms", waited_ms)
                self.debug.note(
                    f"sin destinatario: nadie escucha en {self.endpoint} "
                    f"tras {waited_ms} ms")
                return False
            time.sleep(POLL_INTERVAL_S)

    def _send(self, frame: bytes) -> None:
        if not self._wait_for_peer():
            raise self._no_peer_error()
        try:
            self._socket.send(frame, flags=zmq.NOBLOCK)
        except SNDTIMEOUT_EXCEPTION as error:
            # Hay PULL pero su cola está llena: sí es un destinatario lento.
            self.debug.incr("cola_llena")
            self.debug.note("el PULL no drena: su cola está llena")
            raise NoPeerError(
                f"el PULL de {self.endpoint} no acepta más tramas "
                f"(cola llena); puede estar muerto o más lento que el TX") from error

    def close(self) -> None:
        self.debug.summary(force=True, note="fin TX")
        if self._socket is not None:
            self._socket.close(0)
            self._socket = None
        if self._owns_context and self._context is not None:
            self._context.term()
            self._context = None
