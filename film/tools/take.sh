#!/usr/bin/env bash
# One live take: fresh hwdash (--live --qmp, new run id) + CDP recording of ?scale=film (+ optional serial console via script -T),
# fault injected at AT seconds with its host UTC logged. Usage: take.sh CAP SECONDS AT 'fault cmd' [console]
set -u
cd "$(dirname "$0")/../.."
VM=$HOME/qnxvm/honest-watchdog; CAP=$1; SECS=$2; AT=$3; CMD=$4; CON=${5:-}
RID=film-$CAP-$(date -u +%Y%m%dT%H%M%SZ); D=film/captures/$CAP; mkdir -p "$D"; echo "$RID" > "$D/run_id"
if [ -f film/captures/.hwdash.pid ]; then P0=$(cat film/captures/.hwdash.pid); kill "$P0" 2>/dev/null
  for i in $(seq 20); do kill -0 "$P0" 2>/dev/null || break; sleep 0.5; done; kill -9 "$P0" 2>/dev/null; fi
for i in $(seq 20); do (exec 3<>/dev/tcp/127.0.0.1/8765) 2>/dev/null || break; sleep 0.5; done
nohup python3 host/dash/hwdash.py --live --vm "$VM" --qmp "$VM/output/qmp.sock" --run-id "$RID" --port 8765 > "$D/hwdash.log" 2>&1 &
echo $! > film/captures/.hwdash.pid; sleep 4
if [ -n "$CON" ]; then
  date +%s%3N > "$D/console.start_ms"
  script -q -T "$D/console.tim" -c "tail -n0 -F $VM/output/qemu.out" "$D/console.log" >/dev/null 2>&1 & SP=$!
fi
node film/tools/cdp_record.mjs --port 9222 --url 'http://127.0.0.1:8765/?scale=film' --out "$D/browser" --width 1920 --height 1080 \
     --scale 1.5 --quality 90 --seconds "$SECS" > "$D/rec.log" 2>&1 & RP=$!
sleep "$AT"
echo "$(date -u +%FT%T.%3NZ) FAULT $CMD" >> "$D/host_events.log"
bash -c "$CMD" >> "$D/fault.log" 2>&1
wait $RP
[ -n "$CON" ] && { pkill -f "tail -n0 -F $VM/output/qemu.out"; kill $SP 2>/dev/null; }
echo "$RID done; frames=$(ls "$D/browser" | grep -c jpg); $(tail -1 ops/thermal.log)"
