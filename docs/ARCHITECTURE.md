# Honest Watchdog: architecture (as built)

Honest Watchdog is a board-support driver: a hardware watchdog driver plus resource manager built on QNX 8.0's PCI server API (libpci) and resource-manager framework, together with a supervisor that feeds the watchdog only for proven progress.

This document describes the code in this repository: `include/honestwd.h`, `core/hw_policy.{h,c}`, `target/wdt/wdtd.c`, `target/supervisor/honestwd.c`, `target/demo/hwtask.c`, `target/tools/{hwfault,wdtop}.c`, `target/image/*` and `tools/qnx/*.sh`. Some numbers are derived from parameters in the code and are marked *computed*; they are not measurements. Measured results belong in `evidence/` and are labelled there (QNX-on-QEMU, host Linux or REPLAY). Unless a statement is marked **observed** (QNX 8.0 on QEMU x86_64, KVM, 1 vCPU; see §9), QNX behaviour cited here comes from the QNX SDP 8.0 documentation.

![Processes and IPC](diagrams/architecture.svg)

![Escalation ladder](diagrams/escalation-ladder.svg)

PNG renders (1600×900): [architecture.png](diagrams/architecture.png), [escalation-ladder.png](diagrams/escalation-ladder.png).

## 1. Processes and priorities

The target is QNX 8.0 on QEMU x86_64, built with `mkqnximage --cpu=1` and booted by `tools/qnx/run_qemu.sh` with `-smp 1`, `-device i6300esb` and `-action watchdog=reset`. Every component below is a separate user process.

| Process | Source | Role | Scheduling |
|---|---|---|---|
| `wdtd` | `target/wdt/wdtd.c` | Hardware watchdog driver and resource manager for `/dev/wdt0`. Gets I/O privilege with `ThreadCtl(_NTO_TCTL_IO)`. Runs one dispatch thread. | It sets SCHED_FIFO 63 at start. A receiving thread runs at the priority of the message it is handling ("The thread's effective priority might change when it receives a message", `MsgReceive()` docs). **Observed** in `pidin`: it idles at **50f**, the priority of the last request it handled (a KICK from `honestwd`). Each devctl runs at its sender's priority. |
| `honestwd` | `target/supervisor/honestwd.c` + `core/hw_policy.c` | Supervisor. Owns `/dev/wdt0`, spawns and restarts tasks, and decides every tick whether to kick. Runs one `MsgReceive` loop. | It sets SCHED_FIFO 50. **Observed** in `pidin`: it idles at **20f**, because the last thing it received was usually a task pulse at 20. **While it handles a TICK it runs at 50**: the TICK timer pulse has an explicit priority of 50, so the kick decision is made at 50. Task pulses are sent at the sender's priority (20) and handled at 20. |
| `hwtask` ×3 | `target/demo/hwtask.c` | Simulated workload. `ctrl` has a 300 ms deadline at 100 Hz, `sensor` 500 ms at 50 Hz, `comms` 1000 ms at 10 Hz. | SCHED_FIFO **20** for all three threads (main loop, heartbeat, logger). The process lowers itself to 20 *before* it creates the heartbeat and logger threads. |
| `hwfault` | `target/tools/hwfault.c` | Fault injector. Each injection is first stamped into the supervisor log with `MARK`. | Default priority. `runaway` tries SCHED_FIFO 253, then each lower level down to 61, reads back what it got, and prints it. QNX 8.0 reserves 255 for inter-processor interrupts and, by default, 254 for the clock IST (QNX 8.0 migration guide). |
| `wdtop` | `target/tools/wdtop.c` | Live view, or JSON lines with `-j`. | Default priority |

`honestwd` accepts `-p` between 10 and 999 ms and requires the hardware timeout to be at least three periods. `-r` is clamped to 8, the size of the restart ring.

Boot order, from `target/image/post_start.custom` → `/data/hw/autostart.sh`. All output of the stack goes to the serial console, `/dev/ser1` (or `/dev/console` if there is no ser1). On the host, `run_qemu.sh` appends the serial console to `output/qemu.out`, so the log survives watchdog resets.

