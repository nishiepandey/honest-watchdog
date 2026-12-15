#!/usr/bin/env bash
# Encode guard: SIGSTOP our ffmpeg/x264 children at >= 82 C (acpitz or x86_pkg_temp), SIGCONT below 74 C.
# Keeps long encodes well under the CPU's thermal limits.
#   bash film/tools/encode_thermal_guard.sh "compose.py" LOGFILE &      (exits when the watched command is gone)
pat="$1"; log="$2"; paused=0
# FIX 2026-12-15: a -f pattern also matched this guard's own command line, so it never exited. Pass a PID, or a
# pattern (then our own pid and parent are excluded).
alive() { if [[ "$pat" =~ ^[0-9]+$ ]]; then kill -0 "$pat" 2>/dev/null; else pgrep -f "$pat" | grep -vxE "$$|$PPID" >/dev/null; fi; }
while alive; do
  hi=0; for z in /sys/class/thermal/thermal_zone*; do t=$(( $(cat $z/temp)/1000 )); case "$(cat $z/type)" in acpitz|x86_pkg_temp) (( t>hi )) && hi=$t;; esac; done
  if (( paused==0 && hi>=82 )); then pkill -STOP -x ffmpeg; paused=1; echo "$(date -u +%T) PAUSE at ${hi}C" >>"$log"; fi
  if (( paused==1 && hi<74 )); then pkill -CONT -x ffmpeg; paused=0; echo "$(date -u +%T) RESUME at ${hi}C" >>"$log"; fi
  sleep 2
done
(( paused==1 )) && pkill -CONT -x ffmpeg; echo "$(date -u +%T) guard exit" >>"$log"
