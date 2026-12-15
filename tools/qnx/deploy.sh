#!/usr/bin/env bash
# Copy the built binaries + autostart to the running target's /data/hw.
# Usage: tools/qnx/deploy.sh [honest|naive|off] [esb|ib700]
set -euo pipefail
repo="$(cd "$(dirname "$0")/../.." && pwd)"
mode="${1:-honest}"; backend="${2:-esb}"
t="$repo/tools/qnx/tssh.sh"
"$t" "mkdir -p /data/hw /data/honestwd"
"$t" scp "$repo"/out/x86_64/{wdtd,honestwd,hwtask,hwfault,wdtop} "$repo/target/image/autostart.sh" root@127.0.0.1:/data/hw/
"$t" "chmod +x /data/hw/*; echo $mode > /data/hw/mode; echo $backend > /data/hw/backend; ls -l /data/hw"
"$t" "cd /data/hw && sha256sum wdtd honestwd hwtask hwfault wdtop 2>/dev/null || true"
