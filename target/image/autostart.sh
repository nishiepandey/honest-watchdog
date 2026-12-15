#!/bin/sh
# /data/hw/autostart.sh — bring up the Honest Watchdog stack at boot.
# /data/hw/mode: honest|naive|off   /data/hw/backend: esb|ib700
cd /data/hw || exit 0
# Log to the serial console whether started at boot or by hand over ssh.
if [ -c /dev/ser1 ]; then exec > /dev/ser1 2>&1; else exec > /dev/console 2>&1; fi
[ -e /dev/wdt0 ] && { echo "honestwd: already running"; exit 0; }
# libpci loads its hardware module from the environment (missing => SIGSEGV).
if [ -z "$PCI_HW_MODULE" ]; then
    for m in /lib/dll/pci/pci_hw-Intel_x86.so /proc/boot/pci_hw-Intel_x86.so; do
        [ -e "$m" ] && { PCI_HW_MODULE=$m; export PCI_HW_MODULE; break; }
    done
fi
mode=$(cat mode 2>/dev/null || echo honest)
[ "$mode" = off ] && { echo "honestwd: autostart off"; exit 0; }
backend=$(cat backend 2>/dev/null || echo esb)
window=$(cat window 2>/dev/null || echo 60000)   # crash-loop window (ms)
rm -f /tmp/hw_crashloop_*
mkdir -p /tmp/hw && cp /data/hw/hwtask /tmp/hw/hwtask
echo "honestwd: boot $(date) mode=$mode backend=$backend"
/data/hw/wdtd -b "$backend" &
# No automatic fallback to ib700: that ISA part cannot be detected, so wdtd
# could "arm" a chip that is not there. Choose it explicitly (echo ib700 > backend).
waitfor /dev/wdt0 5 || { echo "honestwd: /dev/wdt0 did not appear (wdtd -b $backend failed)"; exit 1; }
exec /data/hw/honestwd -m "$mode" -T 3000 -p 100 -r 3 -w "$window" -j /data/honestwd -x /tmp/hw/hwtask \
    ctrl:300:100 sensor:500:50 comms:1000:10