1. Exit if `/dev/wdt0` already exists, so the stack is never started twice.
2. Export `PCI_HW_MODULE` if it is unset, using the first of `/lib/dll/pci/pci_hw-Intel_x86.so` or `/proc/boot/pci_hw-Intel_x86.so` that exists. libpci needs this variable.
3. Read `mode` (`honest|naive|off`) and `backend` (`esb|ib700`) from `/data/hw`. Clear the crash-loop flags and copy `hwtask` to `/tmp/hw`.
4. Start `wdtd -b <backend> &` and wait up to 5 s for `/dev/wdt0`. If it does not appear, start `wdtd -b ib700` instead.
5. `exec honestwd -m <mode> -T 3000 -p 100 -r 3 -j /data/honestwd -x /tmp/hw/hwtask ctrl:300:100 sensor:500:50 comms:1000:10`.

## 2. IPC

### `/dev/wdt0`: resource manager, devctl only (`include/honestwd.h`)

| Command | Data | Behaviour |
|---|---|---|
| `DCMD_HW_WDT_START` | in: `uint32_t` timeout in ms | Checks run in this order:<br>1. Already armed: `EBUSY`.<br>2. Opened without write access: `EPERM`.<br>3. Message too short: `EBADMSG`.<br>4. Timeout outside 500–60 000 ms: `EINVAL`.<br><br>It then programs and arms the hardware and **verifies the arm**. On the 6300ESB it reads the lock register back and requires ENABLE and LOCK to be set. If the hardware does not confirm, START returns `EIO` and the device stays unarmed. On success, the **OCB** (open file handle) that sent START becomes the only owner, and `owner_pid` is recorded from `ctp->info.pid`. |
| `DCMD_HW_WDT_KICK` | none | Reloads the timer. Returns `EPERM`, and increments `rejected`, unless the device is armed and the request comes from the owner's OCB. |
| `DCMD_HW_WDT_STATUS` | out: `hw_wdt_status_t` | Returns backend, armed, effective timeout, boot cause, owner pid, kicks, rejected, the last-kick and current `CLOCK_MONOTONIC` times, and the PCI BDF. |

- **No STOP.** There is no command to disarm.
- **Owner gone.** When the owner's OCB closes (`io_close_ocb`), `wdtd` clears the owner and logs `owner closed /dev/wdt0 while ARMED`. From then on nobody can kick, and START returns `EBUSY`. The hardware resets the machine within the timeout.
- **The open is not inherited.** `honestwd` opens `/dev/wdt0` with `O_RDWR | O_CLOEXEC`. Spawned tasks therefore do not inherit a duplicate of the owner's OCB. Without this, a task could kick, and the OCB would outlive a killed supervisor.
- **Already locked at probe.** This can only happen if `wdtd` restarted within one boot. `wdtd` then reports `armed` with no owner and refuses new owners.

### `honestwd` channel (`name_attach(NULL, "honestwd", 0)`)

According to the QNX docs, `name_attach` creates the channel with the `_NTO_CHF_DISCONNECT`, `_NTO_CHF_COID_DISCONNECT` and `_NTO_CHF_UNBLOCK` flags. Tasks, `hwfault` and `wdtop` connect with `name_open("honestwd")`. Receive IDs are held as `rcvid_t`.

| Kind | Code / type | Sender | Handling |
|---|---|---|---|
| message | `HW_MSG_REGISTER` (0x4877) | task | Rejected with `EPERM` unless the name is a configured task **and** the sender's pid equals the pid that `honestwd` spawned for it. On success, binds the connection's `scoid` to the task, returns the task to STARTING and replies with the task index. |
| message | `HW_MSG_STATUS` | wdtop, hwfault | Replies with `hw_status_reply_t`: mode, escalation state, kick counters, previous-reset text, `/dev/wdt0` status and per-task state. |
| message | `HW_MSG_MARK` | hwfault | Logs `MARK <text>` on the target clock, for measuring detection latency. |
| message | `_IO_CONNECT` | `name_open` | Replies EOK. Any other `_IO_*` message gets `ENOSYS`. |
| pulse | `HW_PULSE_PROGRESS` (value = counter) | task main loop | Counted only if it arrives on the task's registered `scoid` **and** the counter advances. The comparison is wrap-safe, `(int32_t)(new - old) > 0`, so replayed or frozen values are rejected. |
| pulse | `HW_PULSE_ALIVE` (value = seq) | task heartbeat thread, every 50 ms | Stored for display. **Never counts as health.** |
| pulse | `HW_PULSE_TICK`, priority 50 | own `timer_create` timer, every `-p` ms (100) | Each tick: `waitpid(WNOHANG)` reaping, then `hw_policy_tick`, then the resulting actions, then KICK or no KICK. |
| pulse | `_PULSE_CODE_DISCONNECT` | kernel | If the `scoid` belongs to a task, marks it DEAD. Then detaches the `scoid`. |
| pulse | `_PULSE_CODE_COIDDEATH` | kernel | `wdtd` died. Logs `WDT driver connection lost … hardware reset imminent`, stops trying to kick, and the hardware then resets. |

