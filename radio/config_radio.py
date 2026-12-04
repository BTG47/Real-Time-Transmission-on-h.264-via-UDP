import os

ZMQ_TX_ENDPOINT = "tcp://127.0.0.1:5555"
ZMQ_RX_ENDPOINT = "tcp://127.0.0.1:5556"
ZMQ_TX_BIND = True
ZMQ_RX_CONNECT = True
ZMQ_RCVTIMEO_MS = 5000

# Un socket PUSH con bind se queda bloqueado en send() para siempre si no hay
# ningún PULL conectado (aquí, el flowgraph de TX). En vez de colgarse, el
# transporte espera este tiempo a que aparezca un PULL y luego falla con un
# mensaje que dice qué endpoint es y qué comando falta.
ZMQ_PEER_WAIT_MS = 5000

# Diagnóstico por pantalla: RADIO_DEBUG=1 ./radio/run_radio.py --tx
RADIO_DEBUG_ENV = "RADIO_DEBUG"
_TRUTHY = frozenset({"1", "true", "yes", "y", "on", "si", "sí", "activo", "activado"})


def debug_enabled(environ=None) -> bool:
    """True si RADIO_DEBUG está activo. Se lee en cada llamada, no al importar,
    para que run_radio --debug pueda activarlo después de importar el módulo."""
    env = os.environ if environ is None else environ
    return env.get(RADIO_DEBUG_ENV, "").strip().lower() in _TRUTHY
