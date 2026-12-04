# 11 · Plan: benchmark de ganancias @ 2.45 GHz

Fecha: 2026-10-08 · Estado: **aprobado por Bruno** (ejecución en curso) · Rama: `blade_protocol_adaptation`

## Contexto

El enlace de Fase 1 (1 byte sin video) sigue sin cerrar por RF. Ya quedó demostrado
que el blade `TX` **sí radia** en la frecuencia correcta (taps de la HackRF). El
problema actual: el **RX se satura** con cable directo (nivel clavado en +37.7 dBFS
aún con TX gain 2 y RX LNA 0). Para el benchmark las antenas ya están **más
separadas** y solo queda barrer la ganancia de ambos radios a frecuencia fija.

Fuente del diagnóstico: `10_BLADERF_TX_FIX_PLAN.md` (plan retirado; sección UPDATE).

## Objetivo

Elegir la combinación de ganancias TX (blade) y RX (HackRF) que minimice la pérdida
por RF a **2.45 GHz fijo**, arrancando desde el **mínimo dB de ambos**, sin saturar
el ADC (nivel RX en rango lineal, lejos de los +37.7 dBFS medidos con cable).

## Condiciones fijas

- freq `2.45e9` en ambos extremos, `sample_rate=8e6`, `bandwidth=20e6`, `sps=8`.
- App Fase 1: `send_only_4_bytes` (1 byte, contador rodante de 8 bits).
- Duración por punto de barrido: **15 s @ 10 Hz** (~150 tramas); confirmación final
  con **60 s @ 20 Hz** en el óptimo.
- Antenas separadas (sin atenuador físico; el "atenuador" es software).

## Tasks

### Task 0 — Infraestructura (sin tocar `config.py`)
1. Overrides de parámetros RF por variable de entorno en `radio_modes.params_for`
   (`RADIO_BLADE_GAIN`, `RADIO_BLADE_IF_GAIN`, `RADIO_HACKRF_GAIN`, …). Sin env el
   comportamiento actual no cambia; `run_radio`/`grc_sync` heredan la env, así que
   todo el pipeline (check → sync → compilar → flowgraph) sigue consistente.
2. Driver `radio/bench_gains.py`: por punto exporta la env → `run_phase1.sh N I` →
   parsea `RESUMEN_TX`/`RESUMEN_RX`/`PERDIDA` → tabla + JSON.
3. Suite `unittest` a verde (159 tests, sin hardware).

### Task 1 — Línea base mínima
Ambos radios al mínimo (blade TX −23.75 / if mín; hackrf RX LNA 0). Con las antenas
más separadas, ¿aparece el enlace por fin o sigue en silencio?

### Task 2 — Pass A: barrido TX (RX al mínimo)
TX ∈ min y vecinos hacia arriba, en función del rango real leído en situ.

### Task 3 — Pass B: barrido RX (TX en el ganador de A)
RX ∈ rango real (LNA; si hace falta VGA/BB para bajar del piso, se extiende).

### Task 4 — Decisión
60 s @ 20 Hz en el óptimo (+1 vecino); proponer el cambio concreto en `config.py`
y commit.

## Artefactos

- Tabla + JSON por pasada en `send_only_4_bytes/logs/bench_<stamp>/`.
- Este documento como registro de la decisión (se actualizará con el resultado).

## Resultados (2026-10-08)

### Baseline — mínimo dB en ambos
TX −23.75 / if 0, RX RF 0 + IF 0 + BB 0, 15 s @ 10 Hz → **0/150 (100%)**.

### Pass A — barrido TX con RX en el piso (RF 0/IF 0/BB 0)
`send_only_4_bytes/logs/bench_20261008_114518/` → **0/150 en −10, 0, 10, 20, 30, 40**.

### Pass B — barrido RX con TX=40
Combinaciones (RF, IF, BB) = (14,0,0), (14,20,20), (14,40,20), (14,62,20), (14,62,62)
→ **0/150 en todas** (logs `bench_20261008_11*`).

### Diagnóstico con antenas (aircheck)
Con TX=40/if20 transmitiendo y HackRF medida con `diagnose.py power`:

```
radio=hackrf freq=2450MHz Fs=8MHz BW=20MHz gain=40dB
rms= -29.0 dBFS  pico= 0.6 dBFS  SATURADO
```

**Conclusión:** la RF **sí llega** por las antenas y **satura el ADC** (+0.6 dBFS pico)
con las ganancias probadas. El barrido nunca cayó en la ventana "fuerte pero sin
recortar, débil pero decodificable": a RX bajo era incomodulable y a RX alto
recortaba. Siguiente paso: afinar en esa ventana lineal (nivel objetivo −25…−10 dBFS).

### Notas de infraestructura descubiertas en el camino
- El `gain0` de la HackRF vía osmosdr es RF **solo 0 o 14** (el `gain: 40` de config se
  clampea desde el driver); las etapas reales son IF 0–62 y BB 0–62.
- `RADIO_<MODO>_<CLAVE>` sobrescribe cualquier clave de `RADIO_PARAMS` sin tocar
  config (`radio/radio_modes.py:params_for`); `radio/bench_gains.py` barre puntos,
  y `bench_gains restore` devuelve los flowgraphs a config.

## Causa raíz encontrada (UPDATE 2026-10-08): la RF no llega por las antenas

### 1. WiFi aplasta la banda 2.4 GHz
`diagnose.py sweep` (2.25–2.56 GHz, gain 0) con el TX apagado:

```
2250–2375  rms −32.6  pico −29.1  (plano)
2400        rms −28.3  pico −4.8   ← WiFi
2450        rms −32.4  pico −13.1   ← WiFi
2475        rms −32.5  pico −20.4   ← WiFi
2500–2550  rms −32.7  pico −29.1  (plano)
```

2.45 GHz está permanentemente invadido (picos a −4.8 dBFS ⇒ el ADC recorta), por
eso todo el barrido de ganancias daba 0/150. **Bandas útiles: ≤2375 y ≥2500.**

### 2. En banda limpia (2325 MHz) el RX solo muestra su propio artefacto DC
Con TX apagado O transmitiendo (TX 40, IF 20), y cualquier ganancia de RX:

```
freq=2325MHz RF14/IF20/BB20  DC=(+0.26,+0.92)×RMS  mean=0.022
rms= −32.6 dBFS  pico= −26.8 dBFS
```

El DC del HackRF en el centro de banda (~0.95×RMS) es el único contenido; **el TX del
bladeRF es invisible por las antenas a cualquier ganancia** (−33 dBFS o menos), cuando
por cable la misma cadena entregaba +37.7 dBFS. La ganancia, la frecuencia y los
flowgraphs quedan descartados: **el sospechoso es el camino físico RF**:
- antena de TX en el puerto SMA equivocado (vs. el puerto por el que salió el cable en
  la prueba +37.7 dBFS), o
- el RX de la HackRF sin antena/terminación (solo vería su propio DC/noise).

### Estado
- Ganancia TX/RX, frecuencias y flowgraphs correctos (cadena completa verificada por
  cable). Pendiente: verificación física de antenas/puerto SMA y re-prueba en banda
  limpia (p. ej. 2325 MHz) dentro de la ventana lineal (~−15 dBFS sin recortar).