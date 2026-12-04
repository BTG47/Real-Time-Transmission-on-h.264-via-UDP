# 14 · Vídeo H.264 por aire: estado al 2026-10-14

Sesión del 2026-10-14 (bladeRF 2.0 micro TX1 → HackRF One, antenas dipolo de 2,4 GHz a 1,2 m).
Todo es **VERIFIED** (medida propia, prueba o código) salvo lo marcado **INFERRED**.
Commits: `4e8e34f` … `9d370bd` en `blade_protocol_adaptation`.

## 1. Resultado

**El vídeo H.264 llega por aire de punta a punta**, con webcam o con el patrón de ffmpeg, y se
reproduce en ffplay: 320x240 a 15 fps, ~265 kbps, latencia p50 ~100 ms / p95 ~135 ms.
Sin canal de retorno: el TX no espera al RX y el RX se engancha a mitad del flujo.

| Corrida en vivo (lavfi, 30 s, 2,465 GHz) | Pérdida antes del FEC de paquetes | Tras FEC | Frames decodificados |
|---|---|---|---|
| Sin FEC de paquetes (`223837`) | 5,3 % | — | 450/450 (con artefactos) |
| Con FEC 10+2 (`225107`) | 2,9 % | 2,3 % (todo en un corte al arrancar) | 441/450 |
| Con FEC 10+2 (`225404`, con traza) | — | 2,6 %; **0 pérdidas de 6 a 29 s** | 441/450, 0 errores del decodificador |

**Problema abierto que bloquea corridas largas (§5):** a los **~33,5 s de TX continuo** el bladeRF
empieza a emitir una señal con saltos de fase (BER ~7 % con SNR 30 dB) y el enlace se cae.
Hasta resolverlo, las demos deben durar **≤ 25 s por arranque del TX**.

## 2. Arquitectura nueva (dos estaciones, sin retorno)

```
Estación A (TX)                                              Estación B (RX)
ffmpeg/x264 ─► NALUs ─► scheduler ─► pacer ─► FEC paquetes ─► ZMQ 5555
  (capture.py, video_sender.py)                                   │
tx_*.grc: idle fill (PN9) ─► gmsk_mod ─► bladeRF  ~~~ aire ~~~  HackRF ─► x−IIR(DC) ─► LPF ─►
  gmsk_demod ─► correlator ─► PDU ─► ZMQ 5556 ─► CRC/RS ─► FEC paquetes ─► reorden ─► reensamblado ─► ffplay
                                                 (video_receiver.py)
```

- **Trama de radio** (`radio/framing.py`): preámbulo 4×0x55 + access code 64 bits + longitud ×2 +
  RS(255,239) sobre payload+CRC32 + 1 byte de cola. `LINK_FEC_NSYM = 16`.
- **TX continuo** (`radio/gr_blocks/idle_fill.py`, copiado al `epy_block` de `tx_*.grc` por
  `grc_sync`): tramas cuando hay, PN9 cuando no. `gmsk_mod` con `do_unpack=False`; sumidero del
  blade con 32 buffers (latencia ~16 ms en vez de 262 ms).
- **RX** (`rx_*.grc`): `x − single_pole_iir(1/16384)` para el DC (el `dc_blocker_cc(1024, largo)` solo
  daba 1,2x tiempo real a 8 Msps y la HackRF desbordaba), LPF de canal, correlator umbral 4.
- **Vídeo** (`ffmpeg_video_source.py`): libx264 baseline, zerolatency, CBR, intra-refresh (keyint 30),
  SPS/PPS repetidos, AUD por frame, `slice-max-size` = 476 (un slice por datagrama de 500 B).
- **Pacer** (`transport/pacer.py`): `RADIO_AIR_BUDGET_BPS = 750e3` contando todo el framing.
- **FEC de paquetes** (`transport/packet_fec.py`): Cauchy RS en GF(256), K=10 datos + M=2 paridad,
  cabecera de 6 B; el RX reordena por la secuencia de 32 bits (`packets/reorder.py`, plazo 150 ms).
- **Estadísticas** (`metrics/link_stats.py`, `radio/video_report.py`): PER antes/después del FEC,
  descartes CRC/FEC, goodput, latencia (timestamp de pared: exacto en una máquina, NTP con dos),
  frames decodificados, PSNR/SSIM (cota inferior si se pierden frames).
