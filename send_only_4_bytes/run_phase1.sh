#!/usr/bin/env bash
# Fase 1: levanta el enlace completo, manda bytes y mide el % de pérdida.
#
# Orden importa:
#   1. RX flowgraph  (abre la HackRF y hace bind en 5556)
#   2. rx_byte       (se conecta al 5556)
#   3. TX flowgraph  (abre la bladeRF y conecta al 5555)
#   4. tx_byte       (hace bind en 5555) — después, porque ZMQPduTransport
#                     espera un PULL 5 s y si no lo hay levanta NoPeerError.
#   5. espera a rx_byte, para no cortarle la cola
#   6. teardown (siempre, venga lo que venga: el trap libera los SDR)
#
# Uso:
#   ./send_only_4_bytes/run_phase1.sh            # 30 s a 10 Hz
#   ./send_only_4_bytes/run_phase1.sh 60 5       # 60 s a 5 Hz
#   RADIO_DEBUG=1 ./send_only_4_bytes/run_phase1.sh

set -u -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECONDS_TOTAL="${1:-30}"
INTERVAL="${2:-0.1}"

# El intérprete con GNU Radio + pyzmq; se puede sobreescribir con PYTHON=...
if [ -n "${PYTHON:-}" ]; then
    PY="$PYTHON"
elif [ -x "$HOME/miniconda3/envs/radio/bin/python" ]; then
    PY="$HOME/miniconda3/envs/radio/bin/python"
else
    PY="python3"
fi

# rx_byte arranca ~10 s antes que tx_byte (2 s + 8 s de espera al flowgraph TX); la ventana
# tiene que cubrir ese arranque ademas de la transmision completa, o la perdida sale inflada.
STARTUP_MARGIN=15
RX_DURATION="$(awk -v s="$SECONDS_TOTAL" -v m="$STARTUP_MARGIN" 'BEGIN{printf "%.1f", s+m}')"
STAMP="$(date +%Y%m%d_%H%M%S)"
LOGDIR="$ROOT/send_only_4_bytes/logs/phase1_$STAMP"
mkdir -p "$LOGDIR"

FGFIFO="$LOGDIR/.fg_stdin"
mkfifo "$FGFIFO"
# El main() generado hace `input('Press Enter to quit: ')` envuelto en
# `except EOFError: pass`: con stdin cerrado el flowgraph se sale solo nada más
# arrancar. Le damos un fifo abierto en los dos extremos que nunca entrega
# datos, así ese input() se queda bloqueado hasta que llegue la señal.
exec 6<>"$FGFIFO"

# run_radio.py lanza al flowgraph con subprocess.run sin reenviar señales:
# matar al padre deja al hijo huérfano reteniendo el SDR (comprobado). Por eso
# cada flowgraph arranca en su propio grupo de procesos y el teardown mata el
# grupo entero.
PIDS=()    # apps normales: kill <pid>
FG_PGS=()  # flowgraphs: kill -- -<pgid>

cleanup() {
    local pid pg
    for pid in "${PIDS[@]:-}"; do
        [ -n "$pid" ] && kill "$pid" 2>/dev/null
    done
    for pg in "${FG_PGS[@]:-}"; do
        [ -n "$pg" ] && kill -TERM -- "-$pg" 2>/dev/null
    done
    sleep 1
    for pid in "${PIDS[@]:-}"; do
        [ -n "$pid" ] && kill -9 "$pid" 2>/dev/null
    done
    for pg in "${FG_PGS[@]:-}"; do
        [ -n "$pg" ] && kill -KILL -- "-$pg" 2>/dev/null
    done
    exec 6>&- 2>/dev/null
}
trap cleanup EXIT INT TERM

alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }

say() { printf '\n=== %s ===\n' "$*"; }

cd "$ROOT" || exit 2

say "preflight (run_radio.py --check)"
if ! "$PY" radio/run_radio.py --check >"$LOGDIR/check.log" 2>&1; then
    echo "el enlace no está listo; ver $LOGDIR/check.log"
    tail -20 "$LOGDIR/check.log"
    exit 1
fi
tail -5 "$LOGDIR/check.log"

