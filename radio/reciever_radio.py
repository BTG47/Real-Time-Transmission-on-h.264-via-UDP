"""Receptor de video por radio (GNU Radio + ZMQ): atajo a video_receiver.py.

Se puede lanzar desde la raíz del repo (`python radio/reciever_radio.py`) o desde
dentro de `radio/`: el bootstrap de abajo mete la raíz del repo en `sys.path` para
que `import radio...` resuelva en los dos casos.
"""

import sys
from pathlib import Path

if not __package__:            # ejecutado como script, no importado como módulo
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from video_receiver import main

if __name__ == "__main__":
    main()
