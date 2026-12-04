from transport.video_header import VideoHeader
from packets.priority_classifier import Priority
import struct
# Configuración de ejecuión
DEBUG = False

# Configuración de ffmpeg_video_source.py
LECTURE_SIZE = 4096

# Fuente de video del emisor: "camera" (webcam vía ffmpeg), "lavfi" (patrón de prueba
# de ffmpeg, vídeo H.264 real sin webcam) o "test" (sintética, synthetic_video_source.py,
# NALUs falsos y deterministas). Se puede sobrescribir con la variable de entorno VIDEO_SOURCE.
VIDEO_SOURCE = "camera"

# Codificación H.264 para el enlace de radio (docs/understanding/14_VIDEO_RF.md). Sin canal
# de retorno el flujo se recupera solo: SPS/PPS en cada keyframe, intra-refresh y un slice
# por datagrama (slice-max-size), así una trama perdida solo cuesta un trozo de imagen.
VIDEO_WIDTH = 320
VIDEO_HEIGHT = 240
VIDEO_FPS = 15
VIDEO_BITRATE_KBPS = 250            # CBR; el aire da ~600 kbps útiles (ver RADIO_AIR_BUDGET_BPS)
VIDEO_KEYINT = 30                   # periodo de intra-refresh en frames (2 s a 15 fps)
VIDEO_CAMERA_DEVICE = "/dev/video0"
VIDEO_CAMERA_INPUT = "-f v4l2 -input_format mjpeg -video_size 640x360 -framerate 30"
VIDEO_LAVFI_PATTERN = "testsrc2"
SYNTHETIC_FRAME_PAYLOAD = 1024      # bytes de cada NALU de slice
SYNTHETIC_FPS = 30.0                # frames por segundo simulados

# Configuración para UDP transport
SERVER_IP = '127.0.0.1'
SERVER_PORT = 65432
TRANSPORT = "radio"   # "udp" para el baseline UDP; "radio" para GNU Radio vía ZMQ (requiere requirements-radio.txt)

# Radio del emisor (estación A) y del receptor (estación B): "blade" o "hackrf".
# Se pueden sobrescribir con las variables de entorno RADIO_TX_MODE / RADIO_RX_MODE.
TX_MODE = "blade"
RX_MODE = "hackrf"

# Tasa de símbolo GMSK compartida por los dos extremos del enlace. El número de
# muestras por símbolo de cada flowgraph se deriva de aquí: sps = sample_rate / SYMBOL_RATE.
# La tasa de muestreo tope la pone el receptor: la HackRF One es siempre USB 2.0
# (~40 MB/s reales), así que 8e6 Msps (32 MB/s en complex16) es lo cómodo para
# cerrar la Fase 1 sin overflows (a 20e6 el driver descarta muestras: 'O' en
# gr-osmosdr/lib/hackrf/hackrf_source_c.cc).
SYMBOL_RATE = 1e6

# Presupuesto de bits en el aire para el emisor de vídeo (token bucket en transport/pacer.py).
# El TX continuo emite SYMBOL_RATE bits/s; se deja margen para que la cola del idle fill no
# crezca (latencia) y para el relleno entre tramas.
RADIO_AIR_BUDGET_BPS = 750e3

# Tamaño máximo del datagrama de vídeo por radio (cabecera de vídeo + slice H.264). Una trama
# más larga se pierde más a menudo, pero las pérdidas medidas son por trama (enganche, cabecera)
# más que por bit: en vivo el 2026-10-14 a 2,465 GHz, 500 B -> 4,3 % en el aire y 250 B -> 7,1 %.
RADIO_DATAGRAM_BYTES = 500

# FEC de paquetes (transport/packet_fec.py): por cada VIDEO_FEC_K datagramas de vídeo se mandan
# VIDEO_FEC_M de paridad y el RX reconstruye hasta M perdidos por grupo. Contra las ráfagas de
# interferencia (~400 us, Bluetooth) que se llevan una trama entera y que el RS de la trama no
# corrige. Un grupo se cierra también a los VIDEO_FEC_FLUSH_MS. M = 0 lo desactiva. Los dos
# extremos tienen que usar los mismos valores. El RX reordena por secuencia y espera un hueco
# como mucho RX_REORDER_MS (más que lo que tarda en llegar la paridad de un grupo).
VIDEO_FEC_K = 10
VIDEO_FEC_M = 2
VIDEO_FEC_FLUSH_MS = 100
RX_REORDER_MS = 150

