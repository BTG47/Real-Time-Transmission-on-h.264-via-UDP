# 13 · Diagnóstico RF bottom-up: el enlace sí funciona, el RX y el framing no (2026-10-09)

Corrige las conclusiones de `10_BLADERF_TX_FIX_PLAN.md`, `11_BENCHMARK_GANANCIAS.md` y
`12_ESTADO_ACTUAL.md`. Todo es **VERIFIED** con captura I/Q propia (2441/2440 MHz, HackRF
amp OFF, antenas verticales a 2 m y luego 1 m) salvo lo marcado INFERRED.
Herramientas nuevas: `radio/iq_probe.py` (medida) y `radio/l1_offline.py` (forma de onda
+ decodificación offline con la cadena RX parametrizable).

## 1. Resultado

El camino físico (puerto TX1, antenas, HackRF) **no es la causa del 0/150**: el bladeRF
radía, el HackRF lo recibe y las tramas se decodifican por aire. Hay **tres defectos de
código/método que sí explican el 0/150**, más un hueco de nivel de señal:

1. **El RX no tiene filtro de canal ni margen en el correlador.** `gmsk_demod` mete los
   8 Msps directos al discriminador FM (ruido de 8 MHz entero) y el correlador exige 64 bits
   exactos (umbral 0). Con el LO del HackRF sobre la señal, además, el DC interno cae encima.
2. **Los bits finales de cada trama salen mal en TX por ráfagas.** La cola del pulso
   gaussiano no sale hasta que llega la trama siguiente. Sin relleno, el último byte (en
   Fase 1, el número de secuencia) llega con los 1–2 bits bajos corruptos aunque no haya ruido.
   El loopback no lo ve porque sus muestras son continuas.
3. **El benchmark nunca pasó de TX gain 40** (doc 11). A 1 m con RX (amp off, LNA 16, VGA 20)
   la portadora a TX 40 queda ≈ −14 dB bajo el ruido en 1,5 MHz. *INFERRED:* que el "40" del
   gr-bladeRF equivalga al "40" de `bladeRF-cli`; no se puede comprobar aquí (ver §5).

### Cadena de producción vs. arreglada, sobre ráfagas como las de producción
(1 trama/ms, 104 µs, sin preámbulo, silencio entre ráfagas; 1 m; ~1500 tramas; cifra = bytes
con secuencia correcta consecutiva)

| TX gain | Trama actual (pad 0): producción | pad 0: LPF + umbral 4 | pad 1: producción | pad 1: LPF + umbral 4 |
|---|---|---|---|---|
| 60 dB | 13 | 249–286 | 40 | 1354–1371 |
| 66 dB | 98 | 277–301 | 433 | 1395–1396 |

El filtro + umbral 4 detecta ≈ 97 % de las tramas incluso sin relleno, pero sin relleno el
payload sale mal; con **1 byte de relleno** (0xAA) tras cada trama se recupera ≈ 91–93 %.
Ambos arreglos hacen falta.

Con forma de onda *continua* (relleno 0xAA entre tramas, más fácil que producción, 1 m): producción 0 / 122 / 2849 de
6465 a TX 50 / 60 / 66; LPF + umbral 4: 4799 / 6089 / 6308. En la captura centrada en el LO a
TX 50, `lpf` solo da 1274 y `lpf`+quitar DC 4799: **el DC importa cuando la señal cae sobre
el LO** (con la señal desplazada 1,5 MHz ambas variantes son iguales: 3477 / 3445).
La simulación (DC de nivel arbitrario) no lo mostraba; manda la medida real.

## 2. Evidencia

| Prueba | Resultado |
|--------|-----------|
| HackRF sano | amp ON sube el AC 12 dB (esperado ≈ 11); 0 % de muestras en topes; DC interno −32,8 dBFS, **independiente de la señal** |
| CW bladeRF +1 MHz | vista en +996,9 kHz → desvío entre radios ≈ 3 kHz (1,3 ppm); sigue la ganancia de `bladeRF-cli` ≈ 1:1 (−78,8 / −67,5 / −56,2 dB por bin a 30/40/50) |
| 1 m vs 2 m | +8,3 dB (TX 40), +9,5 dB (TX 50); libre espacio predice +6 dB |
| Ruido | plano en 8 MHz y proporcional a la ganancia RX → piso referido a la entrada, no del ADC |
| DC del HackRF | ≈ 18 dB sobre el ruido por 500 kHz, en el centro de una señal sintonizada al LO |
| Loopback software 1 byte × 12 | 11 recibidos, exactos; la última queda retenida hasta que llega otra |
| Simulación SNR 20 dB/1,5 MHz, CFO 3 kHz | sin filtro 0/1539; LPF solo 835 (umbral 0) / 1417 (umbral 4) |

Descartados: cabecera filtrándose al PDU, HackRF dañado, puerto TX equivocado, CFO de
±49 kHz (era INFERRED), ganancia de `bladeRF-cli` sin efecto.

