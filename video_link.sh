#!/usr/bin/env bash
# Enlace completo en una sola máquina: estación B (RX) primero, luego estación A (TX).
# Las dos estaciones son los mismos scripts que se usarían en dos máquinas
# (video_rx.sh y video_tx.sh); aquí solo se encadenan y al final se cruza el informe.
#
# Uso:
#   ./video_link.sh                               # patrón lavfi, 30 s, con ffplay
#   ./video_link.sh --source camera --seconds 60
#   ./video_link.sh --no-play --seconds 20        # sin ventana (pruebas)

set -u -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="lavfi"
SECS=30
PLAY=()
DRY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --source) SOURCE="$2"; shift 2 ;;
        --seconds) SECS="$2"; shift 2 ;;
        --no-play) PLAY=(--no-play); shift ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "argumento desconocido: $1" >&2; exit 2 ;;
    esac
done
PY="${PYTHON:-python3}"
OUT="$ROOT/logs/video_$(date +%Y%m%d_%H%M%S)"
# El RX escucha el arranque del TX (~10 s) + la transmisión + margen.
RX_SECS=$(awk -v s="$SECS" 'BEGIN{printf "%d", s + 30}')

if [ "$DRY" -eq 1 ]; then
    "$ROOT/video_rx.sh" --dry-run --out "$OUT/rx" --seconds "$RX_SECS" "${PLAY[@]}"
    "$ROOT/video_tx.sh" --dry-run --out "$OUT/tx" --source "$SOURCE" --seconds "$SECS"
    echo "informe: $PY radio/video_report.py $OUT/rx $OUT/tx"
    exit 0
fi

mkdir -p "$OUT/rx"
"$ROOT/video_rx.sh" --out "$OUT/rx" --seconds "$RX_SECS" "${PLAY[@]}" &
RXPID=$!
trap 'kill -INT "$RXPID" 2>/dev/null; wait "$RXPID" 2>/dev/null; exit 130' INT TERM

# Escuchar primero: el TX no arranca hasta que el receptor está listo.
for _ in $(seq 1 60); do
    grep -q RX_LISTO "$OUT/rx/receiver.log" 2>/dev/null && break
    if ! kill -0 "$RXPID" 2>/dev/null; then echo "el RX no arrancó" >&2; exit 1; fi
    sleep 0.5
done
grep -q RX_LISTO "$OUT/rx/receiver.log" 2>/dev/null || { echo "el RX no quedó escuchando" >&2; kill -INT "$RXPID"; wait "$RXPID"; exit 1; }

"$ROOT/video_tx.sh" --out "$OUT/tx" --source "$SOURCE" --seconds "$SECS"
TX_RC=$?
sleep 3                      # lo último que salió todavía está en el aire / en la cola
kill -INT "$RXPID" 2>/dev/null
wait "$RXPID"
trap - INT TERM

echo
"$PY" "$ROOT/radio/video_report.py" "$OUT/rx" "$OUT/tx"
echo "logs: $OUT"
exit "$TX_RC"
