#!/usr/bin/env bash
# Boot the mkqnximage QNX 8.0 x86_64 image under QEMU with user-mode NAT
# (no host bridge / sudo), an emulated hardware watchdog, and 1 vCPU.
#   localhost:11022 -> target :22 (ssh)
# Watchdog: Intel 6300ESB PCI (-device i6300esb) by default, or WDT=ib700.
# The watchdog action is a full machine reset (-action watchdog=reset); the
# serial console is appended to output/qemu.out across resets. QEMU's own
# WATCHDOG/RESET events are available on the QMP socket output/qmp.sock (host clock).
# Usage: tools/qnx/run_qemu.sh [vm_dir] [start|stop|status]
# Env:   QEMU_SMP (default 1), WDT=i6300esb|ib700|none
set -euo pipefail
vm="${1:-$HOME/qnxvm/honest-watchdog}"; cmd="${2:-start}"
cd "$vm"
pidf=output/qemu.pid
case "$cmd" in
  stop) [ -f "$pidf" ] && kill "$(cat "$pidf")" 2>/dev/null; rm -f "$pidf"; echo stopped; exit 0 ;;
  status) [ -f "$pidf" ] && kill -0 "$(cat "$pidf")" 2>/dev/null && echo running || echo stopped; exit 0 ;;
esac
ram=$(sed -n "s/^OPT_RAM='\(.*\)'/\1/p" local/options || true)
kvm=(-cpu max); [ -w /dev/kvm ] && kvm=(--enable-kvm -cpu host)
wdt=(); case "${WDT:-i6300esb}" in
  i6300esb) wdt=(-device i6300esb -action watchdog=reset) ;;
  ib700)    wdt=(-device ib700 -action watchdog=reset) ;;
  none)     wdt=() ;;
esac
cpus="${QEMU_SMP:-1}"
nice -n 5 qemu-system-x86_64 -smp "$cpus" "${kvm[@]}" -m "${ram:-1G}" \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:11022-:22 \
  -device virtio-net-pci,netdev=net0 \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
  "${wdt[@]}" \
  -kernel output/ifs.bin -display none -vga none -serial file:output/qemu.out -monitor none \
  -qmp unix:output/qmp.sock,server=on,wait=off \
  -pidfile "$pidf" -daemonize $(cat output/build/qemu_options 2>/dev/null)
echo "started pid $(cat "$pidf") (-smp $cpus, watchdog ${WDT:-i6300esb}); console: $vm/output/qemu.out"