## 3. Hardware protocol

### Intel 6300ESB, PCI 8086:25ab (default backend)

`wdtd` finds the chip with `pci_device_find` and attaches with `pci_device_attach(..., pci_attachFlags_OWNER)`. It uses the first memory BAR, enables memory decode if it is off, and maps the BAR with `mmap_device_memory(PROT_NOCACHE)`. pci-server stays the owner of the device.

The two watchdog configuration registers are written with **explicit-width configuration cycles** of PCI configuration mechanism #1. `wdtd` maps I/O ports `0xCF8`/`0xCFC` and uses its own `cfg_out16` / `cfg_out8` / `cfg_in8`, because QEMU's model acts on `0x60` only for a 2-byte config write and on `0x68` only for a 1-byte config write.

**Observed defect (fixed):** In the first target run, the lock register was written with `pci_device_cfg_wr8()`. It read back `0x03`, but the timer was never armed. No QEMU `WATCHDOG` event occurred in the 40 s after the supervisor was killed. The read-back had come from generic config storage, not from the device model. The explicit 1-byte cycle fixed it, and the watchdog then reset the VM (§9; `evidence/target/first-run/README.md`). A 1-byte read of `0x68` returns the model's real enable and lock state, so the post-arm check now means something.

| Register | Where | Use in `wdtd` |
|---|---|---|
| CONFIG `0x60` (16-bit) | PCI config, 16-bit CF8/CFC cycle | Written as `0x0003`: bit 5 = 0 enables the reset output, bit 2 = 0 selects the ~1 kHz prescale, and bits 1:0 = 11 mean no stage-1 interrupt is used. |
| LOCK `0x68` (8-bit) | PCI config, 8-bit CF8/CFC cycle | Written as `0x00` at probe. At START it is written as `ENABLE (bit 1) \| LOCK (bit 0)` and read back with a 1-byte cycle. START fails (`EIO`) unless both bits are set. Once locked, ENABLE cannot be cleared until reset. |
| TIMER1 `0x00` / TIMER2 `0x04` (32-bit) | MMIO | 20-bit preload for each of the two stages. |
| RELOAD `0x0C` (16-bit) | MMIO | Bit 8 is the kick (reload). Bit 9 is the "previous timeout" flag: it reads 1 after a watchdog reset, and writing 1 clears it. |

- **Unlock.** Before every MMIO write, `wdtd` writes `0x80` and then `0x86` to `0x0C`.
- **Timing.** One count is 2^15 × 30 ns = 983 040 ns. The two stages run back to back, so the total timeout is 2 × preload counts and `preload = ms·10^6 / (2·983 040)`, clamped to 1…0xFFFFF.
  - *Computed:* the default `-T 3000` gives a preload of 1525 and an effective timeout of 2998 ms, which STATUS reports.
- **Boot cause.** At probe, `wdtd` reads RELOAD bit 9, sets `boot_cause = WATCHDOG` or `NORMAL`, and clears the flag by writing `0x0300`.
- **Cross-check.** Register offsets, the unlock sequence, the tick math (`<<15`, 30 ns), the flag at bit 9 and the lock semantics match QEMU's device model, `hw/watchdog/wdt_i6300esb.c` (master, read 15 Dec 2026). That model:
  - keeps the previous-reboot flag across the reset it causes;
  - returns `0x1200` from `0x0C` when the flag is set;
  - does not implement the stage-1 interrupt.

  We have **not** checked the register layout against the Intel datasheet itself.

### IB700 (fallback, `wdtd -b ib700`)

*This code path is compiled but has **not been run on the target**. Every target result in this document uses the 6300ESB.*

- **Protocol.** Writing code *n* to port `0x443` starts or kicks the timer with a timeout of (30 − 2n) s. Writing to `0x441` stops it. `wdtd` writes `0x441` only once, at probe.
- **Cross-check.** The time map in QEMU's `wdt_ib700.c` matches. *Computed:* `-T 3000` rounds up to 4000 ms.
- **Limits.** The IB700 has **no boot-cause flag** (`boot_cause = UNKNOWN`) and **no hardware lock**. Its ports are write-only, so START cannot read back and verify the arm on this backend.

## 4. Policy: the escalation ladder (`core/hw_policy.c`)