# FEC de la trama de radio (radio/framing.py): bytes de paridad Reed-Solomon por bloque de
# 255 (corrige hasta LINK_FEC_NSYM/2 bytes erróneos por bloque). 0 = sin FEC. Los dos
# extremos del enlace tienen que usar el mismo valor. Requiere python3-reedsolo.
# Medido 2026-10-14: sin FEC, ~3-7 % de tramas de 200 B con 1-5 bits erróneos (doc 14).
LINK_FEC_NSYM = 16

# Parámetros de RF por dispositivo. Solo se sincronizan al flowgraph las claves que
# aparecen aquí (ver MODE_PARAM_NAMES en radio/radio_modes.py):
#   blade  -> gr-bladeRF  (gain0 + if_gain0, corrección de DC/IQ solo en RX)
#   hackrf -> gr-osmosdr  (tres etapas: gain0 = RF, if_gain0 = IF, bb_gain0 = BB;
#                          IF/BB solo se aplican en RX)
# Para emparejar TX y RX con distinta tasa de muestreo hay que mantener
# sample_rate / SYMBOL_RATE igual en ambos extremos; por eso el sps se recalcula solo.
# Valores para el enlace blade -> hackrf a 1,2 m, medidos el 2026-10-14
# (docs/understanding/14_VIDEO_RF.md; tramas de 200 B decodificadas de capturas):
#   - 2,465 GHz: hueco limpio de la banda ISM en el barrido del 2026-10-14 (2432-2455 MHz
#     ocupado por una WiFi; 2457-2478 MHz en el piso de ruido). A 2,44 GHz la WiFi pisaba
#     el canal. Repetir el barrido en otro sitio: hackrf_sweep -f 2400:2500.
#   - blade gain 66: ganancia global de gr-bladeRF (misma escala que bladeRF-cli), el
#     techo aprobado. A 60 el SNR baja ~6 dB.
#   - hackrf gain 14: el "RF" de osmosdr es el amplificador (solo 0|14). Encendido sube el
#     SNR ~5 dB: amp OFF/LNA 32/VGA 20 = 41 % de tramas OK; amp ON/LNA 16/VGA 30 = 96,7 %.
#     Peor caso en la entrada a 1,2 m: ~-17 dBm con amp, bajo el límite de -5 dBm.
#   - IF (LNA) 0-40 en pasos de 8: 16. Con 24 hay compresión (80 %). BB (VGA) 0-62 paso 2: 30.
#   - hackrf bandwidth 3,5 MHz: filtro analógico antialias. A 20 MHz con 8 Msps se pliega
#     la WiFi de ±4-10 MHz dentro del canal (87 % frente a 97 % de tramas OK, misma señal).
RADIO_PARAMS = {
    "blade": {
        "sample_rate": 8e6,
        "freq": 2.465e9,
        "bandwidth": 20e6,
        "gain": 66,
        "if_gain": 20,
        "dc_offset_mode": 2,
        "iq_balance_mode": 2,
    },
    "hackrf": {
        "sample_rate": 8e6,
        "freq": 2.465e9,
        "bandwidth": 3.5e6,
        "gain": 14,
        "if_gain": 16,
        "bb_gain": 30,
    },
}

# SimpleRtp
header_for_calculate_size = VideoHeader(0,0,0,0,0,Priority.CRITICAL,0,0)
REAL_HEADER_SIZE = len(header_for_calculate_size.to_bytes())
UDP_SAFE_PAYLOAD = 1200
SIZE_MAX_PACKET = UDP_SAFE_PAYLOAD - REAL_HEADER_SIZE

# Configuración de la prioridad de paquetes
CRITICAL_VALUES = [7,8]               # 'SPS', 'PPS'
HIGH_VALUES = [5]                     # IDR slice
NORMAL_VALUES = [1]                   # non-IDR slice, otro
LOW_VALUES = [6]                      # SEI

# Configuración del scheduler de paquetes (colas con límite y descarte de antiguos)
SCHEDULER_MAX_ENTRIES_PER_QUEUE = 256 # Máx. grupos por cola: con un slice por paquete, un IDR son 20-50 grupos
SCHEDULER_MAX_AGE_MS = 500            # Vejez máxima de un grupo en cola antes de descartarlo