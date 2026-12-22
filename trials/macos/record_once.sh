#!/bin/bash
# Records the played test sentence once. Usage: record_once.sh RECORDER SENTENCE.wav OUTDIR NAME
recorder=$1 sentence=$2 out=$3 name=$4
fifo=$(mktemp -u) && mkfifo "$fifo"
"$recorder" < "$fifo" > "$out/$name.raw" 2> "$out/$name.log" &
pid=$!
exec 7> "$fifo"
sleep 2  # the engine needs a moment before the first samples arrive
afplay "$sentence"
sleep 1
exec 7>&-
for _ in $(seq 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
kill -0 "$pid" 2>/dev/null && { echo "recorder did not end, killed" >> "$out/$name.log"; kill -9 "$pid"; }
wait "$pid"
echo "recorder exit $?" >> "$out/$name.log"
rm -f "$fifo"
python3 "$(dirname "$0")/level.py" "$out/$name.raw" >> "$out/$name.log"
echo done > "$out/$name.done"
