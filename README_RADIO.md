# Enlace H.264 por RF — Guía de instalación y arranque (BladeRF y/o HackRF)

Runbook para transmitir video H.264 en tiempo real **por RF entre dos computadoras**,
con radio SDR. Todo es **copiar y pegar**: cada bloque de código es un grupo de
comandos listos para la terminal.

---

## 1. Topología

```
COMPUTADORA A (EMISORA)                         COMPUTADORA B (RECEPTORA)
┌─────────────────────────────┐               ┌─────────────────────────────┐
│  Cámara v4l2 (/dev/video0)  │               │                             │
│  └─ ffmpeg (libx264)        │               │                             │
│     └─ capture.py           │               │                             │
│        └─ ZMQ PUSH bind     │               │  ZMQ PULL connect           │
│           tcp://127.0.0.1:5555              │  tcp://127.0.0.1:5556       │
│           tx_<modo>.grc (PULL connect)      │  rx_<modo>.grc (PUSH bind)  │
│           └─ <radio> TX @ 2.45 GHz ────────►│  └─ <radio> RX @ 2.45 GHz   │
│  + BladeRF o HackRF (TX)                    │  + BladeRF o HackRF (RX)    │
│         (antena TX)                         │         (antena RX)         │
└─────────────────────────────┘               └─────────────────────────────┘
                                        RF
                    2.45 GHz / 20 Msps / GMSK 8 sps (SYMBOL_RATE = 2.5 MBd)
```

Puntos clave:

- **ZMQ es local a cada PC** (loopback `127.0.0.1`). La única conexión entre las dos
  computadoras es **la señal de RF**. No hay que abrir puertos de red.
- **Computadora A**: cámara + `capture.py` + flowgraph TX.
- **Computadora B**: flowgraph RX + `radio/reciever_radio.py` (reproduce con ffplay).
  **No necesita cámara** y **no ejecuta** `capture.py`.
- Cada paquete viaja como una **ráfaga con access code + header de longitud**
  (`digital.packet_utils.default_access_code`, 64 bits). El TX antepone el access code
  y la longitud de 16 bits (formatter); el RX correlaciona el access code y
  repaquetiza bits → bytes (correlator + repack).

---

## 2. Elegir el radio de cada extremo

El modo de cada extremo se elige en `config.py`:

```python
TX_MODE = "blade"     # radio de transmisión: "blade" | "hackrf"
RX_MODE = "blade"     # radio de recepción:    "blade" | "hackrf"
```

O **sin tocar el código**, con variables de entorno (tienen prioridad):

```bash
export RADIO_TX_MODE=hackrf
export RADIO_RX_MODE=blade
```

| TX ↓ / RX → | `blade`        | `hackrf`       |
|-------------|----------------|----------------|
| **`blade`** | soportado      | soportado      |
| **`hackrf`**| soportado      | **no soportado** |

`hackrf→hackrf` se rechaza a propósito: los dos HackRF se sincronizan con
referencias de cristal independientes y no hay control de PPM ni FLL implementados en
los flowgraphs, así que el enlace no es reproducible. `blade→hackrf` y `hackrf→blade` sí
funcionan.

Los parámetros de RF viven en `config.py` (`RADIO_PARAMS`) y `radio/run_radio.py` los
escribe en los `.grc` automáticamente, junto con el `samples_per_symbol` derivado de
`SYMBOL_RATE`:

```python
SYMBOL_RATE = 2.5e6                      # 2.5 MBd
RADIO_PARAMS = {
    "blade":  dict(freq=2.45e9, sample_rate=20e6, bw=20e6, gain=40,
                   if_gain=20, dc_offset_mode=2, iq_balance_mode=2),
    "hackrf": dict(freq=2.45e9, sample_rate=20e6, bw=20e6, gain=40),
}
```

`samples_per_symbol = sample_rate / SYMBOL_RATE` → **8** a 20 Msps, **4** a 10 Msps.
Si cambias la tasa de muestreo de un HackRF a `10e6`, el sps pasa a 4 y los dos
extremos siguen usando la misma tasa de símbolo.

