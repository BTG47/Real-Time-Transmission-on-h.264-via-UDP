# 12 · Estado actual y resumen de cambios (SUPLEMENTO FASE 1)

Fecha: 2026-10-08 (última sesión) · Rama: `blade_protocol_adaptation`
Estado: **Fase 1 sin cerrar — bloqueada por el camino físico RF** (no hay acceso a
la bladeRF ni a la HackRF en este momento).

> Este documento resume lo hecho, probado y pendiente. Complementa a
> `10_BLADERF_TX_FIX_PLAN.md` (plan de flasheo retirado) y
> `11_BENCHMARK_GANANCIAS.md` (plan aprobado y ejecutado).

## 1. Objetivo de la Fase 1

Cerrar un enlace RF monocanal **bladeRF TX → HackRF RX** (1 byte sin vídeo) a
20 MHz BW / 8 Msps / GMSK sps=8, con flujo UDP-like SimpleRTP sobre ZMQ PDU,
medir pérdida real y poner un umbral.

**Estado del objetivo: NO alcanzado** — el enlace por antenas no llega a
decodificar 1 frame. Se identificó la causa probable (física), no se flasheó
nada y el código quedó verificado por suite (261 tests).

## 2. Cambios de código realizados (sin commitear)

| Área | Cambio | Por qué |
|------|--------|---------|
| `radio/radio_modes.py` | Overrides de RF por env `RADIO_<MODO>_<CLAVE>` en `params_for()` | Barrer ganancias **sin tocar `config.py`** (regla del usuario) |
| `radio/bench_gains.py` (nuevo) | Driver de benchmark: `pass_a`/`pass_b`/`restore`, tabla+JSON | Ejecutar los barridos de ganancia y volver los flowgraphs a config |
| `config.py` | `hackrf`: añadidos `if_gain: 20`, `bb_gain: 20` | HackRF tiene 2 etapas de ganancia más (IF/BB) que había que parametrizar |
| `radio/flowgraphs/rx_hackrf.{grc,py}` | Parámetros `if_gain0`/`bb_gain0` + `set_if_gain(20)`/`set_bb_gain(20)` | Exponer las etapas IF/BB en el flowgraph RX |
| `radio/radio_modes.py` + `grc_params()` | `HACKRF_RX_STAGE_PARAMS` (if/bb **solo en RX**; en TX se saltan) | En el TX hackrf no existen; evita keys inválidas |
| `test/{test_radio_modes,test_flowgraph_sync}.py` | Tests nuevos + ajustados (`freq_corr` en vez de `if_gain`; env overrides; IF/BB) | TDD de la infraestructura |
| `test/test_bench_gains.py` (nuevo) | 5 tests de parseo `RESUMEN_TX/RX/PERDIDA` | El driver usa el parser |

Suite: **261 tests → verde** (equivale a `python -m unittest discover -s test -t .`
con los flowgraphs sincronizados). En el commit `20ada05` quedó la Fase 1
(scripts TX/RX + orquestador).

## 3. Lo PROBADO en hardware (evidencia guardada)

Referencia de partida: **10_BLADERF_TX_FIX_PLAN.md** concluyó (UPDATE 2026-10-08):
el TX **sí radia** — taps por cable +37.7 dBFS (GMSK) / +43.8 dBFS (tono), switch
RF activo (TXB, LOWBAND), RSSI −42 dB. El plan de flasheo FW/FPGA quedó **retirado**
(era un artefacto de medición: se leía el switch sin `enable_module()`).

Benchmark (plan 11): antenas separadas, frecuencia 2.45 GHz, 15 s @ 10 Hz:

| Prueba | Configuración | Resultado |
|--------|---------------|-----------|
| Línea base | TX −23.75/if0 · RX RF0+IF0+BB0 | **0/150** |
| Pass A (TX) | TX −10→+40 · RX piso | **0/150 en todos** |
| Pass B (RX) | TX=40 · RX RF14 × IF/BB 0→62 | **0/150 en todos** |
| Rangos reales | sonda in situ | blade TX −23.75…+66 (paso 0.25); RX −15…+60; HackRF: RF **solo 0/14**, IF/BB 0–62 |
| Aircheck pb `diagnose.py power` | TX 40/20 transmitiendo, antenas | `rms −29 dBFS, pico +0.6 → SATURADO` |
| `diagnose.py sweep` 2.25–2.56 GHz (TX off) | gain 0 | **WiFi invade 2400–2475** (pico −4.8 dBFS); limpio ≤2375 y ≥2500 |
| Probe @2325 (banda limpia) | TX off **y** TX 40 × 5 RX | **siempre** `rms −32.6, DC≈0.95×RMS` — el TX es invisible |
| Mismo @2450 | sonda | WiFi + clipping dominan (pico +3.0 fijo) |

