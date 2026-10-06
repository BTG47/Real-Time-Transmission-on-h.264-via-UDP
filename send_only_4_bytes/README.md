# send_only_4_bytes

Sin vídeo. Solo enviar bytes de un punto A a un punto B por el enlace de radio,
para comprobar primero que la capa física funciona antes de meter complejidad
encima.

| Fase | Payload | Estado |
|---|---|---|
| **1** | **1 byte** constante a 10 Hz | implementado |
| 2 | 4 bytes | pendiente (Fase 1 terminada) |

Ambas fases pasan por el switch de transporte que ya existía en el repo
(`transport/transport_factory.py`, elegido por `config.TRANSPORT`); lo único que
cambia es que usan `Transport.send_bytes()` en vez de `send_packet()`.

## Qué se quitó respecto al pipeline de vídeo

No está, ni directa ni indirectamente, en estos scripts:

`capture.py` · `Paketizer` · `VideoHeader` (24 B) · `PacketScheduler` ·
`Reassembler` · `ffmpeg` / `FfmpegVideoSource` · `ffplay` · `parse_datagram`

Lo que **se mantiene** porque lo necesita la radio:

- `radio/framing.py` — access code de 64 bits + longitud 16 bits ×2 + payload
  (12 B de cabecera). Sin esto el correlator del RX no dispara.
- los cuatro flowgraphs GNU Radio, sin tocar.
- `ZMQPduReceiver.recv_timeout()`, que devuelve el payload crudo.

## Fase 1 — 1 byte

### Pre-requisito sin radio

Comprueba que un payload de 1 B sobrevive `gmsk_mod → gmsk_demod → correlator
→ repack`, que es la cadena real. Radio dentro de un solo flowgraph:

```bash
python send_only_4_bytes/dsp_check.py
python send_only_4_bytes/dsp_check.py --bytes 60 --interval 0.1
```

Esperado: `OK con cola truncada` — el último byte no se cierra porque no hay
trama siguiente; en el enlace real siempre la hay.

### La corrida completa

```bash
./send_only_4_bytes/run_phase1.sh            # 30 s a 10 Hz
./send_only_4_bytes/run_phase1.sh 60 5       # 60 s a 5 Hz (2.º arg = intervalo s)
RADIO_DEBUG=1 ./send_only_4_bytes/run_phase1.sh   # con contadores del enlace
```

Levanta en este orden (el orden importa):

1. `run_radio.py --rx` — abre la HackRF, bind en 5556
2. `rx_byte.py` — conecta al 5556
3. `run_radio.py --tx` — abre la bladeRF, conecta al 5555
4. espera ~8 s a que el TX flowgraph esté vivo
5. `tx_byte.py` — bind en 5555. **Después**, porque `ZMQPduTransport` espera un
   PULL 5 s y si no lo hay levanta `NoPeerError`
6. espera a `rx_byte`, teardown (el `trap` libera los SDR pase lo que pase)

Logs en `send_only_4_bytes/logs/phase1_<timestamp>/`.

### Manual, terminal a terminal

```bash
python radio/run_radio.py --rx                     # terminal 1
python send_only_4_bytes/rx_byte.py -s 32 --first 0  # terminal 2
python radio/run_radio.py --tx                     # terminal 3
python send_only_4_bytes/tx_byte.py -s 30          # terminal 4
```

### Las dos medidas

1. **`enviados` vs `recibidos`** — sale del `RESUMEN_TX` y del `RESUMEN_RX` de
   los logs. Es la buena: el orquestador hace
   `pct = 100 * (enviados - recibidos) / enviados` y no supone nada.
2. **Secuencia** — el byte es un contador de 8 bits, así que el RX calcula
   `esperado = (anterior + 1) & 0xFF`. Un salto hacia delante son tramas
   perdidas; un salto hacia atrás no se puede deshacer con un solo byte y se
   cuenta como `corruptos`. Esto valida además **orden e integridad**, que la
   medida 1 no cubre.

Interpretación del `RESUMEN_RX`:

| Campo | Significado |
|---|---|
| `recibidos` | tramas que llegaron midiendo exactamente 1 B |
| `perdidos` | tramas que faltan según la secuencia (saltos adelante) |
| `corruptos` | saltos hacia atrás: corrupción o hueco ≥128 |
| `tallas_malas` | PDU que no medían 1 B (ruido que pasó el correlator) |
| `primero` | si la 1.ª trama era la esperada (`--first 0`) |
| `orden` | `ok` si no hubo discontinuidades ni duplicados |

`tramas=0` en el RX significa que el correlator no dispara nunca → capa física.
`recibidos>0` pero `orden=ko` es corrupción, no pérdida.

### Si la pérdida sale alta

`diagnose.py` acepta `--gain`, `--rate`, `--bw`, `--freq` y `--freq-corr`, así
que se puede explorar sin tocar `config.py`:

```bash
python radio/diagnose.py power --radio hackrf --rounds 20      # ¿satura?
python radio/diagnose.py sweep --radio hackrf --start 2.44e9 --stop 2.46e9 --step 1e6
```

Veredictos de `power`: `SATURADO` (baja ganancia), `en rango`, `casi vacío`
(sube ganancia o revisa antenas).

## Fase 2 — 4 bytes (pendiente)

Misma estructura, payload de 4 bytes. El plan es contador de 32 bits en vez de
8, para poder medir pérdida durante horas sin que el contador dé vueltas de
forma ambigua. **No se empieza hasta cerrar la Fase 1.**

## Tests

```bash
python -m unittest test.test_byte_phase1 -v
```
