# bench-20261215T143716Z — QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU), emulated Intel 6300ESB

LIVE run, driven by `host/bench/bench.py`, binaries in `evidence/target/build-2`. Config: hardware timeout 2998 ms, supervisor period 100 ms, tasks ctrl 300 ms@100 Hz, sensor 500 ms@50 Hz, comms 1000 ms@10 Hz, max 3 restarts. **Crash-loop window was 3 s for this bench** (so repeated single faults 3.5 s apart do not add up to a crash-loop); the product default (used in the film) is 60 s.

| Fault | N | Detection p50 / p95 / max | Healthy again p50 | Outcome |
|---|---|---|---|---|
| Deadlock in ctrl main loop (heartbeat thread alive) | 20 | 318 / 330 / 369 ms | 336 ms | 20/20 restarted |
| Infinite loop in ctrl main loop (FIFO 20) | 10 | 317 / 320 / 321 ms | 335 ms | 10/10 restarted |
| Crash (SIGSEGV) | 20 | 119 / 165 / 203 ms | 230 ms | 20/20 restarted |
| Same deadlock, NAIVE mode (timer kicks) | 1 × 30 s | never | — | ctrl stalled 30.2 s; the watchdog kept being fed every 100 ms throughout the hang; no reset (414 kicks since arming) |

| Unrecoverable fault | N | Fault → QEMU WATCHDOG event p50 (max) | RESET → supervisor re-armed p50 (max) | Boot cause reported |
|---|---|---|---|---|
| Crash-loop → escalate → kicks withheld | 5 | 4.12 s (4.21) | 1.19 s (1.58) | `WATCHDOG: ctrl: 3 restarts in 3s, still dying` 5/5 |
| Top-priority runaway (FIFO ≤253) on 1 vCPU | 5 | 3.12 s (3.13) | 1.22 s (1.75) | `WATCHDOG: no last words (supervisor could not run)` 5/5 |
| Supervisor killed (SIGKILL) | 5 | 3.12 s (3.13) | 1.20 s (1.29) | same, 5/5 |

Clocks: detection/recovery are differences of two honestwd log stamps (same process, CLOCK_MONOTONIC). Reset/service use the host monotonic clock (QMP event arrival and serial-console line arrival). Target and host clocks are never mixed. Files: `runs.csv` (every run), `console.jsonl` (every serial line, host-stamped), `qmp.jsonl` (QEMU events), `env.json`, `summary.json`, `charts/`. Notes for readers of the raw files (added after review, data unchanged):
- `runs.csv` column `kicks_during` is mislabelled: it holds the supervisor's total `kicks_sent` since arming (~41.7 s before it was read), not the kicks during the 30 s hang. The bench script is fixed for future runs.
- `qmp.jsonl` holds 18 `WATCHDOG` events: the 15 measured reset runs plus 3 configuration resets the bench itself performed (switching mode and crash-loop window). All 18 boots reported the correct cause.
- Fault → WATCHDOG times are measured from the host issuing the fault command over ssh, so they include the ssh round-trip.
- The IB700 backend compiles but was not run on the target.
- All five binaries rebuild byte-identical (SHA256) from the source in this repository (verified 2026-12-15).

Limitation: QEMU/KVM timing on an x86_64 Linux host is functional evidence, not a silicon latency claim. The final "restore default window" reset in the script did not take effect (ssh raced the reboot); restored manually after.
