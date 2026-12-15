#!/usr/bin/env bash
# Hard-restart the QEMU VM (host side) and wait for ssh. Usage: vm_restart.sh [vm_dir]
vm="${1:-$HOME/qnxvm/honest-watchdog}"; d="$(dirname "$0")"
"$d/run_qemu.sh" "$vm" stop >/dev/null; sleep 1; "$d/run_qemu.sh" "$vm" start >/dev/null
for i in $(seq 1 60); do "$d/tssh.sh" true 2>/dev/null && { echo "ssh up after ~$((i*2)) s"; exit 0; }; sleep 2; done
echo "ssh did not come up"; exit 1