---

## 3. Parte común — instalación idéntica en A y B

Ejecuta **todos** los comandos siguientes en **las dos** computadoras.

### 3.1 Crear el entorno conda

```bash
conda create -y -n radio -c conda-forge \
  gnuradio gnuradio-grc gnuradio-zeromq \
  pyzmq libbladeRF libbladeRF-python
```

### 3.2 Activar el entorno

```bash
conda activate radio
```

> Cuando abras una terminal nueva, recuerda ejecutar `conda activate radio`
> antes de cualquier comando de este runbook.

### 3.3 Instalar el soporte de radio que use tu máquina

Instala **solo** lo que corresponda a los modos que elegiste en la sección 2.

**Si usas BladeRF** (TX y/o RX): no hay paquete conda de `gr-bladeRF`, se compila
contra el entorno.

```bash
conda install -y -n radio -c conda-forge cmake ninja pkg-config gxx_linux-64
conda activate radio
```

```bash
cd "$HOME"
git clone https://github.com/Nuand/gr-bladeRF.git
cd gr-bladeRF
mkdir -p build && cd build
cmake .. -DCMAKE_INSTALL_PREFIX="${CONDA_PREFIX}"
make -j"$(nproc)"
make install
```

**Si usas HackRF** (TX y/o RX): hace falta `gr-osmosdr`, que enlaza `libhackrf`.

```bash
conda install -y -c conda-forge gr-osmosdr
```

### 3.4 Verificar la instalación

```bash
grcc --version
```

```bash
python -c "import gnuradio; from gnuradio import digital, blocks, zeromq; print('gnuradio OK')"
```

Si usas BladeRF:

```bash
python -c "import bladeRF; print('bladeRF OK')"
ls "${CONDA_PREFIX}/share/gnuradio/grc/blocks" | grep -i bladerf
```

Debe listar (como mínimo): `bladeRF_source` y `bladeRF_sink`.

Si usas HackRF:

```bash
python -c "from gnuradio import osmosdr; print('gr-osmosdr OK')"
ls "${CONDA_PREFIX}/share/gnuradio/grc/blocks" | grep -i osmosdr
```

> **Usa el bloque `osmosdr_sink` / `osmosdr_source` con `args=hackrf=0`**, no
> `device=bladerf`: `gr-osmosdr` no tiene módulo SoapySDR para BladeRF en este
> entorno, así que el `device=` vacío es lo correcto. Es lo que ya traen los `.grc`.

### 3.5 Dependencias de sistema (FFmpeg, V4L2)

```bash
sudo dnf install -y ffmpeg v4l-utils
```

```bash
ffmpeg -version | head -1
ffplay -version | head -1
```

### 3.6 Clonar el proyecto e instalar dependencias Python

```bash
cd "$HOME"
git clone https://github.com/<tu-org>/Real-Time-Transmission-on-h.264-via-UDP.git video-radio
cd video-radio
conda activate radio
pip install -r requirements-radio.txt
```

### 3.7 Fijar el transporte en radio

En `config.py` verifica que esté:

```python
TRANSPORT = "radio"   # "udp" para el baseline UDP; "radio" para GNU Radio vía ZMQ
```

---

## 4. Verificar el enlace antes de tocar una radio

Este paso no abre ni cierra hardware: solo valida modos, sincronía entre `config.py`
y los `.grc`, y si los `.py` generados están al día.

**En A:**

```bash
cd "$HOME/video-radio"
conda activate radio
RADIO_TX_MODE=blade python radio/run_radio.py --check
```

**En B:**

```bash
cd "$HOME/video-radio"
conda activate radio
RADIO_RX_MODE=blade python radio/run_radio.py --check
```

Cada uno imprime el modo, el bloque de radio, el `sps` y el estado de los flowgraphs:

```
TX: blade  bloque=bladeRF_sink  sps=8
RX: blade  bloque=bladeRF_source  sps=8
enlace: blade→blade
  tx: tx_bladerf.grc + tx_bladerf.py (al día)
  rx: rx_bladerf.grc + rx_bladerf.py (al día)

enlace listo para operar
```

