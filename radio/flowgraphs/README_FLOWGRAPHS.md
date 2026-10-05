# Flowgraphs de GNU Radio Companion (TX/RX × BladeRF/HackRF)

Artefactos operables para el enlace de RF: uno por modo de radio y por dirección.
La suite de tests los valida (estructura del grafo, coherencia con `config.py`,
endpoints ZMQ, access code); el **comportamiento sobre el aire** se verifica a mano con
el checklist del final. Requieren GNU Radio 3.10+, `gr-zeromq`, y `gr-bladeRF` o
`gr-osmosdr` según el modo.

## Los cuatro flowgraphs

| Archivo | Radio | Bloque de radio | Estado |
|---------|-------|-----------------|--------|
| `tx_bladerf.grc` | BladeRF | `bladeRF_sink` | generado `tx_bladerf.py` |
| `rx_bladerf.grc` | BladeRF | `bladeRF_source` | generado `rx_bladerf.py` |
| `tx_hackrf.grc`  | HackRF  | `osmosdr_sink` (`args=hackrf=0`) | generado `tx_hackrf.py` |
| `rx_hackrf.grc`  | HackRF  | `osmosdr_source` (`args=hackrf=0`) | generado `rx_hackrf.py` |

El **grafo DSP es idéntico en los cuatro**: solo cambia el bloque de radio y el nombre
de las claves de sus parámetros (`freq`/`bw`/`gain0` en BladeRF vs `freq0`/`bw0`/`gain0`
en osmosdr). Eso está garantizado por tests, para que cambiar de radio no cambie el
formato del aire.

```
Emisor (estación A)                                Receptor (estación B)
───────────────────                               ─────────────────────
capture.py (H.264)                                 reciever_radio.py (ffplay)
    │ ZMQ PUSH (bind 5555)                             ▲ ZMQ PULL (connect 5556)
    ▼                                                    │
tx_<modo>.grc                                     rx_<modo>.grc
ZMQ PULL ← 5555                                  <radio> source (RX)
  → PDU to Tagged Stream (packet_len)            → GMSK Demod (8 sps)
  → formatter → header (access code + 16-bit)    → Correlate Access Code (tag stream)
  → Tagged Stream Mux (header + payload)         → Repack Bits 1→8 (packet_len)
  → GMSK Mod (8 sps)                             → Tagged Stream to PDU
  → <radio> sink (TX)                            → ZMQ PUSH → 5556
```

## Estructura del grafo

### TX — `tx_bladerf.grc` / `tx_hackrf.grc`

```
ZMQ PULL Message Source    (tcp://127.0.0.1:5555, timeout=100, mode=connect)
   │ (msg port: out → in)
   ▼
PDU to Tagged Stream       (pdu_to_tagged_stream, Type: byte, Len Tag Key: packet_len)
   │
   ├──► Protocol Formatter (digital.protocol_formatter_bb, format=hdr_format)  → header (port 0)
   │
   └──► Tagged Stream Mux  (blocks.tagged_stream_mux, Type: byte, Len Tag: packet_len, ninputs=2)
                              header → input 0 · payload → input 1 · salida = header + payload
                              ▼
                           GMSK Mod  (digital.gmsk_mod, samples/symbol=8, bt=0.3, do_unpack=True)
                              ▼
                           <radio> sink (sample_rate=20e6, center_freq=2.45e9, gain=40)
```

El bloque `variable_header_format_default` (`hdr_format`) fija el header de ráfaga:
**access code** `digital.packet_utils.default_access_code` (64 bits), **threshold** `0`
y **bps** `1`. En el `.grc` el access code aparece como `0`, que es el centinela que
`grcc` traduce a `digital.packet_utils.default_access_code`. El formatter emite
**solo el header** en bytes empaquetados (access code + longitud de 16 bits repetida),
y el mux antepone ese header al payload.

### RX — `rx_bladerf.grc` / `rx_hackrf.grc`

