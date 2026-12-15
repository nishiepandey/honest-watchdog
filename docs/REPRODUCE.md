# Reproduce Honest Watchdog from scratch

Everything below was run on an x86_64 Linux host with KVM. You need your own licensed **QNX SDP 8.0** (free non-commercial licence via QNX Everywhere) and `qemu-system-x86_64` (tested with QEMU 10.2). Nothing from the SDK is in this repository.

## 0. Host unit tests (no QNX needed)
```bash
make test        # PASS: 67 checks, 0 failures
```

## 1. Toolchain
```bash
source ~/qnx800/qnxsdp-env.sh      # your SDP install
qcc -V 2>&1 | grep gcc_ntox86_64   # the variant used here
make target                        # builds out/x86_64/* and prints SHA-256 sums
```

## 2. Target image (mkqnximage, QEMU x86_64, 1 vCPU)
```bash
tools/qnx/make_image.sh ~/qnxvm/honest-watchdog
```
This copies `target/image/post_start.custom` into the image's `local/snippets/` so that, at the end of every boot, `/data/hw/autostart.sh` runs if it has been deployed (persistent `/data` partition).

## 3. Boot with an emulated hardware watchdog
```bash
tools/qnx/run_qemu.sh ~/qnxvm/honest-watchdog          # Intel 6300ESB (PCI)
WDT=ib700 tools/qnx/run_qemu.sh ~/qnxvm/honest-watchdog # or the ISA IB700
```
QEMU options added to mkqnximage's own: `-smp 1 -device i6300esb -action watchdog=reset`, user-mode NAT with ssh on `localhost:11022`, serial console in `<vm>/output/qemu.out`, QMP events on `<vm>/output/qmp.sock`.

## 4. Deploy and start
```bash
tools/qnx/deploy.sh honest esb       # mode: honest|naive|off, backend: esb|ib700
tools/qnx/tssh.sh 'nohup /data/hw/autostart.sh > /dev/null 2>&1 &'   # or reboot the VM
tools/qnx/tssh.sh /data/hw/wdtop -1
```

## 5. Faults
```bash
tools/qnx/tssh.sh /data/hw/hwfault hang ctrl        # deadlock; heartbeat stays alive -> restart
tools/qnx/tssh.sh /data/hw/hwfault crash ctrl       # SIGSEGV -> restart
tools/qnx/tssh.sh /data/hw/hwfault spin ctrl        # infinite loop at FIFO 20 -> preempted, restart
tools/qnx/tssh.sh /data/hw/hwfault crashloop ctrl   # -> escalate -> hardware reset
tools/qnx/tssh.sh /data/hw/hwfault killsup          # -> hardware reset
tools/qnx/tssh.sh /data/hw/hwfault runaway &        # highest-FIFO spin on 1 vCPU -> hardware reset
tools/qnx/tssh.sh /data/hw/hwfault clear            # remove crash-loop flags
```
After a watchdog reset, watch `<vm>/output/qemu.out` for `BOOT previous reset: WATCHDOG: ...`.

## 6. Dashboard and bench
```bash
python3 host/dash/hwdash.py --live            # http://127.0.0.1:8765
python3 host/bench/bench.py                   # writes evidence/bench/<run_id>/
python3 host/bench/charts.py evidence/bench/<run_id>
```

## Reset to a clean state
```bash
tools/qnx/tssh.sh 'echo off > /data/hw/mode; /data/hw/hwfault clear'
# the armed watchdog cannot be stopped: let it reset the VM, or
tools/qnx/run_qemu.sh ~/qnxvm/honest-watchdog stop && tools/qnx/run_qemu.sh ~/qnxvm/honest-watchdog
```

## Troubleshooting
- `esb: no 8086:25ab on the PCI bus` → QEMU was started without `-device i6300esb`.
- `ThreadCtl(_NTO_TCTL_IO)` / `mmap_device_memory` EPERM → run `wdtd` as root (I/O + physical-memory abilities).
- The VM resets in a loop → set mode `off` (above); if you cannot get a shell in time, boot once with `WDT=none` (wdtd then fails to find the chip and autostart gives up), then `echo off > /data/hw/mode`.
- ssh refused on :11022 → another QEMU holds the port; `tools/qnx/run_qemu.sh <vm> stop`.