## 3. Errores en los documentos 10–12 y AGENTS.md

| Afirmación | Realidad |
|------------|----------|
| "+37,7 / +43,8 dBFS" y "SATURADO" | Imposible como dBFS (≤ +3). No hay evidencia de saturación del ADC |
| "TX invisible a 2325 MHz" (`probe_level.py`) | El script no existe; el RMS sobre ráfagas de 104 µs (0,1 % de ciclo) diluye ~30 dB |
| IF/BB del HackRF 0–62 | **IF 0–40 en pasos de 8** (BB 0–62, paso 2). El barrido a 62 estaba recortado |
| Amp del HackRF = 14 dB | ≈ 11 dB |
| bladeRF con "un solo SMA" / "TX-A/TX-B" | TX1, TX2, RX1, RX2. El flowgraph usa el canal 0 = TX1 |
| Cambios "sin commitear" | Ya están en `d2aa8eb` y `1b68d61` |
| Entorno `miniconda3/envs/radio` | No existe aquí: hay gnuradio/osmosdr del sistema **sin** `bladeRF` (gr-bladeRF), y gr-osmosdr **sin backend bladeRF** (`bladerf=0` abre el HackRF en silencio) |
| 2325 MHz "banda limpia" | Fuera de ISM; la banda 2,4 GHz estaba tranquila (≈ −60 dB) el 2026-10-09 |
| `dsp_check.py` | Aprueba una captura vacía (`dsp_check.py:40-43`) |
| `loopback_dsp.py` | Sin canal (ruido, CFO, DC) y con prueba por subcadena; no vio ninguno de los defectos de §1 |

## 4. Verificación de `InvestigacionGemini.md`

Es un resumen genérico de literatura; **no explica el síntoma** y no recomendamos pasar a OFDM/DVB-T.

| Afirmación | Veredicto |
|---|---|
| SQNR = 6,02·N + 1,76 dB (8 bits ≈ 50 dB, 12 bits ≈ 74 dB) | Correcto |
| HackRF LNA 0–40 dB/8 dB, VGA 0–62 dB/2 dB, TX VGA 0–47 dB | Correcto (y confirmado por osmosdr en esta máquina) |
| Amp RF 0/14 dB | Impreciso: ≈ 11 dB |
| HackRF One 100 kHz–6 GHz | Falso: eso es el **HackRF Pro**; el One es 1 MHz–6 GHz. El One tampoco tiene TCXO |
| HackRF "superheterodino de FI baja" | Engañoso: a 2,17–2,74 GHz es conversión directa (mixer en bypass), de ahí el pico de DC |
| bladeRF 2.0 micro RX 70 MHz–6 GHz, TX 47 MHz–6 GHz | Correcto (confirmado con `bladeRF-cli`) |
| Ventana común 300 MHz–3,8 GHz | Irrelevante: es del bladeRF **v1**; aquí hay una 2.0 micro (`2cf0:5250`) |
| Entrada máxima de RX | No lo dice; el FAQ oficial da **−5 dBm** (daño permanente) |
| `txvga` ≤ 30 dB | Sin fuente |
| OFDM necesario por multitrayecto en interiores; 474 MHz; MPEG-TS | No aplica: la dispersión de retardo es de ns frente a símbolos de 1 µs (canal plano) y GMSK monoportadora basta; 474 MHz es TV UHF, no ISM |
| Fuentes | Blogs, Reddit y una comparación de 2013 |

Lo útil: los rangos de etapas de ganancia y los hechos ADC de 8 bits / semidúplex.

## 4b. Cambios aplicados al código (sin commitear) y prueba extremo a extremo

- `radio/framing.py`: 1 byte de relleno de cola por trama (`TAIL_PAD_BYTES`); `frame_overhead()` pasa a 13.
- `rx_hackrf.grc/.py` y `rx_bladerf.grc/.py`: `dc_blocker_cc(1024)` + `low_pass_filter` (corte 0,75·Rs,
  transición 0,5·Rs) antes de `gmsk_demod`, y umbral del correlator 4. `radio/radio_modes.py`
  (`channel_filter_params`) y `radio/grc_sync.py` mantienen el filtro alineado con `config.py`.
  **`rx_bladerf.py` está editado a mano** imitando lo que `grcc` generó para HackRF (no hay gr-bladeRF
  para compilarlo): hay que regenerarlo con `grcc` cuando se instale.
- `dsp_check.py` ya no aprueba una captura vacía; `radio/l1_offline.py` (`sim`) simula el canal tipo
  HackRF y `test/test_canal_simulado.py` lo usa. Suite: 279 tests en verde.

**Prueba real con el flowgraph `rx_hackrf` + ZMQ + `rx_byte`** (ráfagas 1 kHz, 1 m, amp OFF, ~11 s ≈ 11 000
tramas, TX por `bladeRF-cli` con la forma de onda de `l1_offline gen --mode bursty --pad 1`):