```
<radio> source            (sample_rate=20e6, center_freq=2.45e9, gain=40)
   ▼
GMSK Demod                (digital.gmsk_demod, samples/symbol=8, gain_mu=0.175, freq_error=0.0)
   ▼
Correlate Access Code     (digital.correlate_access_code_bb_ts, access_code=default, threshold=0, Tagname: packet_len)
   ▼  (emite contenido del paquete en bits, con tag de longitud en bits)
Repack Bits 1→8           (blocks.repack_bits_bb, k=1, l=8, Len Tag: packet_len, endianness=MSB_FIRST)
   ▼  (bits → bytes, tag vuelto a bytes)
Tagged Stream to PDU      (tagged_stream_to_pdu, Type: byte, Len Tag Key: packet_len)
   ▼ (msg port: out → in)
ZMQ PUSH Message Sink     (tcp://127.0.0.1:5556, timeout=100, mode=bind)
```

El correlator encuentra el access code en la secuencia de bits, lee el header de
32 bits (longitud de 16 bits *bytes* repetida), emite el payload en bits y etiqueta
`packet_len` (bits). `repack_bits_bb(1→8)` empaqueta de vuelta a bytes y reescribe
el tag en bytes, que es lo que espera `pdu_tagged_stream_to_pdu`.

> **Access code**: los cuatro flowgraphs usan `digital.packet_utils.default_access_code`.
> El `threshold=0` del correlator del RX es el que decide si se detecta un paquete; el
> `threshold` del `hdr_format` del TX **no** es ese umbral.

## Endpoints

- **`5555`** — TX: lo **conecta el flowgraph** (`ZMQ PULL Message Source`, mode=connect).
  El peer (`capture.py` vía `ZMQPduTransport`, `ZMQ_TX_BIND=True`) es quien hace **bind** en 5555.
- **`5556`** — RX: lo **bind** el flowgraph (`ZMQ PUSH Message Sink`, mode=bind).
  El peer (`radio/reciever_radio.py` vía `zmq_pdu_receiver`) **se conecta** a 5556.

## Parámetros de RF: `config.py` es la fuente de verdad

`config.RADIO_PARAMS` no se escribe a mano en los `.grc`: `radio/grc_sync.py` los
parchea en el bloque de radio (más `samples_per_symbol` en el bloque GMSK) y
`radio/run_radio.py` los aplica antes de compilar.

```python
SYMBOL_RATE = 2.5e6        # samples_per_symbol = sample_rate / SYMBOL_RATE
```

Las claves de `config.RADIO_PARAMS` no coinciden con las del `.grc`; el mapeo vive en
`MODE_PARAM_NAMES` (`radio/radio_modes.py`):

| clave en `config.py` | BladeRF `.grc` | HackRF `.grc` |
|----------------------|----------------|---------------|
| `sample_rate` | `sample_rate` | `sample_rate` |
| `freq` | `freq` | `freq0` |
| `bandwidth` | `bw` | `bw0` |
| `gain` | `gain0` | `gain0` |
| `if_gain` | `if_gain0` (TX y RX) | — (no existe) |
| `dc_offset_mode` | `dc_offset_mode0` (**solo RX**) | — (no existe) |
| `iq_balance_mode` | `iq_balance_mode0` (**solo RX**) | — (no existe) |

El patch es textual y de diff mínimo: un parámetro que ya vale lo mismo no se
reescribe, así que editar un `.grc` a mano y volver a correr `--check` no produce
ruido. Editar un `.grc` a mano **sí** es posible, pero `radio/run_radio.py` lo va a
realignar con `config.py`.

### Setters que grcc emite y no están en el `.grc` (solo HackRF)

`grcc` rellena con los **defaults del bloque** los parámetros que no aparecen en el
`.grc`, así que el `osmosdr_source`/`osmosdr_sink` generado contiene llamadas que no
corresponden a nada escrito a mano. En `rx_hackrf.py` / `tx_hackrf.py` son:

