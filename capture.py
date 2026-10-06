import subprocess
import os
import sys
from packets.nalu_parser import extract_nalus_chunk, nalu_type, nalu_type_name
from packets.packetizer import Paketizer
from ffmpeg_video_source import FfmpegVideoSource
from synthetic_video_source import SyntheticVideoSource
from radio.zmq_pdu_transport import NoPeerError
from transport.transport_factory import get_transport
from packets.priority_classifier import obtain_classification_nalu
from packets.packetScheduler import PacketScheduler
from metrics.sender_metrics import SenderMetrics
import config
from config import DEBUG
# =======================
# Información del paquete
# =======================

def print_nalu(idx, type_nalu, nalu_name, nalu_size):
    print(idx)
    print(f"Tipo de nalu: {type_nalu}")
    print(f"Nombre de nalu: {nalu_name}")
    print(f"Tam {nalu_size}")

def make_video_source():
    """Elige la fuente de video según VIDEO_SOURCE (o la variable de entorno).

    "test" permite ejercitar todo el enlace sin webcam y con bytes
    deterministas, que es lo que hace comparables dos corridas.
    """
    which = os.environ.get("VIDEO_SOURCE", config.VIDEO_SOURCE).strip().lower()
    if which == "camera":
        return FfmpegVideoSource()
    if which == "test":
        print(f"Fuente de video sintética: {config.SYNTHETIC_FRAME_PAYLOAD}B por NALU, "
              f"{config.SYNTHETIC_FPS:g} fps\n")
        return SyntheticVideoSource(frame_payload=config.SYNTHETIC_FRAME_PAYLOAD,
                                    fps=config.SYNTHETIC_FPS)
    raise ValueError(
        f"VIDEO_SOURCE={which!r} no válido; usa 'camera' o 'test'")

transport = get_transport()
logicPacket = Paketizer()
schedule = PacketScheduler()
source = None
sender = None
print("Escuchando la fuente de video... Parseando NAL Units entrantes:\n")
try:
    source = make_video_source()
    sender = SenderMetrics()
    
    while True:
        chunk = source.read_chunk()
        nalus = source.obtain_nalus_from_chunk(chunk)
    
        if nalus is not None:
            for idx, nalu in enumerate (nalus):
                numeric_type_nalu = nalu_type(nalu)
                nalu_name = nalu_type_name(numeric_type_nalu)
                priority = obtain_classification_nalu(numeric_type_nalu)
                nalu_size = len(nalu)

                if DEBUG:
                    print_nalu(idx, numeric_type_nalu, nalu_name, nalu_size)
    
                # Packetizar los nalu en nalus del mismo tamaño
                nalus_segmented = logicPacket.packetize(nalu, numeric_type_nalu, priority)

                schedule.enqueue(nalus_segmented)
                if schedule.has_packets():
                    packets = schedule.dequeue()
                    if packets is None:
                        break

                    for packet in packets:
                        bytes_send_size = transport.send_packet(packet)
                        if bytes_send_size:
                            sender.record(packet,sent_data_size=bytes_send_size)

    
except NoPeerError as error:
    # El PUSH de ZMQ se queda esperando si nadie conectó al PULL (el flowgraph de TX).
    print(f"\n{error}", file=sys.stderr)
    if sender is not None:
        sender.summary()
except KeyboardInterrupt:
    print("Acabando el proceso...")
    if sender is not None:
        sender.summary()
    # Debido a que ya no hay flags, de momento no se puede reconstrir el video
    #if source:
    #    transport.send_single_header(nalu_packet_sequence= 0,
    #                                 nalu_id=,
    #                                 nalu_fragment_index=,
    #                                 nalu_fragment_count=,
    #                                 nalu_type=,
    #                                 nalu_priority=,
    #                                 nalu_timestamp_ns=,
    #                                 nalu_payload_size=)
finally:
    if source:
        source.close()

    transport.close()