| TX gain | RX anterior: recibidos / en secuencia / pérdida | RX nuevo: recibidos / en secuencia / pérdida |
|---|---|---|
| 60 dB | 336 / 13 / 95,7 % | 7665 / 6863 / 28,1 % |
| 66 dB | 3312 / 1401 / 69,4 % | 8367 / 7885 / 23,8 % |

Mejora grande, pero la pérdida en vivo (24–28 %) es peor que la decodificación offline de capturas (91–93 %).
Sin mensajes de desbordamiento; causa **sin determinar** (candidatas: ganancia RX, margen de SNR a 1 m,
bordes de arranque/parada). Un primer intento quedó invalidado porque el puerto 5556 seguía ocupado por el
flowgraph anterior: comprobar siempre que el puerto esté libre entre corridas.

## 4c. Fase 1 con la cadena de producción completa (gr-bladeRF ya instalado)

`gr-bladeRF` se compiló con prefijo `/usr` (hace falta `gnuradio-devel`, `volk-devel` y
`gr-osmosdr-devel` fijados a las versiones instaladas: el COPR trae 3.11/0.2.6 y no coinciden).
`grcc` regenera `rx_bladerf.py` **idéntico** a la edición a mano.

Ganancia de gr-bladeRF (VERIFIED por lectura, no por RF): `set_gain(g)` fija la ganancia global en
la misma escala que `bladeRF-cli` (`get_gain` devuelve `g`, el valor por defecto es 56 en ambos);
`set_if_gain` **no tiene efecto** en la 2.0 micro. El "40" del benchmark equivalía, pues, al "40" del CLI.

`run_phase1.sh 20 0.05` (TX `tx_bladerf` + ZMQ + `tx_byte` → `rx_hackrf` nuevo + `rx_byte`; 2,44 GHz,
amp OFF, RX IF 32/BB 20, 1 m, overrides por entorno y `bench_gains.py restore` después):

| TX gain | enviados | recibidos | PERDIDA |
|---|---|---|---|
| 60 dB | 400 | 318 | 20,50 % |
| 66 dB | 400 | 315 | 21,25 % |

Primera vez que la cadena real entrega tramas por aire. La pérdida **no baja al subir 6 dB**, así que
no es de SNR sino sistemática (INFERRED: el sumidero del blade acumula las ráfagas en buffers de 4096
muestras, y/o la cola retenida de la trama). `coinciden=240` en ambas corridas, un patrón que
conviene investigar con `RADIO_DEBUG=1`.

Bug del orquestador corregido: `run_phase1.sh` daba a `rx_byte` solo `segundos + 3`, pero `tx_byte`
arranca ~10 s después que él, así que la ventana se cerraba antes del fin de la transmisión y la
pérdida salía inflada (50,00 % en la primera corrida; 20,5 % con ventana `segundos + 15`).
`perdidos_pct` de `rx_byte` (por saltos de secuencia) sobrecuenta con el contador de 8 bits: usar `PERDIDA`.

## 5. Abierto (no resuelto)

1. **Margen de enlace absoluto.** La portadora recibida queda ≈ 45–50 dB por debajo de lo que
   predice espacio libre + especificación del blade (*INFERRED*: la estimación supone ruido
   térmico y una salida del blade de ≈ +8 dBm). Decide si 2 m y las tasas de vídeo tienen
   margen. La prueba discriminante, aún sin hacer, es la dirección inversa (HackRF TX → blade RX).
2. **Ganancia del flowgraph del blade:** resuelta por lectura (ver §4c); falta medirla por RF con el flowgraph.
3. **Suelo de pérdida del ~20 %** con la cadena completa (ver §4c).

## 6. Cambios propuestos (requieren aprobación; `.grc` es la fuente)

- LPF de canal ≈ 1,5 MHz antes de `gmsk_demod` y quitar DC (o sintonizar con desplazamiento).
- Umbral del correlador ≈ 4 (falsos positivos a SNR ≤ 10 dB: medir en L2).
- 1 byte de relleno tras cada trama (o TX continuo con relleno).
- Preámbulo de entrenamiento; tests con canal en `loopback_dsp`; `dsp_check.py` con captura vacía → fallo.
- Corregir `AGENTS.md` (estado actual, rango IF, commits, entorno).

## 7. Reproducir

```bash
python3 radio/iq_probe.py cap.bin --rate 8e6 --tone 1e6 --off baseline.bin
python3 radio/l1_offline.py gen --out wave.bin --frames 64 --mode bursty --pad 1
bladeRF-cli -e "set frequency tx1 2440000000; set samplerate tx1 8000000; set bandwidth tx1 8000000; \
  set gain tx1 60; tx config file=wave.bin format=bin repeat=0; tx start; tx wait"   # con timeout -s INT: tx wait no termina solo
hackrf_transfer -r cap.bin -f 2440000000 -s 8000000 -b 8000000 -a 0 -l 32 -g 20 -n 16000000
python3 radio/l1_offline.py decode cap.bin --variant robust --threshold 4 --mode bursty --frames 64 --seconds 1.5
```
