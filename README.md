# Honest Watchdog

[![host checks](https://github.com/nishiepandey/honest-watchdog/actions/workflows/host-checks.yml/badge.svg)](https://github.com/nishiepandey/honest-watchdog/actions/workflows/host-checks.yml) ![QNX SDP 8.0](https://img.shields.io/badge/QNX%20SDP-8.0-0f9d6b) ![target](https://img.shields.io/badge/target-QEMU%20x86__64-555) ![license](https://img.shields.io/badge/license-Apache--2.0-blue)

**Only real progress feeds the dog.** A QNX 8.0 hardware-watchdog driver and supervisor that kicks the watchdog only when every critical process proves it is making progress, so a hung controller really gets reset instead of being reported healthy.

![Live capture on QNX 8.0 (QEMU): after a crash-loop the emulated Intel 6300ESB reset the machine, and the new boot reports why](docs/codelab/img/05-new-boot-previous-reset-watchdog-last-words.jpg)

**[Codelab](https://nishiepandey.github.io/honest-watchdog/docs/codelab/)** · **[Architecture](docs/ARCHITECTURE.md)** · **[Why it matters](docs/IMPACT.md)** · **[Reproduce](docs/REPRODUCE.md)** · **[Evidence](evidence/bench/bench-20261215T143716Z/README.md)**

Category: **Robotics & Medical** (reliability layer for real-time controllers: hardware watchdog driver + progress-gated supervisor). Built for **QNX SDP 8.0**, target **QEMU x86_64** (KVM, 1 vCPU) with QEMU's emulated **Intel 6300ESB** PCI watchdog (alternative backend: iBASE IB700 ISA, `wdtd -b ib700`; all measured runs use the 6300ESB). Toolchain: `qcc -Vgcc_ntox86_64`.

## Try it in two minutes (no QNX licence needed)

```bash
git clone https://github.com/nishiepandey/honest-watchdog.git && cd honest-watchdog
make test                                                                   # PASS: 67 checks, 0 failures
python3 host/dash/hwdash.py --replay evidence/runs/film-CAP-04-20261215T145635Z  # open http://127.0.0.1:8765
```
The replay is a recorded live run on QNX 8.0: kicks withheld → QEMU `WATCHDOG` event → new boot → "Previous reset: WATCHDOG: ctrl: 3 restarts in 60s, still dying". The page is labelled REPLAY. To build and run it on QNX yourself, see [Build and run](#build-and-run-needs-your-own-licensed-qnx-sdp-80).

## Results

**Measured** on QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU), emulated Intel 6300ESB, run [`bench-20261215T143716Z`](evidence/bench/bench-20261215T143716Z/README.md), 66 injected faults:

| Fault | Runs | Result |
|---|---|---|
| Deadlock in `ctrl` (heartbeat still "alive") | 20 | detected p50 318 / p95 330 / max 369 ms, healthy again p50 336 ms, 20/20 restarted |
| Endless loop in `ctrl` at its own priority | 10 | detected p50 317 ms, 10/10 restarted |
| Crash (`SIGSEGV`) | 20 | detected p50 119 ms (max 203), healthy again p50 230 ms, 20/20 restarted |
| Same deadlock, **naive** timer kicks | 1 × 30 s | never detected; the watchdog kept being fed every 100 ms throughout the 30 s hang; no reset |
| Crash loop → escalate | 5 | fault → QEMU `WATCHDOG` event p50 4.12 s |
| Top-priority runaway (FIFO ≤ 253), 1 vCPU | 5 | fault → `WATCHDOG` event p50 3.12 s |
| Supervisor killed | 5 | fault → `WATCHDOG` event p50 3.12 s |

After each reset the supervisor was re-armed ≈1.2 s (p50) after QEMU's `RESET` event, and the boot cause was reported correctly in 15/15 measured resets (`qmp.jsonl` holds 18 `WATCHDOG` events: the 15 measured runs plus 3 configuration resets the bench itself performed when it switched mode and window). Detection uses the target clock; reset times use the host clock (QMP) and are measured from the host issuing the fault command, so they include the ssh round-trip. All five benched binaries rebuild byte-identical (SHA256) from the source in this repository (verified 2026-12-15). The bench used a **3 s crash-loop window** (default 60 s) so that separate single faults would not add up. QEMU/KVM timings: functional evidence, not silicon latency.

## The problem

A watchdog timer is the last line of defence in robots, medical devices and controllers: if software stops, the hardware resets the machine. Most watchdogs are fed by something that only proves *a thread is scheduled*: a timer, an ISR, a heartbeat thread. When the real work deadlocks while that thread keeps running, the system is hung but the watchdog is satisfied. See [docs/IMPACT.md](docs/IMPACT.md) for sources.

## What it does

| Fault (injected for real) | Naive watchdog (kick on a timer) | Honest Watchdog |
|---|---|---|
| Controller main loop deadlocks, heartbeat thread still "alive" | keeps kicking: hung forever | detects no progress within the deadline, restarts the task |
| Controller main loop spins forever (at its own priority) | keeps kicking | supervisor (higher priority) preempts, detects, restarts |
| Task crashes | keeps kicking | disconnect pulse → restart |
| Task crash-loops | keeps kicking | stops after N restarts, records *last words*, withholds kicks → **hardware reset** |
| Highest-priority runaway starves the (single) CPU | kicker starves → reset | supervisor starves → **hardware reset** |
| Kicker / supervisor killed | kicks stop → reset | driver refuses all other kickers → **hardware reset** |
| After any watchdog reset | (no record kept) | driver reads the chip's timeout flag: `previous reset: WATCHDOG: <last words>` |

## How it works (QNX)

![Processes and IPC: wdtd owns the 6300ESB through /dev/wdt0, honestwd decides every kick, tasks report progress by pulses](docs/diagrams/architecture.png)

- `target/wdt/wdtd.c` — the driver: finds 8086:25ab through `pci-server` (`pci_device_find`/`pci_device_attach`/`pci_device_read_ba`), maps BAR0 with `mmap_device_memory`, speaks the 6300ESB protocol (unlock 0x80/0x86, preload timers, reload, lock+enable, timeout flag), exposes `/dev/wdt0` as a resource manager (`DCMD_HW_WDT_START/KICK/STATUS`). Only the opener that armed it may kick; there is no stop.
- `target/supervisor/honestwd.c` — the supervisor: spawns the tasks, accepts `REGISTER` only from the pid it spawned, counts `PROGRESS` pulses (must advance), ignores `ALIVE` for health, handles `_PULSE_CODE_DISCONNECT`, restarts with bounded grace, escalates on crash-loops, writes last words to `/data/honestwd/lastwords` before withholding kicks.
- `core/hw_policy.c` — the pure decision core, unit-tested on the host (`make test`).
- `include/hw_client.h` — the client API: `hw_client_register()`, `hw_client_progress()`, `hw_client_alive()`.
- `target/demo/hwtask.c` — demo workload (SIMULATED work, real IPC) with real fault hooks (ABBA deadlock, infinite loop, SIGSEGV, crash-loop).
- `target/tools/hwfault.c`, `target/tools/wdtop.c` — fault injector and live viewer.
- `host/dash/` — host dashboard (LIVE / STALE / REPLAY), `host/bench/` — measurement harness.

Architecture and diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Codelab: [docs/codelab/index.md](docs/codelab/index.md).

## Supervise your own process (three calls)

```c
#include "hw_client.h"   /* include/hw_client.h, header-only */

int coid = hw_client_register("ctrl", 300);   /* name and progress deadline (ms); honestwd must have spawned you */
for (;;) {
    do_one_control_cycle();
    hw_client_progress(coid, ++cycles);       /* real work done: the counter must advance */
}
/* optional: hw_client_alive(coid, ++beat) from a heartbeat thread; shown, never trusted */
```
`honestwd` spawns the task binary given with `-x` once per `name:deadline_ms:hz` entry on its command line (see `target/image/autostart.sh`), passing `-n name -d deadline_ms -z hz`; only the process it spawned may register under that name.

## Build and run (needs your own licensed QNX SDP 8.0)

```bash
git clone https://github.com/nishiepandey/honest-watchdog.git && cd honest-watchdog
make test                                   # host unit tests of the decision core
source tools/qnx/qnxenv.sh                   # or: source ~/qnx800/qnxsdp-env.sh
make target                                 # out/x86_64/{wdtd,honestwd,hwtask,hwfault,wdtop}
tools/qnx/make_image.sh ~/qnxvm/honest-watchdog  # mkqnximage QEMU x86_64 image + autostart hook
tools/qnx/run_qemu.sh ~/qnxvm/honest-watchdog     # boots with -device i6300esb -action watchdog=reset
tools/qnx/deploy.sh honest esb              # copies binaries to /data/hw on the target
tools/qnx/tssh.sh 'nohup /data/hw/autostart.sh > /dev/null 2>&1 &'   # or reboot: autostart runs from post_start
tools/qnx/tssh.sh /data/hw/wdtop -1         # live view
tools/qnx/tssh.sh /data/hw/hwfault hang ctrl
```

Full reproduction guide: [docs/REPRODUCE.md](docs/REPRODUCE.md).

## Where it ran and what it shows

- Everything ran on **QNX 8.0 on QEMU x86_64**; the watchdog is QEMU's **emulated** Intel 6300ESB, whose timeout really resets the virtual machine. Timings are QEMU/KVM timings on an x86_64 Linux host.
- The supervised tasks are demo workloads; the faults are injected on purpose.
- The runaway fault starves a **single vCPU**; on a multi-core target a supervisor on another core is expected to keep running (the measured runs use 1 vCPU); it still withholds kicks on the crash-loop and supervisor-death faults.
- The watchdog guards the system from the moment `honestwd` arms it (end of boot).
- Category fit: Robotics & Medical — the last line of reliability for real-time robot and medical-device controllers. The driver is written against QNX 8.0's PCI server API (libpci) and the resource-manager framework, compiled with the SDP's `qcc`.
- Measured runs use the 6300ESB backend; the IB700 backend is compiled and selectable with `wdtd -b ib700`.

## License

Apache-2.0 (see [LICENSE](LICENSE)). No QNX SDK files, images or licence keys are included.
