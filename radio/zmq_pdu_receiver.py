import subprocess
try:
    import zmq
except ImportError:
    zmq = None
from typing import Callable, Optional
from packets.reassembler import Reassembler
from transport.datagram import parse_datagram
from radio.pmt_codec import decode_pdu_data, PmtDecodeError
from radio.framing import FecError, FramingError, decode_body
from radio.config_radio import ZMQ_RX_ENDPOINT, ZMQ_RX_CONNECT, ZMQ_RCVTIMEO_MS
from radio.debug_log import DebugReporter

TIMEOUT_EXCEPTION = getattr(zmq, "Again", TimeoutError)

class ZMQPduReceiver:
    def __init__(self, endpoint=None, context=None, socket=None, connect=None, rcvtimeo_ms=None, reporter=None,
                 unframe=decode_body):
        # `unframe` convierte lo que entrega el flowgraph de RX (payload + CRC +
        # paridad RS) en el payload. Las pruebas sin radio, que reciben la trama entera del TX,
        # pasan radio.framing.deframe.
        self._unframe = unframe
        self._owns_socket = socket is None
        self._owns_context = context is None
        self._context = context if context is not None else zmq.Context()
        self._socket = socket
        self.endpoint = endpoint if endpoint is not None else ZMQ_RX_ENDPOINT
        self.debug = reporter if reporter is not None else DebugReporter("RX")
        if self._socket is None:
            self._socket = self._context.socket(zmq.PULL)
            if connect if connect is not None else ZMQ_RX_CONNECT:
                self._socket.connect(self.endpoint)
            else:
                self._socket.bind(self.endpoint)
            self._socket.setsockopt(zmq.RCVTIMEO, rcvtimeo_ms if rcvtimeo_ms is not None else ZMQ_RCVTIMEO_MS)

    def recv_timeout(self) -> Optional[bytes]:
        """Siguiente datagrama válido, o None si el socket se quedó sin tiempo.

        Cuenta toda trama que llega, incluso las que no son un PDU de GNU Radio
        (ruido de RF). Antes esas tramas tumbaban el proceso con un
        PmtDecodeError; ahora se cuentan y se descartan, para poder distinguir
        'no llega nada' de 'llega pero no se puede demodular'.
        """
        while True:
            try:
                frame = self._socket.recv()
            except TIMEOUT_EXCEPTION:
                self.debug.incr("timeouts")
                self.debug.summary()
                return None
            self.debug.incr("tramas")
            self.debug.head(f"pdu {len(frame)}B", frame)
            try:
                datagram = decode_pdu_data(frame)
            except PmtDecodeError as error:
                self.debug.incr("no_pmt")
                self.debug.note(f"no_pmt: {error}")
                continue
            try:
                datagram = self._unframe(datagram)
            except FramingError as error:
                # Trama que ni el RS corrige o con CRC malo: se cuenta y se descarta,
                # el vídeo nunca ve bytes corruptos.
                self.debug.incr("fec_fail" if isinstance(error, FecError) else "crc_fail")
                self.debug.note(f"trama descartada: {error}")
                continue
            self.debug.incr("validas")
            self.debug.incr("bytes", len(datagram))
            self.debug.summary()
            return datagram

    def close(self) -> None:
        self.debug.summary(force=True, note="fin RX")
        if self._socket is not None:
            self._socket.close(0)
            self._socket = None
        if self._owns_context and self._context is not None:
            self._context.term()
            self._context = None

def run_recv_loop(rx, reassembler, on_nalu: Callable[[bytes], None], on_timeout: Callable[[], bool]) -> None:
    while True:
        datagram = rx.recv_timeout()
        if datagram is None:
            if on_timeout():
                return
            continue
        header, payload = parse_datagram(datagram)
        final_nalu = reassembler.feed(header, payload)
        if final_nalu is not None:
            rx.debug.incr("nalus")
            on_nalu(final_nalu)

def main() -> None:
    cmd = [
        "ffplay", "-fflags", "nobuffer", "-flags", "low_delay",
        "-framedrop", "-f", "h264", "-",
    ]
    video = []
    ffplay_process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def on_nalu(nalu_bytes: bytes) -> None:
        video.append(nalu_bytes)
        if ffplay_process.stdin is not None:
            ffplay_process.stdin.write(b"\x00\x00\x00\x01" + nalu_bytes)
            ffplay_process.stdin.flush()

    def on_timeout() -> bool:
        # El mensaje dice qué se recibió, para que un timeout sin datos sea
        # distinguible de uno con tramas que nunca cerraron un NALU.
        print(
            f"Tiempo de espera agotado tras {rx.debug.elapsed:.1f}s: "
            f"tramas={rx.debug.get('tramas')} validas={rx.debug.get('validas')} "
            f"no_pmt={rx.debug.get('no_pmt')} nalus={rx.debug.get('nalus')} "
            f"bytes={rx.debug.get('bytes')}"
        )
        if ffplay_process.stdin is not None:
            ffplay_process.stdin.close()
        ffplay_process.terminate()
        with open("reconstructed_rf", "wb") as f:
            for nalu in video:
                f.write(b"\x00\x00\x00\x01" + nalu)
        return True

    rx = ZMQPduReceiver()
    try:
        run_recv_loop(rx, Reassembler(), on_nalu, on_timeout)
    finally:
        rx.close()