```python
set_freq_corr(0, 0)          set_dc_offset_mode(0, 0)
set_iq_balance_mode(0, 0)     set_gain_mode(False, 0)
set_if_gain(20, 0)            set_bb_gain(20, 0)
```

El HackRF **no tiene** ganancia IF ni BB separadas ni corrección DC/IQ programable:
todo eso colapsa en su único control de ganancia. Que estas llamadas sean inocuas o
provoquen un error al inicializar **no está verificado** (el entorno de desarrollo no
tiene hardware), y por eso está en el checklist de hardware. Sacarlas del `.grc` no
las elimina: grcc las genera a partir de los defaults del `.yml` del bloque.

## Prerrequisitos de sistema

- GNU Radio 3.10+ (`import gnuradio` desde Python) y `grcc`.
- **gr-bladeRF** para los flowgraphs BladeRF — build desde fuente (no hay paquete
  conda).
- **gr-osmosdr** para los flowgraphs HackRF — `conda install -c conda-forge gr-osmosdr`.
- **gr-zeromq** y **pyzmq** — incluidos en GNU Radio estándar; `pip install pyzmq`.
- `pip install -r requirements-radio.txt` (receptor Python, transport ZMQ PDU).

> Nota: si `gnuradio-companion`/`grcc` no está instalado, los `.grc` se pueden
> validar igualmente como XML o abrir/regenerar en una máquina con GRC.

## Orden de arranque sugerido

1. **Estación B:** `python radio/run_radio.py --rx` — sincroniza, compila y arranca el
   flowgraph RX (bind en 5556).
2. **Estación B:** `python radio/reciever_radio.py` — receptor Python (connect a 5556).
3. **Estación A:** `python radio/run_radio.py --tx` — flowgraph TX (connect a 5555).
4. **Estación A:** `python capture.py` con `TRANSPORT="radio"` (en `config.py`).

## Compatibilidad del wire

Los flowgraphs reciben/emiten PDUs en el formato serializado de GNU Radio:

```
pmt::serialize_str(cons(dict, u8vector))
```

(PDU estándar de GNU Radio: un par cuya CDR es un `u8vector`). El receptor Python
(`radio/pmt_codec.py`, `radio/zmq_pdu_receiver.py`) decodifica exactamente ese
wire espejo: `encode_u8vector_pdu()` produce `cons(dict, u8vector)` y el flujo de
TX del transport emite lo mismo sobre 5555.

## Checklist de verificación en hardware (sin automatizar)

- [ ] GNU Radio 3.10+, `gr-zeromq`, `gr-bladeRF` y/o `gr-osmosdr`, y pyzmq instalados.
- [ ] `python radio/run_radio.py --check` dice `enlace listo para operar`.
- [ ] La radio de cada estación aparece (`bladeRF-cli -p`, o `lsusb` para HackRF).
- [ ] Flowgraph RX arrancado y **bind** en `5556` (sin error).
- [ ] Flowgraph TX arrancado y **connect** a `5555` (sin error).
- [ ] `capture.py` con `TRANSPORT="radio"`; el TX PULL recibe PDUs (`cons(dict, u8vector)`).
- [ ] El RX PUSH emite PDUs que decodifica `radio/pmt_codec.py` (bytes H.264 del receptor).
- [ ] `hdr_format` (access code) y el correlator coinciden entre TX y RX.
- [ ] (Solo HackRF) El bloque `osmosdr_source`/`osmosdr_sink` **inicializa sin error**
      pese a los `set_if_gain`/`set_bb_gain`/`set_dc_offset_mode` que grcc emite por
      defecto, y la ganancia reportada corresponde a `gain` de `config.py`.
- [ ] Link de RF 2.45 GHz / 20 Msps: sin pérdida de sincronía GMSK, `packet_len`
      consistente entre TX y RX.

> **No hay FLL/PLL antes del demod** en ninguno de los cuatro flowgraphs, y los dos
> extremos usan osciladores libres: puede ser necesario subir el `threshold` del
> correlator y, para offset de portadora real, agregar un lazo de frecuencia. Ver
> `README_RADIO.md` §9.