`hw_policy.c` is pure C with an injected clock and no OS calls. The same file is compiled into three places:

- `honestwd`
- `wdtop`, for the state names
- the host unit tests (`tests/test_policy.c`, run with `make test`)

```mermaid
stateDiagram-v2
    [*] --> STARTING: spawned, 2 s grace
    STARTING --> HEALTHY: advancing PROGRESS
    HEALTHY --> HEALTHY: advancing PROGRESS
    HEALTHY --> STALLED: no advance for longer than deadline
    HEALTHY --> DEAD: DISCONNECT pulse / child exit
    STARTING --> DEAD: DISCONNECT pulse / child exit
    STARTING --> STALLED: grace expired
    STALLED --> RESTARTING: fewer than 3 restarts in 60 s, SIGKILL + spawn
    DEAD --> RESTARTING: fewer than 3 restarts in 60 s, spawn
    RESTARTING --> STARTING: REGISTER, pid matches
    RESTARTING --> STALLED: grace expired
    STALLED --> FAILED: 4th failure within 60 s, ESCALATE
    DEAD --> FAILED: 4th failure within 60 s, ESCALATE
    FAILED --> [*]: kicks withheld until hardware reset
```

**Kick rule (honest mode).**

- Kick while the supervisor has not escalated this boot **and** every task is HEALTHY, STARTING or RESTARTING.
- If a task is STALLED or DEAD and every action on this tick is a RESTART, the kick is still allowed, so the bounded ladder can continue.
- A restart is bounded by the 2 s grace period. If the task does not re-register and make progress in time, it is STALLED again.

**Crash-loop.**

- With the default `-r 3`, a task gets **3 restarts within 60 s, and the 4th failure escalates**. The last 8 restart times are kept in a ring, and `-r` is clamped to 8.
- On escalation the task becomes FAILED. `honestwd` logs `ESCALATE <reason>` and writes the reason to `/data/honestwd/lastwords` (`O_TRUNC` + `fsync`). It then logs `WITHHOLD` and never kicks again during this boot.

*Computed* latencies (from the configured parameters; measured values in §9):

- A stall is detected on the first tick after the deadline, so within deadline + 100 ms (≤ 400 ms for `ctrl`), plus scheduling delay. Measured for `ctrl`: p50 318 ms, max 369 ms (§9).
- After the last kick, the hardware resets within the effective timeout (≤ 2998 ms with the 6300ESB).

### Honest vs naive

`-m naive` reproduces the timer-kick pattern.

- The same policy still computes task states, so `wdtop` shows a hung task as STALLED.
- It takes **no** action, never escalates, and kicks on every tick.
- `tests/test_policy.c` (`naive_mode_is_fooled`) checks that it sends 600 kicks during a 60 s hang.

## 5. Single owner, no way out

- **Software (`wdtd`).** The owner is one OCB, opened with write access. The open is close-on-exec, so it is never shared with children. A KICK from anyone else gets `EPERM`, a second START gets `EBUSY`, and there is no STOP command. Once the owner is gone, nothing can kick.
- **Hardware (6300ESB).** The LOCK bit stops ENABLE from being cleared until reset. Before reporting ARMED, START reads the lock register back with a 1-byte configuration cycle.
- **Caveat.** The lock blocks *disabling*, not *reloading*. A root process with I/O privilege could map BAR0 and kick the chip directly, bypassing `wdtd`. On the IB700 it could also write the stop port. Single ownership is enforced for everything that goes through `/dev/wdt0`, not against a malicious root process.

## 6. Boot cause and last words

1. On escalation, `honestwd` writes a single line to `/data/honestwd/lastwords`. The directory is set with `-j`, and `/data` is the image's persistent partition. The line is the escalation reason, which names the task, how many restarts it had, and whether it was dying or stalling.
2. On the next boot, `wdtd` reads the chip's previous-timeout flag (6300ESB only).
3. `honestwd` then reads that flag through STATUS, reads and deletes `lastwords`, and logs one of the following. `wdtop` shows the same text.
   - after an escalation: `BOOT previous reset: WATCHDOG: <last words>`
   - after a runaway or a killed supervisor: `WATCHDOG: no last words (supervisor could not run)`
   - after a normal start: `normal power-on`, plus any stale note found in the journal
   - on the IB700: `unknown (no chip flag)`

## 7. Failure → detection → action → observable