Códigos de salida: `0` todo en orden, `1` hay problemas, `2` llamada incorrecta.

---

## 5. Computadora A — EMISORA (cámara + radio TX)

### 5.1 Verificar la cámara y el radio

```bash
ls /dev/video*
```

Si usas BladeRF:

```bash
bladeRF-cli -p
```

Si usas HackRF, en Linux nativo lo ves como un dispositivo USB (`lsusb | grep -i
openmoko`); no hay CLI equivalente a `bladeRF-cli`.

### 5.2 Encender la transmisión

**Terminal 1** — flowgraph TX (conecta a `127.0.0.1:5555`; sincroniza, compila y
ejecuta):

```bash
cd "$HOME/video-radio"
conda activate radio
RADIO_TX_MODE=blade python radio/run_radio.py --tx
```

**Terminal 2** — captura (bind en `127.0.0.1:5555`):

```bash
cd "$HOME/video-radio"
conda activate radio
python capture.py
```

Si la cámara no es `/dev/video0`, cámbiala en `ffmpeg_video_source.py` antes de
arrancar.

> No hace falta compilar a mano: `run_radio.py` llama a `grcc` cuando el `.grc` cambió
> o falta el `.py`. Para hacerlo explícito:
> `grcc -o radio/flowgraphs/ radio/flowgraphs/tx_bladerf.grc`

---

## 6. Computadora B — RECEPTORA (radio RX, sin cámara)

### 6.1 Verificar el radio

```bash
bladeRF-cli -p          # si es BladeRF
```

### 6.2 Encender la recepción

> Orden importante: primero el bind (flowgraph RX), después el receptor Python.

**Terminal 1** — flowgraph RX (bind en `127.0.0.1:5556`):

```bash
cd "$HOME/video-radio"
conda activate radio
RADIO_RX_MODE=blade python radio/run_radio.py --rx
```

**Terminal 2** — receptor de video (conecta a `127.0.0.1:5556`):

```bash
cd "$HOME/video-radio"
conda activate radio
python radio/reciever_radio.py
```

Debería abrir una ventana de **ffplay** reproduciendo el video recibido por RF.

> `radio/reciever_radio.py` es la entrada del receptor en Python. Si lo invocas
> **desde la raíz del repo** (`python radio/reciever_radio.py`) funciona; si entras
> dentro de `radio/` y lo corres como `./reciever_radio.py`, el `import config` falla
> porque `radio/` no está en el `sys.path`. Usa siempre la forma desde la raíz.

---

## 7. HackRF en WSL

Pasa el control de la tarjeta USB desde Windows hacia Linux. En Windows PowerShell:

```text
usbipd list
usbipd attach --wsl --busid <BUS-ID>
```

Luego sigue el mismo procedimiento que en las secciones 5 y 6, con
`RADIO_TX_MODE=hackrf` / `RADIO_RX_MODE=hackrf` (solo válido si el otro extremo es
BladeRF).

---

## 8. Checklist de verificación

- [ ] `conda activate radio` en todas las terminales.
- [ ] `radio/run_radio.py --check` devuelve `enlace listo para operar` en A y en B.
- [ ] La radio aparece en el sistema (`bladeRF-cli -p`, o `lsusb` para HackRF).
- [ ] Antenas conectadas en ambas estaciones.
- [ ] `grcc` compiló los `.grc` de los modos en uso sin errores.
- [ ] A: TX en 2.45 GHz / 20 Msps / 8 sps → `python radio/run_radio.py --tx`.
- [ ] B: RX en 2.45 GHz / 20 Msps / 8 sps → `python radio/run_radio.py --rx` (bind).
- [ ] A: `python capture.py` publica PDUs en 5555 (bind).
- [ ] B: `python radio/reciever_radio.py` decodifica PDUs de 5556 (connect).
- [ ] TX (`hdr_format`) y RX (correlator) usan el mismo access code (por defecto
      `default_access_code`).
- [ ] (Si hay HackRF) El bloque `osmosdr` inicializa sin error pese a los setters
      default de `if_gain`/`bb_gain`/DC-IQ, y la ganancia es la de `config.py`.