say "1/5 RX flowgraph (HackRF, bind 5556)"
setsid "$PY" radio/run_radio.py --rx <&6 >"$LOGDIR/rx_flowgraph.log" 2>&1 &
RX_FLOW=$!
FG_PGS+=("$RX_FLOW")
sleep 6
if ! alive "$RX_FLOW"; then
    echo "el RX flowgraph salió antes de tiempo; ver $LOGDIR/rx_flowgraph.log"
    tail -30 "$LOGDIR/rx_flowgraph.log"
    exit 1
fi
echo "pid=$RX_FLOW vivo"

say "2/5 rx_byte ($RX_DURATION s)"
"$PY" send_only_4_bytes/rx_byte.py -s "$RX_DURATION" --first 0 \
    >"$LOGDIR/rx_byte.log" 2>&1 &
RX_APP=$!
PIDS+=("$RX_APP")
sleep 2

say "3/5 TX flowgraph (bladeRF, conecta 5555)"
setsid "$PY" radio/run_radio.py --tx <&6 >"$LOGDIR/tx_flowgraph.log" 2>&1 &
TX_FLOW=$!
FG_PGS+=("$TX_FLOW")
sleep 8
if ! alive "$TX_FLOW"; then
    echo "el TX flowgraph salió antes de tiempo; ver $LOGDIR/tx_flowgraph.log"
    tail -30 "$LOGDIR/tx_flowgraph.log"
    exit 1
fi
echo "pid=$TX_FLOW vivo"

say "4/5 tx_byte (${SECONDS_TOTAL}s a ${INTERVAL}s)"
"$PY" send_only_4_bytes/tx_byte.py -s "$SECONDS_TOTAL" -i "$INTERVAL" \
    >"$LOGDIR/tx_byte.log" 2>&1
TX_RC=$?

say "5/5 esperando a rx_byte"
wait "$RX_APP"
RX_RC=$?

cleanup
PIDS=()
FG_PGS=()
trap - EXIT INT TERM

say "RESULTADO"
TX_LINE="$(grep '^RESUMEN_TX' "$LOGDIR/tx_byte.log" | tail -1)"
RX_LINE="$(grep '^RESUMEN_RX' "$LOGDIR/rx_byte.log" | tail -1)"
[ -z "$TX_LINE" ] && TX_LINE="RESUMEN_TX (sin resumen: rc=$TX_RC)"
[ -z "$RX_LINE" ] && RX_LINE="RESUMEN_RX (sin resumen: rc=$RX_RC)"
echo "$TX_LINE"
echo "$RX_LINE"

ENV="$(sed -n 's/.*enviados=\([0-9]*\).*/\1/p' <<<"$TX_LINE")"
REC="$(sed -n 's/.*recibidos=\([0-9]*\).*/\1/p' <<<"$RX_LINE")"
if [ -n "$ENV" ] && [ -n "$REC" ] && [ "$ENV" -gt 0 ]; then
    PERD=$(( ENV - REC ))
    [ "$PERD" -lt 0 ] && PERD=0
    PCT="$(awk -v p="$PERD" -v e="$ENV" 'BEGIN{printf "%.2f", 100*p/e}')"
    echo "PERDIDA enviados=$ENV recibidos=$REC perdidos=$PERD pct=$PCT"
    if [ "$REC" -eq 0 ]; then
        echo "VEREDICTO: no llegó ningún byte — el enlace no está operativo"
        echo "  siguiente: diagnose.py power (¿llega RF?) y RADIO_DEBUG=1 (¿correlator dispara?)"
    elif [ "$PERD" -eq 0 ]; then
        echo "VEREDICTO: los $ENV bytes llegaron todos"
    else
        echo "VEREDICTO: $PCT% de pérdida"
    fi
else
    echo "PERDIDA (no calculable: falta el resumen de un lado)"
fi

[ -f "$LOGDIR/tx_flowgraph.log" ] && {
    echo; echo "--- últimas líneas del TX flowgraph ---"; tail -6 "$LOGDIR/tx_flowgraph.log"; }
[ -f "$LOGDIR/rx_flowgraph.log" ] && {
    echo; echo "--- últimas líneas del RX flowgraph ---"; tail -6 "$LOGDIR/rx_flowgraph.log"; }

echo
echo "logs: $LOGDIR"
echo "  RC tx_byte=$TX_RC rx_byte=$RX_RC"
exit $(( TX_RC != 0 || RX_RC != 0 ))
