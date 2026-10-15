#!/usr/bin/env bash
# Estación B (RX): flowgraph de RX + receptor de vídeo. Escucha primero, sin saludo:
# la HackRF es semidúplex y no hay canal de retorno.
#
# Uso:
#   ./video_rx.sh                         # hasta Ctrl+C, con ffplay
#   ./video_rx.sh --seconds 60 --no-play  # 60 s, solo guarda y mide
#   ./video_rx.sh --radio blade           # otra radio de RX (enlace hackrf->blade)
#   ./video_rx.sh --dry-run               # imprime lo que lanzaría
#
# Deja en <out> (por defecto logs/video_<fecha>/rx): received.h264, rx_stats.json,
# rx_flowgraph.log, receiver.log. Con dos máquinas, copia aquí el tx/ del emisor y corre
# radio/video_report.py <rx> <tx> para la pérdida de frames y el PSNR.

set -u -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SECONDS_ARG=""
PLAY=1
OUT=""
RADIO=""
DRY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --seconds) SECONDS_ARG="$2"; shift 2 ;;
        --no-play) PLAY=0; shift ;;
        --out) OUT="$2"; shift 2 ;;
        --radio) RADIO="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) echo "argumento desconocido: $1" >&2; exit 2 ;;
    esac
done

PY="${PYTHON:-python3}"
[ -n "$RADIO" ] && export RADIO_RX_MODE="$RADIO"
OUT="${OUT:-$ROOT/logs/video_$(date +%Y%m%d_%H%M%S)/rx}"

RECV=("$PY" video_receiver.py --out "$OUT" --trace "$OUT/trace.txt")
[ -n "$SECONDS_ARG" ] && RECV+=(--seconds "$SECONDS_ARG")
[ "$PLAY" -eq 0 ] && RECV+=(--no-play)
FLOW=("$PY" radio/run_radio.py --rx)

if [ "$DRY" -eq 1 ]; then
    echo "out: $OUT"
    echo "rx_mode: ${RADIO_RX_MODE:-config}"
    echo "flowgraph: ${FLOW[*]}"
    echo "receptor: ${RECV[*]}"
    exit 0
fi

cd "$ROOT" || exit 2
mkdir -p "$OUT"

if ss -ltn 2>/dev/null | grep -q ':5556 '; then
    echo "el puerto 5556 está ocupado: ¿queda un flowgraph de RX de otra corrida? (pkill -f rx_hackrf.py)" >&2
    exit 1
fi
if ! "$PY" radio/run_radio.py --check >"$OUT/check.log" 2>&1; then
    echo "el enlace no está listo; ver $OUT/check.log" >&2
    tail -15 "$OUT/check.log" >&2
    exit 1
fi

# El main() generado espera Enter: un fifo abierto que nunca entrega datos lo mantiene vivo.
FIFO="$OUT/.fg_stdin"
rm -f "$FIFO"; mkfifo "$FIFO"
exec 6<>"$FIFO"

FG=""
REC=""
cleanup() {
    [ -n "$REC" ] && kill -INT "$REC" 2>/dev/null && wait "$REC" 2>/dev/null
    REC=""
    if [ -n "$FG" ]; then
        kill -TERM -- "-$FG" 2>/dev/null; sleep 1; kill -KILL -- "-$FG" 2>/dev/null
    fi
    FG=""
    exec 6>&- 2>/dev/null
    rm -f "$FIFO"
}
trap cleanup EXIT
# Ctrl+C / SIGTERM: el receptor termina limpio (guarda rx_stats.json) y luego el informe.
trap '[ -n "$REC" ] && kill -INT "$REC" 2>/dev/null' INT TERM

echo "== RX: flowgraph (${RADIO_RX_MODE:-config}) -> $OUT"
setsid "${FLOW[@]}" <&6 >"$OUT/rx_flowgraph.log" 2>&1 &
FG=$!
sleep 5
if ! kill -0 "$FG" 2>/dev/null; then
    echo "el flowgraph de RX salió antes de tiempo:" >&2
    tail -20 "$OUT/rx_flowgraph.log" >&2
    exit 1
fi

echo "== RX: receptor de vídeo (escuchando; Ctrl+C para terminar)"
"${RECV[@]}" > >(tee "$OUT/receiver.log") 2>&1 &
REC=$!
RC=0
while kill -0 "$REC" 2>/dev/null; do
    wait "$REC"; RC=$?
done
REC=""
cleanup
trap - EXIT INT TERM

O=$(grep -o O "$OUT/rx_flowgraph.log" | wc -l)
echo "desbordamientos de la HackRF (O): $O"
[ "$O" -gt 5 ] && echo "  aviso: la CPU o el disco no dan abasto (ver docs/understanding/14_VIDEO_RF.md)"
"$PY" radio/video_report.py "$OUT" || true
exit "$RC"