| Fault (`hwfault …`) | Detection | Action (honest mode) | Observable |
|---|---|---|---|
| `hang <task>`: a real ABBA deadlock between the main loop and the logger thread; the heartbeat keeps sending ALIVE | No advancing PROGRESS for longer than the deadline, checked each 100 ms tick | SIGKILL, reap, respawn. The new process must REGISTER (pid-checked) and make progress within 2 s. | `MARK FAULT hang`, then `DETECT <task>: … made no progress`, `RESTART`, `REGISTER`, `HEALTHY`. `wdtop` shows the restart count. In **naive** mode the task shows STALLED, kicks continue and nothing resets. |
| `crash <task>`: a real SIGSEGV | `_PULSE_CODE_DISCONNECT` and/or `waitpid` → DEAD | Respawn | `EXIT <task> … signal 11`, `DISCONNECT`, `DETECT … died`, `RESTART` |
| `crashloop <task>`: the task crashes 150 ms after every start | 3 restarts within 60 s; the 4th failure escalates | FAILED → ESCALATE → last words → kicks withheld | `ESCALATE <task>: 3 restarts in 60s, still dying`, then `WITHHOLD … hardware reset in <= 2998 ms`. The VM resets, and the serial console (`output/qemu.out`) shows the reboot. The next boot logs `previous reset: WATCHDOG: <reason>`. **Observed:** `ctrl: 3 restarts in 60s, still dying` (§9). |
| `runaway`: a busy loop at the highest SCHED_FIFO priority an ordinary thread may take (≤ 253; it prints the value, but the bench did not capture it) | Nothing at a lower priority runs on the single vCPU, including the supervisor and `wdtop` | None possible; kicks stop because nothing can run | `runaway: spinning at SCHED_FIFO <n>`, then a VM reset, then `WATCHDOG: no last words (supervisor could not run)`. This works only with **1 vCPU**; on SMP the supervisor would run on another CPU. |
| `killsup`: SIGKILL to `honestwd` | `wdtd` sees the owner's OCB close (no child holds a copy, because of `O_CLOEXEC`) | None possible; nobody can kick or re-arm | `wdtd` logs `owner closed /dev/wdt0 while ARMED`, `wdtop` shows `STALE`, the VM resets, and the next boot logs `no last words`. **Observed**, including a QMP `WATCHDOG action=reset` about 3 s after the kill (§9). |
| A task fails to register in time (spawn failure or slow start) | STARTING or RESTARTING lasts longer than the 2 s grace | Restart, then escalate on the 4th failure within 60 s | `DETECT … missed start grace` or `ESCALATE … never recovered` |
| `wdtd` dies (derived from the code; not an `hwfault` mode) | `_PULSE_CODE_COIDDEATH` on the supervisor's channel | None possible | `WDT driver connection lost … hardware reset imminent`, then a hardware reset |

## 8. Limitations (stated plainly)

