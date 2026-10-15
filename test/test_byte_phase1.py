"""Fase 1 (send_only_4_bytes/): el envío de 1 byte y la medida de pérdida.

Son tres cosas las que hay que poder probar sin hardware:

1. El switch realmente manda bytes crudos — el RX debe recibir exactamente el
   byte, sin los 24 B de VideoHeader, pero sí con la cabecera de RF delante.
2. El bucle de TX mantiene la tasa y cuenta bien lo que envía, porque el % de
   pérdida se calcula con ese número.
3. La secuencia de 8 bits detecta huecos y corrupción sin deshacerse cuando
   el contador da la vuelta.
"""

import unittest

from radio.framing import ACCESS_CODE_NBYTES, PREAMBLE_NBYTES, access_code_bytes, deframe
from radio.pmt_codec import decode_pdu_data
from send_only_4_bytes.rx_byte import ByteSequence
from send_only_4_bytes.tx_byte import expected_count, loop
from transport.udp_transport import UdpTransport


class FakeClock:
    """Reloj manual: el bucle solo avanza cuando duerme."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeUdpSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((data, address))
        return len(data)

    def close(self):
        pass


class FakeZmqSocket:
    def __init__(self):
        self.sent = []

    def send(self, frame, flags=None):
        self.sent.append(frame)
        return len(frame)

    def bind(self, endpoint):
        self.bound = endpoint

    def getsockopt(self, option):
        import zmq
        return zmq.POLLOUT

    def close(self, linger=0):
        pass


class FakeZmqContext:
    def socket(self, stype):
        return FakeZmqSocket()


class TestSecuenciaDeBytes(unittest.TestCase):
    def test_secuencia_perfecta(self):
        seq = ByteSequence(first=0)
        for value in range(10):
            seq.feed(bytes([value]))
        self.assertEqual(seq.recibidos, 10)
        self.assertEqual(seq.coinciden, 10)
        self.assertEqual(seq.perdidos, 0)
        self.assertEqual(seq.discontinuidades, 0)
        self.assertTrue(seq.en_orden)
        self.assertEqual(seq.perdidos_pct, 0.0)

    def test_hueco_se_cuenta_como_perdido(self):
        # Se enviaron 0,1,2,3,4,5 y llegaron 0,1,2,5: se cayeron 3 y 4.
        seq = ByteSequence()
        for value in (0, 1, 2, 5):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 2)
        self.assertEqual(seq.discontinuidades, 1)
        self.assertFalse(seq.en_orden)

    def test_hueco_que_cruza_la_vuelta_del_contador(self):
        # 254, 255, 5: entre 0 y 4 se perdieron 5 tramas, y la vuelta no se
        # confunde con un hueco porque el delta sigue siendo pequeño.
        seq = ByteSequence()
        for value in (254, 255, 5):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 5)
        self.assertEqual(seq.corruptos, 0)

    def test_duelta_del_contador_no_es_perdida(self):
        # 254 -> 255 -> 0 -> 1 -> 2 es la vuelta normal del byte, no un hueco.
        seq = ByteSequence()
        for value in (254, 255, 0, 1, 2):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 0)
        self.assertEqual(seq.corruptos, 0)
        self.assertTrue(seq.en_orden)

    def test_salto_largo_es_ambiguo_y_se_cuenta_como_corrupcion(self):
        # 10, 11, 3 puede ser "se perdieron 247 tramas" o "un byte corrompido
        # que retrocede 9". Con un solo byte no se puede deshacer, y como la
        # medida buena de pérdida es enviados-recibidos del orquestador, aquí
        # se opta por no inflar perdidos.
        seq = ByteSequence()
        for value in (10, 11, 3):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 0)
        self.assertEqual(seq.corruptos, 1)
        self.assertEqual(seq.discontinuidades, 1)

    def test_salto_atras_es_corrupcion(self):
        # 0 -> 1 -> 4 -> 3: 4 es adelante (se perdieron 2 y 3), 3 va hacia atrás.
        seq = ByteSequence()
        for value in (0, 1, 4, 3):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 2)
        self.assertEqual(seq.corruptos, 1)
        self.assertEqual(seq.discontinuidades, 2)

    def test_duplicado_no_alarga_la_perdida(self):
        seq = ByteSequence()
        for value in (0, 1, 1, 2):
            seq.feed(bytes([value]))
        self.assertEqual(seq.duplicados, 1)
        self.assertEqual(seq.perdidos, 0)
        self.assertEqual(seq.recibidos, 4)

    def test_primera_trama_se_comprueba_si_se_declara(self):
        ok = ByteSequence(first=0)
        ok.feed(b"\x00")
        self.assertTrue(ok.primero_correcto)

        ko = ByteSequence(first=0)
        ko.feed(b"\x07")
        self.assertFalse(ko.primero_correcto)

        sin_espera = ByteSequence()
        sin_espera.feed(b"\x07")
        self.assertIsNone(sin_espera.primero_correcto)

    def test_tramas_de_talla_distinta_no_entran_en_la_secuencia(self):
        seq = ByteSequence()
        seq.feed(b"")
        seq.feed(b"\x00\x01")
        self.assertEqual(seq.tallas_malas, 2)
        self.assertEqual(seq.recibidos, 0)

    def test_porcentaje_de_perdida(self):
        seq = ByteSequence()
        for value in (0, 1, 2, 3, 4, 9):
            seq.feed(bytes([value]))
        self.assertEqual(seq.perdidos, 4)
        self.assertAlmostEqual(seq.perdidos_pct, 100.0 * 4 / 10)

    def test_resumen_es_parseable(self):
        seq = ByteSequence(first=0)
        seq.feed(b"\x00")
        line = seq.resumen()
        self.assertTrue(line.startswith("RESUMEN_RX "))
        self.assertIn("recibidos=1", line)
        self.assertIn("orden=ok", line)


class TestBucleDeTx(unittest.TestCase):
    def test_cuenta_exactamente_las_tramas_previstas(self):
        clock = FakeClock()
        enviadas = []
        result = loop(enviadas.append, seconds=1.0, interval=0.1,
                      clock=clock, sleep=clock.sleep)
        # ±1: el calendario acumula 0.1*10 = 0.999... en coma flotante y cabe
        # una trama más. No es un fallo del bucle: el % de pérdida se calcula
        # con `enviados`, que es el número real, no con el teórico.
        self.assertAlmostEqual(result["enviados"], expected_count(1.0, 0.1), delta=1)
        self.assertEqual(expected_count(1.0, 0.1), 10)
        self.assertEqual(result["errores"], 0)
        self.assertIsNone(result["fatal"])

    def test_el_payload_es_un_byte_de_contador(self):
        clock = FakeClock()
        enviadas = []
        loop(enviadas.append, seconds=0.4, interval=0.1, start=0,
             clock=clock, sleep=clock.sleep)
        self.assertEqual([bytes([i]) for i in range(4)], enviadas)
        self.assertTrue(all(len(v) == 1 for v in enviadas))

    def test_el_contador_da_la_vuelta_a_256(self):
        clock = FakeClock()
        enviadas = []
        loop(enviadas.append, seconds=25.6, interval=1.0, start=254,
             clock=clock, sleep=clock.sleep)
        self.assertEqual(enviadas[0], b"\xfe")
        self.assertEqual(enviadas[1], b"\xff")
        self.assertEqual(enviadas[2], b"\x00")

    def test_un_error_detiene_el_bucle(self):
        class NoPeerError(RuntimeError):
            pass

        clock = FakeClock()

        def roto(data):
            raise NoPeerError("nadie escucha")

        result = loop(roto, seconds=10.0, interval=0.1,
                      clock=clock, sleep=clock.sleep)
        self.assertEqual(result["enviados"], 0)
        self.assertEqual(result["errores"], 1)
        self.assertIn("NoPeerError", result["fatal"])


class TestSendBytes(unittest.TestCase):
    def test_udp_manda_el_byte_crudo_sin_cabecera_de_video(self):
        transport = UdpTransport()
        transport.sender_socket.close()   # el socket real no se usa aquí
        transport.sender_socket = FakeUdpSocket()
        try:
            sent = transport.send_bytes(b"\x2a")
        finally:
            transport.close()
        data, address = transport.sender_socket.sent[0]
        self.assertEqual(sent, 1)
        self.assertEqual(data, b"\x2a")
        # 24 B de VideoHeader no están en el camino de la Fase 1.
        self.assertNotEqual(len(data), 25)

    def test_radio_envuelve_el_byte_en_la_trama_de_rf(self):
        from radio.zmq_pdu_transport import ZMQPduTransport

        sock = FakeZmqSocket()
        transport = ZMQPduTransport(socket=sock, context=FakeZmqContext())
        transport.send_bytes(b"\x2a")
        pdu = decode_pdu_data(sock.sent[0])
        # El access code tiene que estar delante: sin él el correlator no dispara.
        self.assertEqual(pdu[PREAMBLE_NBYTES:PREAMBLE_NBYTES + ACCESS_CODE_NBYTES],
                         access_code_bytes())
        self.assertEqual(deframe(pdu), b"\x2a")

    def test_udp_y_radio_entienden_por_lo_mismo(self):
        """El payload que recibe el RX tiene que ser el byte original en las dos rutas."""
        from radio.zmq_pdu_transport import ZMQPduTransport

        sock = FakeZmqSocket()
        radio = ZMQPduTransport(socket=sock, context=FakeZmqContext())
        radio.send_bytes(b"\x7f")
        self.assertEqual(deframe(decode_pdu_data(sock.sent[0])), b"\x7f")

        udp = UdpTransport()
        udp.sender_socket.close()         # el socket real no se usa aquí
        udp.sender_socket = FakeUdpSocket()
        try:
            udp.send_bytes(b"\x7f")
        finally:
            udp.close()
        self.assertEqual(udp.sender_socket.sent[0][0], b"\x7f")


class TestComplejidadDeLaFase1(unittest.TestCase):
    """La Fase 1 es la versión simple: sus ficheros no arrastran el pipeline de vídeo.

    Se comprueban los imports reales con ast, no el texto: los docstrings de
    rx_byte.py mencionan a propósito Reassembler y ffplay para decir que no se
    usan.
    """

    VIDEO_IMPORTS = (
        "ffmpeg_video_source",
        "packets.packetizer",
        "packets.reassembler",
        "transport.datagram",
        "transport.video_header",
        "metrics.reciever_metrics",
    )

    def _imports(self, nombre):
        import ast
        from pathlib import Path

        origen = (Path(__file__).resolve().parent.parent
                  / "send_only_4_bytes" / nombre).read_text()
        nombres = set()
        for nodo in ast.walk(ast.parse(origen)):
            if isinstance(nodo, ast.Import):
                nombres.update(alias.name for alias in nodo.names)
            elif isinstance(nodo, ast.ImportFrom) and nodo.module:
                nombres.add(nodo.module)
                nombres.update(f"{nodo.module}.{a.name}" for a in nodo.names)
        return nombres

    def test_tx_no_importa_video(self):
        nombres = self._imports("tx_byte.py")
        for modulo in self.VIDEO_IMPORTS:
            self.assertFalse(any(n == modulo or n.startswith(modulo + ".")
                                 for n in nombres),
                             f"tx_byte.py importa {modulo}")

    def test_rx_no_importa_video(self):
        nombres = self._imports("rx_byte.py")
        for modulo in self.VIDEO_IMPORTS:
            self.assertFalse(any(n == modulo or n.startswith(modulo + ".")
                                 for n in nombres),
                             f"rx_byte.py importa {modulo}")

    def test_rx_usa_el_receptor_de_radio_crudo(self):
        self.assertIn("radio.zmq_pdu_receiver", self._imports("rx_byte.py"))

    def test_tx_pasa_por_el_switch_de_transporte(self):
        nombres = self._imports("tx_byte.py")
        self.assertTrue(any("transport_factory" in n for n in nombres),
                        "tx_byte.py debe usar get_transport(), no un transporte concreto")


class TestOrquestador(unittest.TestCase):
    """Dos trampas que costaron encontrar en run_phase1.sh.

    1. El main() de los flowgraphs generados hace `input(...)`
       envuelto en `except EOFError: pass`: sin un stdin abierto el flowgraph
       se sale solo nada más arrancar.
    2. run_radio.py lanza al hijo con subprocess.run y NO reenvía señales:
       matar solo al padre deja al flowgraph huérfano reteniendo el SDR
       (comprobado en vivo: el hijo sigue con el sink en marcha).
    """

    def _script(self):
        from pathlib import Path
        return (Path(__file__).resolve().parent.parent
                / "send_only_4_bytes" / "run_phase1.sh").read_text()

    def _ruta(self):
        from pathlib import Path
        return Path(__file__).resolve().parent.parent / "send_only_4_bytes" / "run_phase1.sh"

    def test_el_script_es_bash_valido(self):
        import subprocess
        res = subprocess.run(["bash", "-n", str(self._ruta())],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_los_flowgraphs_arrancan_en_su_propio_grupo(self):
        codigo = self._script()
        self.assertEqual(codigo.count('setsid "$PY" radio/run_radio.py'), 2,
                         "RX y TX tienen que salir con setsid")
        self.assertIn('kill -TERM -- "-$pg"', codigo)
        self.assertIn('kill -KILL -- "-$pg"', codigo)

    def test_los_flowgraphs_tienen_stdin_bloqueante(self):
        codigo = self._script()
        self.assertIn('exec 6<>', codigo, "fifo abierto en los dos extremos")
        self.assertEqual(codigo.count('<&6'), 2,
                         "RX y TX leen el mismo fifo")


if __name__ == "__main__":
    unittest.main()