- **Scripts**: `video_rx.sh` (B), `video_tx.sh` (A), `video_link.sh` (las dos en una máquina).

## 3. Hallazgos medidos (por orden de impacto)

| # | Hallazgo | Evidencia | Arreglo |
|---|---|---|---|
| 1 | CPU limitada a 1,2 GHz (tuned `powersave`, turbo off) → la HackRF desbordaba | 191 'O' en 10 s solo RX | `sudo tuned-adm profile throughput-performance` + turbo (lo hizo el usuario) |
| 2 | Disco con presión de E/S ~80–90 % (GNOME Software/flatpak/dnf5daemon) | `/proc/pressure/io` | No resuelto; las capturas van a `/dev/shm` |
| 3 | `dc_blocker_cc(1024, largo)` = 1,2x tiempo real a 8 Msps | 445 'O' en una corrida de vídeo | x−IIR(1/16384): igual decodificación en 3 capturas, 22x tiempo real |
| 4 | SNR insuficiente con el amp de la HackRF apagado | 200 B: amp OFF/LNA32/VGA20 41 % OK; amp ON/LNA16/VGA30 96,7 %; LNA24 comprime (80 %) | config: hackrf gain 14, if 16, bb 30; blade 66 |
| 5 | Filtro analógico de la HackRF a 20 MHz con 8 Msps → se pliega la WiFi | misma señal: 87 % (20 MHz), 96,8 % (8 MHz), 97,2 % (3,5 MHz) | `bandwidth: 3.5e6` |
| 6 | 2,44 GHz dentro de una WiFi activa | barrido: 2432–2455 MHz ocupado, 2457–2478 MHz en el piso | `freq: 2.465e9` → PER en vivo 36 % → 5,4 % |
| 7 | Error residual de 1–5 bits por trama | análisis de fallos en capturas | RS(255,239) en la trama |
| 8 | Ráfagas de ~400 µs con fase que deriva ~2,6 B/trama (**INFERRED: Bluetooth**, ranura de 625 µs) | posición del error entre tramas | FEC de paquetes 10+2 |
| 9 | Relleno 0101 = portadora casi pura en DC → el quitador de DC la aprende | simulación CFO 0: 31/60 vs 60/60 con PN9 | relleno PN9 |
| 10 | Scheduler con 32 grupos/cola tiraba slices de un IDR | 99 descartes en una corrida | 256 grupos/cola |
| 11 | Datagramas de 250 B no mejoran (las pérdidas son por trama, no por bit) | 500 B 4,3 %, 250 B 7,1 % en el aire | se queda en 500 B |
| 12 | Timing loop (`gain_mu` 0,025–0,175) no influye | mismo nº de tramas OK | sin cambio |

**Caracterización de SNR** (1,5 MHz, `iq_probe.py --band` / señal continua): TX 60 amp OFF 14,3 dB;
TX 66 amp OFF 20,0 dB; TX 66 amp ON LNA16 23,7 dB; LNA16/VGA30 31,6 dB. El "SNR del ojo" del canal real
coincide con la simulación AWGN a ~3 dB menos (`continuous_check` está calibrado).

**Dirección inversa (HackRF TX → blade RX): no concluyente.** Dio SNR −5…+2 dB, pero
`radio_modes.py` solo sincroniza `if_gain` de la HackRF en RX, así que el VGA de TX se quedó en 20
(hasta ~27 dB menos de lo previsto). Para repetirla hay que dar ganancias por rol (TX/RX) en
`config.RADIO_PARAMS` — hoy un mismo `if_gain` sería LNA en RX y VGA en TX.

## 4. Pendiente inmediato: corte al arrancar el emisor

En todas las corridas hay un corte de ~0,3–0,65 s, **4–5 s después del primer paquete** (traza:
silencio de 455 ms, 45 paquetes seguidos). El TX entregó todo (scheduler 1 descarte, idle fill 0),
la HackRF no desbordó. Causa **sin determinar**.

## 5. Problema abierto principal: el TX del bladeRF se corrompe a los ~33,5 s