- **Boot is not guarded.** The hardware is armed only when `honestwd` sends START, at the end of `post_start` and after `/dev/wdt0` appears. A hang in the IFS, early startup or `autostart.sh` before that point is not covered. Production systems arm the watchdog in firmware or the IPL.
- **Emulated hardware.** The 6300ESB here is QEMU's device model. Its timer runs on QEMU's virtual clock inside a host process, and the "reset line" is QEMU's `watchdog=reset` action, so its timing does not represent silicon. Ganssle notes that a great watchdog is independent of the CPU it guards; an emulated one is not. Results are labelled QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU).
- **1-vCPU assumption.** The `runaway` fault relies on a single vCPU. The `killsup` fault does not.
- **Driver APIs.** This is a board-support driver: a hardware watchdog driver plus resource manager, built on QNX 8.0's PCI server API (libpci) and the resource-manager framework.
  - The QNX Everywhere *Driver Development Kit (DDK) Developer's Guide* has sections for CAN, character I/O/UART, HID, I2C, network, SPI and touch drivers (table of contents read 15 Dec 2026, https://www.qnx.com/developers/docs/qnxeverywhere/com.qnx.doc.ddk/topic/about.html).
  - A PCI watchdog fits none of these, so `wdtd` is written directly against the PCI server API (https://www.qnx.com/developers/docs/8.0/com.qnx.doc.pci_server/topic/overview.html) and the resource-manager library.
- **The trust boundary is the process.** Any thread in a registered process could send PROGRESS. The guarantee is only as good as where the application increments its counter. In `hwtask` that happens in the main loop, after each work step.
- **No last words after runaway or killsup.** The supervisor cannot run, so only the chip flag records what happened.
- **IB700.** It has no boot-cause flag and no hardware lock, and it has not been run on the target.
- **Known small gaps (no code change before the deadline).**
  - STATUS copies the reply without checking the client's reply-buffer size.
  - `kicks_sent` counts a kick even when the devctl KICK fails.
  - `/dev/wdt0` is `0600` root, so any root process could arm it before `honestwd` does. A security policy (secpol) restricting who may open it is the next step.
- **Fail-safe, not fail-operational.** If `honestwd` dies, the machine resets by design. The supervisor itself is not restarted.
- **x86-specific configuration access.** The CF8/CFC cycles are PCI configuration mechanism #1, which exists on x86 only. Porting to another board means replacing `cfg_out8`/`cfg_out16`, for example with ECAM or the BSP's own access path. These two cycles bypass pci-server's config API, although pci-server stays the device owner.
- **Idle priorities float.** `pidin` shows the last priority each server handled, not its configured priority (§1).

## 9. Observed on target (QNX 8.0 on QEMU x86_64, KVM, 1 vCPU)

These are functional evidence, not silicon latency figures. The host is an x86_64 Linux machine running QEMU/KVM.

- **Bring-up.** `evidence/target/build-1`: qcc 12.2.0, `gcc_ntox86_64`, 0 warnings. `pci-tool` lists 8086:25ab, and `wdtop` showed three HEALTHY tasks with the hardware ARMED and a 2998 ms timeout (`evidence/target/first-run/`).
- **Supervisor killed: the full chain.** The run went as follows:
  1. `hwfault killsup`
  2. `wdtd` logged `owner closed /dev/wdt0 while ARMED … reset in <= 2998 ms`
  3. QMP reported `WATCHDOG {"action":"reset"}` about 3 s later, then `RESET`
  4. the VM rebooted and `wdtd` reported `boot cause WATCHDOG`
  5. `honestwd` logged `BOOT previous reset: WATCHDOG: no last words (supervisor could not run)` and re-armed

  Evidence: `evidence/target/first-run/killsup-qmp-events.txt` and `killsup-console.txt`.
- **Crash-loop.** The console logged `ESCALATE ctrl: 3 restarts in 60s, still dying`. After the reset it logged `BOOT previous reset: WATCHDOG: ctrl: 3 restarts in 60s, still dying`. Evidence: `evidence/target/first-run/console-all-first-session.txt`.
- **Priorities.** `pidin` shows `honestwd` idling at 20f, `wdtd` at 50f, and all three threads of each `hwtask` at 20f. Evidence: `evidence/target/first-run/pidin-priorities.txt`.
- **Measurements.** See `evidence/bench/bench-20261215T143716Z/README.md` (binaries `evidence/target/build-2`). For this bench the crash-loop window was 3 s, not the default 60 s.

  | Fault | N | Detection p50 / p95 / max | Healthy again p50 |
  |---|---|---|---|
  | Deadlock in `ctrl` main loop (heartbeat thread still alive) | 20 | 318 / 330 / 369 ms | 336 ms |
  | Infinite loop in `ctrl` main loop | 10 | 317 / 320 / 321 ms | 335 ms |
  | Crash (SIGSEGV) | 20 | 119 / 165 / 203 ms | 230 ms |
  | Same deadlock in **naive** mode | 1 × 30 s | never | `ctrl` stalled 30.2 s, 414 kicks sent, no reset |

  | Unrecoverable fault | N | Fault → QEMU WATCHDOG, p50 (max) | RESET → re-armed, p50 (max) | Boot cause reported |
  |---|---|---|---|---|
  | Crash-loop → escalate | 5 | 4.12 s (4.21) | 1.19 s (1.58) | 5/5 |
  | Runaway at the highest FIFO an ordinary thread may take (≤ 253), 1 vCPU | 5 | 3.12 s (3.13) | 1.22 s (1.75) | 5/5 |
  | Supervisor killed | 5 | 3.12 s (3.13) | 1.20 s (1.29) | 5/5 |

  - Detection and recovery times are differences between two `honestwd` timestamps (`CLOCK_MONOTONIC`).
  - Fault → WATCHDOG is measured on the host from the moment it issues the fault command, so it includes ssh latency. Target and host clocks are never mixed.
  - The bench also performed 3 configuration resets with `killsup`. Their boot cause was reported correctly too, giving 18 WATCHDOG events and 18 matching BOOT lines.
  - The exact priority the runaway obtained was not captured: its output line did not reach the console.
