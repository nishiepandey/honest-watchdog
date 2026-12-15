#!/usr/bin/env bash
# Read-only thermal telemetry, one line every ${1:-20}s, to ops/thermal.log.
# Limits come from the device's own ACPI trip points; we treat
# (critical trip - 25C) as the soft ceiling for sustained heavy work.
log="$(dirname "$0")/thermal.log"
interval="${1:-20}"
while true; do
  line="$(date -u +%FT%TZ)"
  for z in /sys/class/thermal/thermal_zone*; do
    line+=" $(cat "$z/type")=$(( $(cat "$z/temp") / 1000 ))C"
  done
  line+=" load=$(cut -d' ' -f1 /proc/loadavg)"
  echo "$line" >> "$log"
  sleep "$interval"
done