- [ ] Venta de ffplay mostrando video.

---

## 9. Si no sale video

### 9.1 Orden de diagnóstico

1. **Que el demod LOSS-lock.** Con osciladores libres, un offset de portadora de
   unos pocos kHz ya destruye la sincronía de GMSK. Esto **no se arregla con los
   parámetros de `digital.gmsk_demod`**: ver 9.2.
2. **Que el correlator no detecte.** El RX correlaciona con `threshold=0`
   (coincidencia exacta del access code), que es intolerant a ruido. Súbelo a `3` en
   `radio/flowgraphs/rx_<modo>.grc` (bloque `digital_correlate_access_code_bb_ts`) y
   vuelve a compilar. El `threshold` del `hdr_format` del **TX no es** el umbral de
   detección del RX: no hace falta tocarlo.
3. **Ganancia / alcance.** Verifica `gain` (40 por omisión) y que la distancia entre
   antenas deje señal suficiente. Baja la ganancia si el receptor satura.

### 9.2 Sobre `freq_error` y `omega_relative_limit`

- `digital.gmsk_demod.freq_error` es un **error de frecuencia normalizado**, una
  fracción de la **tasa de símbolos** — no Hz de portadora, y está acotado a ±1.
  Ponerle `-50` o `50` no "compensa 50 Hz": se recorta a ±1, es decir, un symbolize
  error completo.
- `omega_relative_limit` (0.005 por omisión) es la **tolerancia de deriva de
  temporización** del lazo de temporización del demod, no de portadora.
- Para corregir un offset de portadora de verdad hace falta un lazo de frecuencia
  (**FLL** o un `freq_xlating_filt`) **antes** del demodulador. **Los flowgraphs de
  este repo no lo tienen**: es el siguiente trabajo pendiente, y explica por qué un
  enlace BladeRF↔BladeRF puede no entregar video aunque todo lo demás esté bien.

### 9.3 Recalcular tras tocar un `.grc`

Cualquier cambio a un `.grc` se compila con:

```bash
conda activate radio
grcc -o radio/flowgraphs/ radio/flowgraphs/rx_bladerf.grc
```

O deja que `radio/run_radio.py --rx` lo detecte y regenere solo.

---

## 10. Detener

En todas las terminales: `Ctrl + C`.

- `capture.py` imprime el resumen de métricas del emisor al terminar.
- `reciever_radio.py` escribe el video reconstruido en `reconstructed_rf`
  después de su timeout de recepción.

---

## 11. Limitaciones conocidas

- **No hay FLL/PLL** en ningún flowgraph: el offset de portadora entre osciladores
  libres no se corrige (ver 9.2).
- **`hackrf→hackrf` no está soportado**, por la misma razón y por falta de control de
  PPM.
- **20 Msps es el techo del HackRF One.** Funciona, pero 10 Msps es más estable; para
  bajar a 10 Msps pon `sample_rate=10e6` en `RADIO_PARAMS["hackrf"]` y el `sps` pasa
  a 4 automáticamente.
- **Los flowgraphs HackRF inicializan setters que el HackRF no tiene**
  (`set_if_gain`, `set_bb_gain`, DC/IQ): los emite `grcc` con los defaults del bloque
  porque no están en el `.grc`, y gr-osmosdr los colapsa en su único control de
  ganancia. Que inicialicen sin error **no está verificado** — es el primer punto del
  checklist si arranca un enlace HackRF. Detalle en
  [`radio/flowgraphs/README_FLOWGRAPHS.md`](radio/flowgraphs/README_FLOWGRAPHS.md).
- Los `.py` generados están commiteados para que se pueda operar sin `grcc` en la
  máquina; aun así `run_radio.py` recompila cuando el `.grc` es más nuevo.
- El enlace RF en sí **no está verificado automáticamente**: la suite de tests cubre
  estructura de los `.grc`, coherencia con `config.py` y la lógica de arranque, pero
  el comportamiento sobre el aire es el checklist de la sección 8.