| Prueba (TX solo + tramas aleatorias, capturas HackRF decodificadas offline) | Resultado |
|---|---|
| Deriva, 7 capturas cada 9 s | SNR 30 dB constante y tramas detectadas siempre; CRC OK al 100 % hasta t≈24 s, 17 % a 33 s, **0 %** desde entonces |
| Corrida A desde frío (33 → 41 °C) | OK a 10/20 s; 0 % a 30/40 s (~67 000 saltos de fase en 0,45 s) |
| Corrida B justo después, en caliente | OK a 5/15 s → **reiniciar el flowgraph lo arregla**; no es (solo) temperatura |
| Re-sintonizar la misma frecuencia cada 10 s sin reiniciar | Peor: a los 37 s casi no se detectan tramas |
| `gmsk_mod` offline 40 Mbit (320 M muestras) | Produce todas las muestras; sin saltos hasta 2^28 (no se llegó a medir después: prueba interrumpida) |

Los errores son de ~7 % de bits, en rachas, con saltos de fase cada ~150 muestras: la forma de onda
emitida está mal, no es ruido ni pérdida de enganche del RX (cada captura es un `hackrf_transfer` nuevo).

**INFERRED (siguiente prueba):** 33,55 s a 8 Msps son **exactamente 2^28 muestras = 2^30 bytes en
SC16**. Apunta a un contador que desborda en la cadena de TX: gr-bladeRF sink, libbladeRF (sync TX sin
metadata) o el FPGA v0.15.3 / FW v2.4.0 (la librería avisa "legacy message size; upgrade FW ≥ 2.5.0
y FPGA ≥ 0.16.0"). Cómo seguir:
1. Terminar la prueba interrumpida: `gmsk_mod` → `skiphead(2^28 ± 3e5)` → comprobar saltos de fase.
   Si sale limpio, el fallo está en el sumidero/driver/FPGA.
2. Repetir la deriva a **4 Msps** (sps 4): si el corte pasa a ~67 s, es un contador de muestras.
3. TX por `bladeRF-cli` con un archivo largo (sin gr-bladeRF): separa gr-bladeRF de libbladeRF/FPGA.
4. Actualizar FW/FPGA del bladeRF (acción del usuario; ver doc 10 para el procedimiento y riesgos).
5. Parche temporal si hace falta: reiniciar el flowgraph de TX cada ~25 s (corte de ~7 s) o
   probar `metadata=True` en el sumidero.

## 6. Configuración óptima medida (`config.py` actual)

| Parámetro | Valor | Por qué |
|---|---|---|
| `freq` | 2,465 GHz | hueco sin WiFi aquí; repetir `hackrf_sweep -f 2400:2500` en otro sitio |
| blade `gain` | 66 | techo aprobado; a 60 se pierden ~6 dB |
| hackrf `gain / if_gain / bb_gain` | 14 / 16 / 30 | amp ON (+5 dB SNR), LNA 16 sin compresión |
| hackrf `bandwidth` | 3,5 MHz | antialias |
| `RADIO_DATAGRAM_BYTES` | 500 | menos pérdidas que 250 |
| `LINK_FEC_NSYM` | 16 | RS(255,239) |
| `VIDEO_FEC_K / M` | 10 / 2 | ráfagas de interferencia |
| Vídeo | 320x240 @ 15, 250 kbps, keyint 30 | cabe con FEC en ~420 de 750 kbps |

Requisitos de la máquina: ffmpeg de RPM Fusion (libx264 y decodificador h264 nativo),
`python3-reedsolo`, perfil `throughput-performance` con turbo, antena en TX1 del bladeRF.

## 7. Reproducir

```bash
python3 -m unittest discover -s test -t .                     # 358 pruebas, sin hardware
./video_link.sh --source lavfi --seconds 25                   # una máquina, patrón de prueba
./video_link.sh --source camera --seconds 25                  # webcam
./video_rx.sh  /  ./video_tx.sh --source camera --seconds 25  # dos estaciones (dos terminales)
python3 radio/video_report.py logs/video_<fecha>/rx logs/video_<fecha>/tx
python3 -m radio.continuous_check video in.h264 out.h264 --channel hackrf --snr 20   # simulado
python3 -m radio.continuous_check decode cap.bin              # captura de hackrf_transfer
```

## 8. Siguientes pasos

1. Cerrar §5 (contador a 2^28) — sin eso no hay demo larga.
2. Explicar el corte de arranque de §4 (traza + `RADIO_DEBUG=1`).
3. Ganancias por rol en `RADIO_PARAMS` y repetir el A/B en dirección inversa.
4. Probar 640x360 a 400–500 kbps (cabe en el presupuesto de aire; sin medir).
5. Quitar la presión de E/S del sistema y comprobar el PSNR con frames alineados.