## 3b. Lo que NO se tocó (a propósito)

- No se flasheó FW/FPGA de la bladeRF (plan `10_BLADERF` retirado: el TX radia bien).
- `config.py` **no** se ajustó para tuning (frecuencia sigue en `2.45e9`); solo se
  añadieron las claves de infraestructura `if_gain`/`bb_gain` al bloque `hackrf`.
- No se tocó el código de protocolo/códec (framing SimpleRTP, fragmentación,
  prioritización SPS/PPS) ni la app Fase 1 (`send_only_4_bytes`).
- Sin verificación física de antenas/puerto SMA (pendiente; sin acceso al hardware).
- Sin commits nuevos: todo lo de infra y pruebas sigue sin commitear sobre `20ada05`.

## 4. Caminos tomados (decision log) — siguiendo la info guardada

1. **Cable directo satura el ADC** (+37.7 dBFS clavado, insensible a −38 dB de
   ganancia) → camino: **quitar el cable y atenuar solo con software**:
   separar antenas + barrer ganancias desde el mínimo (plan 11, aprobado por Bruno).
2. **Barrer sin tocar config** (regla del usuario) → camino: **overrides por env**
   (`RADIO_BLADE_GAIN`, `RADIO_HACKRF_GAIN`, `_IF_GAIN`, `_BB_GAIN`) + driver
   `bench_gains.py` que regenera los flowgraphs por punto.
3. **Todo 0/150 incluso al máximo TX** → camino: **medir nivel real** con
   `diagnose.py power` → la RF llega pero **satura**. Objetivo: ventana
   lineal (~−25…−10 dBFS).
4. **Lo medido no dependía de la ganancia RX** (pico +3.0 en todas las configs)
   → camino: **`sweep` espectral** → **WiFi permanente en 2.4 GHz**; la banda de
   trabajo (2.45) quedó descartada → camino: banda limpia **2325 MHz** (≤2375).
5. **En banda limpia el nivel no cambia con TX off/on ni con ganancia** → camino:
   **probe DC** → solo DC interno del HackRF (~0.95×RMS); el TX es invisible por
   antenas (−33 dBFS o menos) aunque por cable daba +37.7.
6. **No es ganancia, ni frecuencia, ni flowgraphs** (todos verificados) → causa
   inferida: **camino físico RF** — antena TX en el puerto SMA equivocado
   (vs. el puerto del cable de éxito) o antena RX ausente/terminación.

**Decisión de seguridad de hardware**: sin la blade/hack no se fuerza nada; sigue
pendiente la verificación física.

## 5. Lo que FALTA (pendiente)

1. **[Físico] Verificar antenas/puerto**: antena TX en el **mismo puerto SMA** que
   tenía el cable de éxito (+37.7 dBFS; blade 2.0 micro tiene TX‑A/TX‑B); HackRF
   con antena en su conector.
2. **[Prueba] Reanudar en banda limpia 2325 MHz** (env `RADIO_*_FREQ`, sin tocar
   config): TX 40 / RX RF14‑IF20‑BB20 → frames; si no, ajustar por nivel de
   `probe_level.py` hasta caer en `rms ~−15 dBFS` sin pico>−2 (ventana lineal).
3. **[Confirmación] óptimo**: 60 s @ 20 Hz en el punto ganador.
4. **[Commit] Mover a `config.py`** la frecuencia/ganancias elegidas y commitear
   (hoy: config sigue en 2.45 GHz y los cambios de infra sin commit).
5. **[Umbral]** definir `perdida_pct` tolerada + `metrics.json`; cerrar Fase 1.
6. **[Fase 2]** transporte de vídeo H.264 real (SPS/PPS críticos) sobre el enlace.

## 6. Cómo reanudar (checklist sin hardware)

```bash
PY=$HOME/miniconda3/envs/radio/bin/python
"$PY" radio/bench_gains.py restore        # deja los flowgraphs en config
"$PY" -m unittest discover -s test -t .   # 261 tests → verde
```

Comandos útiles: `diagnose.py power|sweep|tap`, `bench_gains.py pass_a|pass_b|restore`,
`send_only_4_bytes/run_phase1.sh [segundos] [intervalo]`. Los logs quedan en
`send_only_4_bytes/logs/{phase1_,bench_}_*`.