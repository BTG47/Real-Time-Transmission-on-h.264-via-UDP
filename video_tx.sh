#!/usr/bin/env bash
# Estación A (TX): flowgraph de TX (continuo) + emisor de vídeo H.264.
# No espera al receptor: arranca cuando quieras; el RX se engancha a mitad del flujo.
#
# Uso:
#   ./video_tx.sh --source lavfi --seconds 30   # patrón de prueba de ffmpeg
#   ./video_tx.sh --source camera               # webcam, hasta Ctrl+C
#   ./video_tx.sh --radio hackrf                # otra radio de TX (enlace hackrf->blade)
#   ./video_tx.sh --dry-run                     # imprime lo que lanzaría
#
# Deja en <out> (por defecto logs/video_<fecha>/tx): sent.h264, tx_stats.json,
# tx_flowgraph.log, sender.log, ffmpeg.log.

set -u -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="lavfi"
SECONDS_ARG=""
OUT=""
RADIO=""
DRY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --source) SOURCE="$2"; shift 2 ;;
        --seconds) SECONDS_ARG="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --radio) RADIO="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "argumento desconocido: $1" >&2; exit 2 ;;
    esac
done
case "$SOURCE" in camera|lavfi|test) ;; *) echo "--source: camera|lavfi|test" >&2; exit 2 ;; esac

PY="${PYTHON:-python3}"
[ -n "$RADIO" ] && export RADIO_TX_MODE="$RADIO"
OUT="${OUT:-$ROOT/logs/video_$(date +%Y%m%d_%H%M%S)/tx}"

SEND=("$PY" capture.py --source "$SOURCE" --out "$OUT")
[ -n "$SECONDS_ARG" ] && SEND+=(--seconds "$SECONDS_ARG")
FLOW=("$PY" radio/run_radio.py --tx)

if [ "$DRY" -eq 1 ]; then
    echo "out: $OUT"
    echo "tx_mode: ${RADIO_TX_MODE:-config}"
    echo "flowgraph: ${FLOW[*]}"
    echo "emisor: ${SEND[*]}"
    exit 0
fi

cd "$ROOT" || exit 2
mkdir -p "$OUT"

if ss -ltn 2>/dev/null | grep -q ':5555 '; then
    echo "el puerto 5555 está ocupado: ¿queda un emisor de otra corrida?" >&2
    exit 1
fi
if ! "$PY" radio/run_radio.py --check >"$OUT/check.log" 2>&1; then
    echo "el enlace no está listo; ver $OUT/check.log" >&2
    tail -15 "$OUT/check.log" >&2
    exit 1
fi

FIFO="$OUT/.fg_stdin"
rm -f "$FIFO"; mkfifo "$FIFO"
exec 6<>"$FIFO"

FG=""
SND=""
cleanup() {
    [ -n "$SND" ] && kill -TERM "$SND" 2>/dev/null && wait "$SND" 2>/dev/null
    SND=""
    if [ -n "$FG" ]; then
        kill -TERM -- "-$FG" 2>/dev/null; sleep 1; kill -KILL -- "-$FG" 2>/dev/null
    fi
    FG=""
    exec 6>&- 2>/dev/null
    rm -f "$FIFO"
}
trap cleanup EXIT
# Ctrl+C / SIGTERM: el emisor termina limpio (guarda tx_stats.json) y se apaga la radio.
trap '[ -n "$SND" ] && kill -TERM "$SND" 2>/dev/null' INT TERM

echo "== TX: flowgraph (${RADIO_TX_MODE:-config}, transmisión continua) -> $OUT"
setsid "${FLOW[@]}" <&6 >"$OUT/tx_flowgraph.log" 2>&1 &
FG=$!
sleep 8          # el bladeRF tarda en cargar y calibrar
if ! kill -0 "$FG" 2>/dev/null; then
    echo "el flowgraph de TX salió antes de tiempo:" >&2
    tail -20 "$OUT/tx_flowgraph.log" >&2
    exit 1
fi

echo "== TX: emisor de vídeo ($SOURCE${SECONDS_ARG:+, ${SECONDS_ARG}s})"
"${SEND[@]}" > >(tee "$OUT/sender.log") 2>&1 &
SND=$!
RC=0
while kill -0 "$SND" 2>/dev/null; do
    wait "$SND"; RC=$?
done
SND=""
cleanup
trap - EXIT INT TERM
echo "== TX: radio apagada"
grep -h 'idle_fill' "$OUT/tx_flowgraph.log" | tail -1
exit "$RC"
