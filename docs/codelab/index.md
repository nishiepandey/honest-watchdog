# Build a health-gated hardware watchdog for QNX 8.0 on QEMU

**Verification status (2026-12-15).** The build, image, boot, PCI, driver, hardware-reset, boot-cause and fault steps were run on **QNX 8.0 on QEMU x86_64** (QEMU 10.2.1, KVM, 1 vCPU, emulated Intel 6300ESB, x86_64 Linux host) between about 14:26 and 14:35 UTC, with programs built by QNX SDP 8.0 `qcc` 12.2.0. Every block labelled **OBSERVED** is real output from that run, trimmed where marked. Raw files: `evidence/target/build-1/`, `evidence/target/image-20261215T142549Z/`, `evidence/target/first-run/`, and the run's serial console log (`evidence/target/first-run/console-all-first-session.txt`). Blocks still marked `<!-- TO-VERIFY on target -->` (shown as "Expected, not yet verified" in the HTML) have **not** been observed: the priority value the runaway prints, the naive-mode `wdtop` frame, and the challenge (which is yours to run). Times are from one VM on one host, not hardware guarantees.

**Source file:** `docs/codelab/index.md` is the single source. `index.html` is generated from it by `python3 docs/codelab/build_html.py`. Edit this file, not the HTML.

Companion project: Honest Watchdog (the sources under `target/` in this repository).

## Overview
Duration: 3:00

Most embedded systems have a hardware watchdog: a timer that resets the machine unless software "kicks" it in time. Many systems kick it on a timer. A timer-driven kick proves the kicker runs; it cannot prove the work progresses. The control loop can be deadlocked while the kicker keeps running.

QNX ships `wdtkick`, a useful BSP tool that kicks a watchdog on a fixed period to show that the OS is running. This codelab builds on the same hardware path and adds a second question: is the application making progress?

### What you'll see

By the end, a controller that crash-loops on QNX gets the whole machine reset by the watchdog chip, and the next boot says why:

![Live capture, QNX 8.0 on QEMU (run film-CAP-04): after the hardware reset, the new boot reports "Previous reset: WATCHDOG: ctrl: 3 restarts in 60s, still dying"](img/05-new-boot-previous-reset-watchdog-last-words.jpg)

Measured on QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU) over 66 injected faults (run `bench-20261215T143716Z`):

```cards
318 ms | deadlock detected | median of 20, heartbeat still "alive"
336 ms | healthy again | detect + restart + first progress
119 ms | crash detected | median of 20, via the disconnect pulse
3.1 s | to a hardware reset | runaway or dead supervisor, median of 10
1.2 s | back in service | after the reset, median of 15
15 / 15 | boot cause correct | "Previous reset: WATCHDOG: …"
```

### What you'll build

In this codelab you build the other design on QNX 8.0. **The dog is kicked only when every critical process proves that it made progress.** You write and run:

![Processes and IPC: wdtd owns the 6300ESB, honestwd decides every kick, tasks report progress by pulses](../diagrams/architecture.png)

- **`wdtd`**: a driver and resource manager for the Intel 6300ESB watchdog. It finds the chip on the PCI bus, maps its registers and exposes `/dev/wdt0` with three `devctl()` commands: START, KICK and STATUS. There is no STOP.
- **`honestwd`**: the supervisor. It owns `/dev/wdt0`, spawns the supervised tasks, and kicks the hardware only while each task's progress counter keeps advancing within its deadline.
- **`include/hw_client.h`**: the integration API. Three calls make any process supervisable: `hw_client_register()`, `hw_client_progress()` and `hw_client_alive()`.
- **`hwtask`**: a **simulated** workload (a stand-in for a controller, sensor or comms task) built on `hw_client.h`. Its IPC with the supervisor is real QNX message passing.
- **`hwfault`**: injects real faults: a genuine deadlock, a genuine `SIGSEGV`, an endless loop at the task's own priority, a crash loop, a runaway at the highest FIFO priority an application may use, and the death of the supervisor itself.
- **`wdtop`**: a live text view of the supervisor and the hardware.

### What you'll learn

- How to find a PCI device with `libpci` (`pci_device_find`, `pci_device_attach`, `pci_device_read_ba`) and map its registers with `mmap_device_memory()`.
- The Intel 6300ESB register protocol: the unlock sequence, the reload (kick), the timeout flag and the lock bit that makes an armed watchdog impossible to stop.
- How to write a resource manager with custom `devctl()` commands and a single owner, and how `close_ocb` tells you that the owner has gone.
- How a supervisor uses `name_attach()`, pulses, a timer that delivers a pulse at an explicit priority, and the disconnect pulse to tell **progress** from mere **liveness**.
- How to make your own process supervisable with a three-call client header.
- How to build a bounded escalation ladder (restart, then stop kicking) and report the boot cause honestly after the hardware resets the machine.

### Honest scope

- This is a teaching example, not a safety system. QNX SDP 8.0 (non-commercial) is not QNX OS for Safety, and nothing here is certified.
- The watchdog is real driver code for a real Intel part, but the part is **emulated by QEMU** (`-device i6300esb`). Everything in this codelab runs in QEMU on your machine.
- The supervised tasks are demo workloads. The faults are injected on purpose.
- Times you see describe this VM on your machine, not hardware guarantees.

### What you'll need

- An x86_64 Linux host with KVM (Ubuntu 22.04 or 24.04 are the hosts QNX tests), about 2 GB free.
- A free **QNX Everywhere** non-commercial licence, deployed in QNX Software Center. See the [licence codelab](https://qnx.github.io/codelabs/get-non-commercial-qnx-license/).
- **QNX SDP 8.0** installed through QNX Software Center (default `~/qnx800`). It provides `qcc` and `mkqnximage`.
- `qemu-system-x86_64` from your distribution (`sudo apt install qemu-system-x86`). No bridge, libvirt or sudo is needed: this codelab uses QEMU user-mode networking.
- An ssh key pair. The commands use `~/.ssh/id_ed25519.pub`. Create one with `ssh-keygen -t ed25519` if you have none.
- Basic C and shell. Two or three terminal windows.

---


## Get the code and build it
Duration: 5:00

Clone the repository and run the host unit tests of the decision core first. They need only a C11 compiler and no QNX licence. `core/hw_policy.c` is pure C with an injected clock: the same file is compiled into the QNX supervisor and into the host test.

```bash
git clone https://github.com/nishiepandey/honest-watchdog.git honest-watchdog && cd honest-watchdog
make test
```

**OBSERVED** (host Linux, a fresh clone, 2026-12-15):

```
PASS: 67 checks, 0 failures
```

Now cross-compile the five QNX programs. The Makefile calls `qcc -Vgcc_ntox86_64` and links the driver with `-lpci`:

```bash
source ~/qnx800/qnxsdp-env.sh
qcc -V
make target
```

**OBSERVED** (host Linux, QNX SDP 8.0; `evidence/target/build-1/`; no warnings with `-Wall -Wextra`; `qcc -V` trimmed to the x86_64 lines):

```
cc: targets available in ~/qnx800/host/linux/x86_64/etc/qcc:
	12.2.0,gcc_ntox86_64_gpp
	12.2.0,gcc_ntox86_64	(default)
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o out/x86_64/wdtd target/wdt/wdtd.c -lpci
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o out/x86_64/honestwd target/supervisor/honestwd.c core/hw_policy.c
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o out/x86_64/hwtask target/demo/hwtask.c
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o out/x86_64/hwfault target/tools/hwfault.c
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o out/x86_64/wdtop target/tools/wdtop.c core/hw_policy.c
sha256sum out/x86_64/wdtd out/x86_64/honestwd out/x86_64/hwtask out/x86_64/hwfault out/x86_64/wdtop > out/x86_64/SHA256SUMS
e43e5a2aca328eb361aabd1832e87fbde3dfb3e8276ef9b7045dcfcef2247921  out/x86_64/wdtd
...
```

Your hashes will differ: they depend on the exact source revision and SDP.

aside positive

Building for a 64-bit Arm target instead? `make target VARIANT=gcc_ntoaarch64le ARCH=aarch64le`. This codelab runs only the x86_64 build, because the 6300ESB exists only on the x86 QEMU target.

aside negative

`tools/qnx/qnxenv.sh` wraps the `source` line above: set `QNX_SDP` to your SDP 8.0 install (default `~/qnx800`) and source it, or source your own `qnxsdp-env.sh` directly.

---

## Boot a QEMU target with an emulated Intel 6300ESB
Duration: 10:00

First check that your QEMU can emulate the watchdog. Both devices used in this codelab should be listed:

```bash
qemu-system-x86_64 -device help | grep -iE 'i6300esb|ib700'
```

**OBSERVED** (host Linux, QEMU 10.2.1 from Ubuntu, 2026-12-15):

```
name "i6300esb", bus PCI, desc "Intel 6300ESB"
name "ib700", bus ISA, desc "iBASE 700"
```

Build a QNX 8.0 x86_64 image with `mkqnximage`. Put the snippet `target/image/post_start.custom` in `local/snippets/` first: it runs `/data/hw/autostart.sh` at the end of every boot, if that file exists.

```bash
source ~/qnx800/qnxsdp-env.sh
export REPO=$PWD                       # the honest-watchdog checkout
export VM=$HOME/hw-qemu
mkdir -p $VM/local/snippets && cp $REPO/target/image/post_start.custom $VM/local/snippets/
cd $VM
mkqnximage --type=qemu --arch=x86_64 --cpu=1 --ram=1G \
           --ssh-ident=$HOME/.ssh/id_ed25519.pub --noprompt
grep -rn autostart output/build/
```

This is what `tools/qnx/make_image.sh` does on the project's own machine.

**OBSERVED** (`evidence/target/image-20261215T142549Z/`, trimmed):

```
Options changed
Generating output/build/mount_fs.sh
Generating output/build/post_startup.sh
...
Building disk . . .
Target type: qemu
Architecture: x86_64
Security: no
...
--cpu='1'

output/build/post_startup.sh:9:# persistent /data partition. Without /data/hw/autostart.sh this does nothing.
output/build/post_startup.sh:10:if [ -x /data/hw/autostart.sh ]; then
output/build/post_startup.sh:11:    /data/hw/autostart.sh &
```

The snippet landed in `post_startup.sh`, so the stack can start itself at boot.

Now boot it with the repository's launcher. Read it first; it is about 35 lines:

```bash
cat $REPO/tools/qnx/run_qemu.sh
```

The parts that matter:

```bash
wdt=(); case "${WDT:-i6300esb}" in
  i6300esb) wdt=(-device i6300esb -action watchdog=reset) ;;
  ib700)    wdt=(-device ib700 -action watchdog=reset) ;;
  none)     wdt=() ;;
esac
cpus="${QEMU_SMP:-1}"
nice -n 5 qemu-system-x86_64 -smp "$cpus" "${kvm[@]}" -m "${ram:-1G}" \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:11022-:22 \
  ...
  -kernel output/ifs.bin -display none -vga none -serial file:output/qemu.out -monitor none \
  -qmp unix:output/qmp.sock,server=on,wait=off \
```

- `-device i6300esb` puts an Intel 6300ESB watchdog on the guest's PCI bus.
- `-action watchdog=reset` says what QEMU does when the watchdog fires: a full machine reset, like the reset line on a real board. The QEMU process keeps running; the guest reboots.
- `-smp 1`: one virtual CPU. This matters in the fault step, where a top-priority runaway must be able to starve everything.
- `hostfwd=...11022-:22`: ssh to the guest through `127.0.0.1:11022`. No bridge, no sudo.
- `-serial file:output/qemu.out`: the serial console goes to a file on the host. It survives the guest's resets, so you can read what happened right before each one.
- `-qmp unix:output/qmp.sock`: QEMU's machine protocol. QEMU reports a `WATCHDOG` event there, on the host clock, when the device model fires. You will use it as ground truth.

Boot it and log in. `tools/qnx/tssh.sh` wraps `ssh -p 11022 root@127.0.0.1`; an alias is handy for interactive sessions:

```bash
bash $REPO/tools/qnx/run_qemu.sh $VM start
alias qssh='ssh -p 11022 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@127.0.0.1'
sleep 20; qssh 'uname -a; pidin info'
```

**OBSERVED** (`evidence/target/first-run/target-identity.txt`):

```
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
CPU:X86_64 Release:8.0.0  FreeMem:867MB/1023MB BootTime:Dec 15 14:26:04 UTC 2026
Processes: 22, Threads: 101
Processor1: 197294 Core i7/5/3 Stepping 9 2295MHz FPU
```

Deploy the binaries to the persistent `/data` partition. `deploy.sh` copies the five programs and `autostart.sh` to `/data/hw` and writes the start mode. Use `off` for now so that nothing starts at boot until you have read the code:

```bash
cd $REPO
bash tools/qnx/deploy.sh off esb       # uses tools/qnx/tssh.sh -> 127.0.0.1:11022
```

**OBSERVED** (`evidence/target/first-run/deploy.txt`):

```
-rwxr-xr-x  1 root root  1325 2026-12-15 14:26 autostart.sh
-rw-r--r--  1 root root     4 2026-12-15 14:26 backend
-rwxr-xr-x  1 root root 28184 2026-12-15 14:26 honestwd
-rwxr-xr-x  1 root root 14128 2026-12-15 14:26 hwfault
-rwxr-xr-x  1 root root 14544 2026-12-15 14:26 hwtask
-rw-r--r--  1 root root     7 2026-12-15 14:26 mode
-rwxr-xr-x  1 root root 19112 2026-12-15 14:26 wdtd
-rwxr-xr-x  1 root root 18552 2026-12-15 14:26 wdtop
```

On the next boot the console says `honestwd: autostart off`.

---

## Find the watchdog on the PCI bus
Duration: 5:00

On QNX 8.0, PCI is owned by `pci-server` (the boot log shows `---> Starting PCI Services`). Drivers talk to it through `libpci`. List the bus and look for vendor `8086`, device `25ab`:

```bash
qssh 'pci-tool -v'          # look for 8086/25ab
```

**OBSERVED** (`pci-tool -v`, `evidence/target/first-run/target-identity.txt`, the watchdog's entry only):

```
	vid/did: 8086/25ab
		Intel Corporation, 6300ESB Watchdog Timer
	class/subclass/reg: 08/80/00
		Other Base Systems Peripheral
```

Now ask for that one device in detail. Its location is bus 0, device 4, function 0:

```bash
qssh 'pci-tool -d 0:4:0 -vvv'
```

**OBSERVED** (QNX 8.0 on QEMU, 2026-12-15; two lines of the output, the rest trimmed):

```
... cmd/status 103/0 ...
[0] MEM, addr=feb82000, size=10 ... ENABLED
```

Command `0x103` has bit 1 (memory decode) set, so the BAR is live. BAR 0 is a memory window at `0xfeb82000` of size `0x10` (16 bytes): the watchdog's timer and reload registers.

The driver you are about to read finds the same device by itself and prints where it is:

**OBSERVED** (serial console, first start of `wdtd`):

```
[wdtd     14.970] esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfeb82000 size 16, boot cause normal
```

BDF `0x20` is bus 0, device 4, function 0 (`bus<<8 | dev<<3 | fn`), the same device and the same 16-byte BAR that `pci-tool` showed.

aside positive

Want the device at a fixed slot every time? Change `-device i6300esb` in `run_qemu.sh` to `-device i6300esb,addr=05.0`. The `addr` option is listed by `qemu-system-x86_64 -device i6300esb,help`.

---

## Walk through the driver
Duration: 15:00

Open `target/wdt/wdtd.c`. It is about 300 lines with two backends: the 6300ESB (PCI) and the IB700 (ISA, a fallback). This step reads the 6300ESB path.

### 1. Find, attach, map

```c
g.bdf = pci_device_find(0, ESB_VID, ESB_DID, PCI_CCODE_ANY);          /* 8086:25ab */
if (g.bdf == PCI_BDF_NONE) { logf_("esb: no 8086:25ab on the PCI bus"); return -1; }
g.hdl = pci_device_attach(g.bdf, pci_attachFlags_OWNER, &err);

pci_ba_t ba[7];
int_t nba = (int_t)(sizeof ba / sizeof ba[0]);
err = pci_device_read_ba(g.hdl, &nba, ba, pci_reqType_e_UNSPECIFIED);
...
g.mmio = mmap_device_memory(NULL, (size_t)ba[bar].size,
                            PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, ba[bar].addr);
```

- `pci_device_find()` searches by vendor and device ID; index `0` means the first match.
- `pci_attachFlags_OWNER` asks `pci-server` for exclusive ownership. A second driver for the same chip is refused.
- `pci_device_read_ba()` returns the base-address registers. The driver picks the first memory BAR and maps it uncached with `mmap_device_memory()`. Every register access after this is a plain volatile load or store.
- Before any of this, `main()` calls `ThreadCtl(_NTO_TCTL_IO, 0)` to get I/O privileges. That needs root (or the matching abilities).

### 2. The 6300ESB register protocol

The watchdog has a two-stage down-counter. Some of its registers are in PCI configuration space, others in the memory BAR:

| Register | Where | Used for |
|---|---|---|
| `0x60` config | PCI config (16-bit) | mode: watchdog, reset output enabled, ~1 kHz prescaler, no interrupt |
| `0x68` lock | PCI config (8-bit) | bit 1 ENABLE, bit 0 LOCK |
| `0x00` / `0x04` | BAR (32-bit) | stage-1 and stage-2 preload values |
| `0x0c` reload | BAR (16-bit) | bit 8 RELOAD (the kick), bit 9 TIMEOUT (previous timeout flag) |

Writes to the BAR registers are protected. Each write must be preceded by an **unlock sequence**: `0x80` then `0x86` written to the reload register.

```c
static void esb_unlock(void) { esb_w16(ESB_RELOAD_REG, ESB_UNLOCK1); esb_w16(ESB_RELOAD_REG, ESB_UNLOCK2); }
static void esb_kick(void)   { esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD); }
```

Setting the timeout loads both stages. With the ~1 kHz prescaler, one count is about 0.983 ms (2^15 PCI clocks of 30 ns), so the total timeout is about `2 * preload * 0.983 ms`:

```c
uint64_t preload = ((uint64_t)ms * 1000000ull) / (2 * ESB_NS_PER_COUNT);
esb_unlock(); esb_w32(ESB_TIMER1_REG, (uint32_t)preload);
esb_unlock(); esb_w32(ESB_TIMER2_REG, (uint32_t)preload);
esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD);
```

So a request for 3000 ms becomes a preload of 1525 counts and the driver reports 2998 ms. That is arithmetic from the code, not a measurement.

Arming sets ENABLE and LOCK together, then reads the lock register back and refuses to report "armed" unless it says so. Note the `cfg_out8()`: it is the subject of the next step.

```c
static int esb_start(void)
{
    esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD);
    /* ENABLE + LOCK: once armed the dog cannot be stopped until reset. */
    cfg_out8(ESB_LOCK_REG, ESB_WDT_ENABLE | ESB_WDT_LOCK);
    uint8_t now = cfg_in8(ESB_LOCK_REG);
    logf_("esb: lock 0x68 <- 0x%02x (8-bit cycle), register now 0x%02x", ESB_WDT_ENABLE | ESB_WDT_LOCK, now);
    if ((now & (ESB_WDT_ENABLE | ESB_WDT_LOCK)) != (ESB_WDT_ENABLE | ESB_WDT_LOCK)) return -1;
    return 0;
}
```

Once LOCK is set, the chip ignores any further change to the lock register until the next reset. No software can disarm it through the driver, not even a buggy `wdtd`. If `wdtd` itself is restarted within one boot, `esb_probe()` finds the lock bit already set and refuses to hand the dog to a new owner, so the reset still follows.

aside negative

Honest caveat: a root process could map the same BAR itself and kick the chip directly. The single-owner rule holds for `/dev/wdt0`. Closing that gap is a job for a security policy (secpol), which this codelab does not cover.

### 3. Reading the boot cause

The chip keeps a "previous timeout" flag across the reset that it caused. The driver reads it once at start-up, then clears it:

```c
esb_unlock();
uint16_t rl = esb_r16(ESB_RELOAD_REG);
g.st.boot_cause = (rl & ESB_WDT_TIMEOUT) ? HW_BOOT_WATCHDOG : HW_BOOT_NORMAL;
esb_unlock();
esb_w16(ESB_RELOAD_REG, ESB_WDT_TIMEOUT | ESB_WDT_RELOAD);   /* clear flag */
```

Only the first `wdtd` run after a reset sees the flag. Keep that in mind in the next steps.

### 4. The resource manager: START, KICK, STATUS, and no STOP

`main()` registers `/dev/wdt0` with `resmgr_attach()`, overrides two handlers and runs the dispatch loop at `SCHED_FIFO` priority 63, above everything it guards:

```c
iofuncs.devctl = io_devctl;
iofuncs.close_ocb = io_close_ocb;
iofunc_attr_init(&attr, S_IFCHR | 0600, NULL, NULL);
resmgr_attach(dpp, &rattr, HW_WDT_PATH, _FTYPE_ANY, 0, &cfuncs, &iofuncs, &attr);
```

The commands are defined in `include/honestwd.h`:

```c
#define DCMD_HW_WDT_START   __DIOT(_DCMD_MISC, 0x0a1, uint32_t)   /* timeout_ms in */
#define DCMD_HW_WDT_KICK    __DION(_DCMD_MISC, 0x0a2)
#define DCMD_HW_WDT_STATUS  __DIOF(_DCMD_MISC, 0x0a3, hw_wdt_status_t)
```

START needs an open for writing, arms the chip, and records **which open file** armed it. The open control block (OCB) is the identity: only that open may kick. The owner's pid comes from the kernel (`ctp->info.pid`), not from the message.

```c
case DCMD_HW_WDT_START: {
    if (g.st.armed) return EBUSY;
    if (!(ocb->ioflag & _IO_FLAG_WR)) return EPERM;
    ...
    if ((g.backend == HW_BACKEND_I6300ESB ? esb_start() : ib700_start()) != 0) {
        logf_("START failed: hardware did not report enabled+locked; NOT armed");
        return EIO;
    }
    g.st.armed = 1;
    g.owner_ocb = ocb;
    g.st.owner_pid = (uint32_t)ctp->info.pid;
    ...
case DCMD_HW_WDT_KICK:
    if (!g.st.armed || ocb != g.owner_ocb) { g.st.rejected++; return EPERM; }
```

When the owner closes the file, or dies (the kernel closes its files for it), `close_ocb` runs. The driver does **not** stop the dog. It just logs that nobody can kick it any more:

```c
static int io_close_ocb(resmgr_context_t *ctp, void *reserved, iofunc_ocb_t *ocb)
{
    if (ocb == g.owner_ocb) {
        g.owner_ocb = NULL;
        g.st.owner_pid = 0;
        logf_("owner closed /dev/wdt0 while ARMED: nobody can kick now; hardware reset in <= %u ms", ...);
    }
    return iofunc_close_ocb_default(ctp, reserved, ocb);
}
```

That is the whole safety argument of the driver: **one owner, and no way out.** If the owner stops kicking for any reason (a bug, a crash, starvation, a `kill -9`), the hardware wins.

---

## When a read-back is not proof: PCI config-cycle width
Duration: 8:00

This step is a real bug we hit on the target, and the most useful lesson in this codelab.

### The symptom

The first version of `wdtd` wrote the two configuration registers through `libpci`:

```c
/* esb_probe(): watchdog mode, then disabled */
pci_device_cfg_wr16(g.hdl, ESB_CONFIG_REG, ESB_CONFIG_VAL, &cfg_rb);
pci_device_cfg_wr8(g.hdl, ESB_LOCK_REG, 0x00, &lock_rb);
/* esb_start(): ENABLE + LOCK */
pci_device_cfg_wr8(g.hdl, ESB_LOCK_REG, ESB_WDT_ENABLE | ESB_WDT_LOCK, &rb);
```

Everything looked right. The lock register read back as `0x03` (ENABLE + LOCK), the driver reported ARMED, the supervisor kicked. Then we killed the supervisor, which stops every kick, and waited. **Nothing happened.** No reset, and no `WATCHDOG` event on QEMU's QMP socket, 40 seconds after the last kick (`evidence/target/first-run/README.md`). The timer had never been armed.

### The cause

PCI configuration space is written in cycles of 1, 2 or 4 bytes. QEMU's 6300ESB model acts on the lock register (`0x68`) only when it sees a **1-byte** configuration write, and on the config register (`0x60`) only on a **2-byte** one. Any other write lands in the generic configuration storage that every emulated PCI device has. A read of that storage returns what was written, so the read-back said `0x03` while the watchdog logic never saw the write. The `libpci` write evidently did not reach the device model as a 1-byte cycle.

### The fix: issue the cycle yourself

x86 has a standard way to make a configuration cycle of an exact width: configuration mechanism
#1. Write the target address (bus, device, function, register) to I/O port `0xCF8`, then read or
write the data at `0xCFC` plus the byte offset, with the access width you want. `wdtd` now does exactly that for those two registers (`target/wdt/wdtd.c`):

```c
static void cfg_select(unsigned off)
{
    unsigned bus = (g.bdf >> 8) & 0xff, dev = (g.bdf >> 3) & 0x1f, fn = g.bdf & 7;
    out32(cf8_port, 0x80000000u | (bus << 16) | (dev << 11) | (fn << 8) | (off & 0xfc));
}
static void cfg_out8(unsigned off, uint8_t v)  { cfg_select(off); out8(cfc_port + (off & 3), v); }
static void cfg_out16(unsigned off, uint16_t v) { cfg_select(off); out16(cfc_port + (off & 2), v); }
```

The ports are mapped with `mmap_device_io(4, 0xcf8)` and `mmap_device_io(4, 0xcfc)`, which works because `main()` already called `ThreadCtl(_NTO_TCTL_IO, 0)`. `pci-server` still owns the device; the driver issues only these two kinds of cycle. The log now says which width was used:

**OBSERVED** (serial console):

```
[wdtd     14.967] esb: config 0x60 <- 0x0003 (16-bit cycle), lock 0x68 <- 0x00 (8-bit cycle), lock now 0x00
[wdtd     14.977] esb: lock 0x68 <- 0x03 (8-bit cycle), register now 0x03
```

The read-back is the same `0x03` as before. The difference is that this time the hardware reset the VM when the kicks stopped (next step).

aside negative

Writing directly to `0xCF8`/`0xCFC` bypasses `pci-server`'s serialisation of configuration accesses. It is acceptable here because the driver does it twice, at start-up and when arming, but in a real BSP this belongs in the PCI hardware module, or should be done under its lock.

### The lesson

**A configuration read-back does not prove that the device latched the write.** Verify a watchdog by its behaviour: stop kicking and watch for the reset. On QEMU, the `WATCHDOG` event on the QMP socket is the device model's own statement that it fired. Test the failure path, not just the success path.

---

## Start the stack and watch the hardware reset the VM
Duration: 8:00

Switch the start mode to `honest` and start the stack. This is the same command the README and `docs/REPRODUCE.md` use. `autostart.sh` sends its output, and the output of everything it starts, to the serial console (`/dev/ser1`), so you read the log on the host in `qemu.out`:

```bash
cd $REPO
tools/qnx/tssh.sh 'echo honest > /data/hw/mode; sync'
tools/qnx/tssh.sh 'nohup /data/hw/autostart.sh > /dev/null 2>&1 &'
tail -f $VM/output/qemu.out          # terminal 1: the console
```

`autostart.sh` sets `PCI_HW_MODULE` if it is unset (libpci needs it), starts `wdtd`, waits for `/dev/wdt0`, then starts `honestwd` with three tasks:

```sh
exec /data/hw/honestwd -m "$mode" -T 3000 -p 100 -r 3 -w "$window" -j /data/honestwd -x /tmp/hw/hwtask \
    ctrl:300:100 sensor:500:50 comms:1000:10
```

Each task spec is `name:deadline_ms:rate_hz`. `-T` is the hardware timeout, `-r` the restart budget and `-w` the crash-loop window (default 60 000 ms).

**OBSERVED** (serial console; `evidence/target/first-run/killsup-console.txt`):

```
honestwd: boot Tue Dec 15 14:31:23 UTC 2026 mode=honest backend=esb
[wdtd     14.967] esb: config 0x60 <- 0x0003 (16-bit cycle), lock 0x68 <- 0x00 (8-bit cycle), lock now 0x00
[wdtd     14.970] esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfeb82000 size 16, boot cause normal
[wdtd     14.973] /dev/wdt0 ready (disarmed until an owner sends START)
[honestwd     14.977] BOOT previous reset: normal power-on
[wdtd     14.977] esb: lock 0x68 <- 0x03 (8-bit cycle), register now 0x03
[wdtd     14.978] ARMED backend=i6300esb timeout=2998 ms owner pid 864277 (no way out until reset)
[honestwd     14.978] ARMED hardware watchdog: Intel 6300ESB (PCI), timeout 2998 ms, mode HONEST (kicks only on progress), period 100 ms, max 3 restarts
[honestwd     14.979] POLICY crash-loop = 3 restarts within 60000 ms, then escalate
[honestwd     14.980] SPAWN ctrl pid 970770 deadline 300 ms rate 100 Hz
[honestwd     14.981] SPAWN sensor pid 970771 deadline 500 ms rate 50 Hz
[honestwd     14.983] SPAWN comms pid 970774 deadline 1000 ms rate 10 Hz
[honestwd     14.984] REGISTER ctrl pid 970770
[honestwd     14.984] REGISTER sensor pid 970771
[honestwd     14.985] REGISTER comms pid 970774
[honestwd     15.015] HEALTHY ctrl (progress 1)
[honestwd     15.025] HEALTHY sensor (progress 1)
[honestwd     15.105] HEALTHY comms (progress 1)
```

The requested 3000 ms became 2998 ms, as the preload arithmetic predicted. Now look at it live (terminal 2):

```bash
qssh -t /data/hw/wdtop        # or, one frame: tools/qnx/tssh.sh /data/hw/wdtop -1
```

**OBSERVED** (`evidence/target/first-run/wdtop-first.txt`):

```
HONEST WATCHDOG  QNX 8.0  /dev/wdt0  t=26.3s
  mode: HONEST (progress kicks)   prev reset: normal power-on

  TASK     STATE          PID   PROGRESS    ALIVE    AGE ms  RESTART
  ctrl     HEALTHY     1036306        410       81     2/300       0
  sensor   HEALTHY     1036308        205       81     2/500       0
  comms    HEALTHY     1036310         41       81     2/1000      0

  kicks sent 41   withheld 0

  hardware: Intel 6300ESB  ARMED  timeout 2998 ms  last kick 3 ms ago
```

(The pids differ from the console capture: this frame is from an earlier start in the same session.)

### Watch QEMU itself (optional, terminal 3)

QMP accepts one client at a time; do not run this while the project's dashboard or bench is connected. This listener is the same code as `class QMP` in `host/bench/bench.py` (its `run()` loop), printing each event instead of recording it:

```bash
python3 - "$VM/output/qmp.sock" <<'EOF'
# same code as host/bench/bench.py, class QMP.run()
import json, socket, sys, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])
f = s.makefile("rwb", buffering=0)
f.readline()  # greeting
f.write(b'{"execute":"qmp_capabilities"}\n')
for raw in f:
    now = time.monotonic()
    try:
        msg = json.loads(raw)
    except ValueError:
        continue
    if "event" in msg:
        print(json.dumps({"host_mono": round(now, 4), **msg}), flush=True)
EOF
```

### Stop kicking

Kill the supervisor. Nothing in software can now kick the dog through `/dev/wdt0`:

```bash
tools/qnx/tssh.sh /data/hw/hwfault killsup
```

**OBSERVED** (serial console, then QMP; `evidence/target/first-run/`):

```
[honestwd     23.736] MARK FAULT killsup honestwd (from pid 987162)
[wdtd     23.739] owner closed /dev/wdt0 while ARMED: nobody can kick now; hardware reset in <= 2998 ms

{"timestamp": {"seconds": 1797345095, "microseconds": 310764}, "event": "WATCHDOG", "data": {"action": "reset"}}
{"timestamp": {"seconds": 1797345095, "microseconds": 315443}, "event": "RESET", "data": {"guest": true, "reason": "guest-reset"}}

non UEFI or UEFI+CSM boot
...
---> Starting PCI Services
...
Startup complete
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
```

In that run the `WATCHDOG` event came about 3 seconds after the kill (host clock), which is the 2998 ms hardware timeout doing its job. The guest rebooted; the QEMU process stayed the same (`bash $REPO/tools/qnx/run_qemu.sh $VM status` still says `running`). Your ssh sessions drop.

---


![Live capture, QNX 8.0 on QEMU (run film-CAP-04): kicks stopped, QEMU raised its WATCHDOG event and reset the machine](img/04-hardware-watchdog-fired-qemu-event.jpg)

## Read the boot cause after the reset
Duration: 4:00

Because `/data/hw/mode` is still `honest`, the stack started again by itself at the end of boot. Its first lines answer the question "why did we reboot?":

**OBSERVED** (serial console, the boot after `killsup`):

```
honestwd: boot Tue Dec 15 14:31:35 UTC 2026 mode=honest backend=esb
[wdtd      0.982] esb: config 0x60 <- 0x0003 (16-bit cycle), lock 0x68 <- 0x00 (8-bit cycle), lock now 0x00
[wdtd      0.985] esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfeb82000 size 16, boot cause WATCHDOG
[wdtd      0.988] /dev/wdt0 ready (disarmed until an owner sends START)
[honestwd      0.993] BOOT previous reset: WATCHDOG: no last words (supervisor could not run)
[wdtd      0.994] esb: lock 0x68 <- 0x03 (8-bit cycle), register now 0x03
[wdtd      0.994] ARMED backend=i6300esb timeout=2998 ms owner pid 282643 (no way out until reset)
```

- `boot cause WATCHDOG` comes from the chip: bit 9 of the reload register survived the reset the chip caused. `wdtd` reads it once and clears it, so only the first `wdtd` start after a reset sees it.
- `no last words` comes from the supervisor: it was killed, so it could not write `/data/honestwd/lastwords`. When the supervisor gives up on purpose (the crash-loop fault), it writes the reason first, and this line names the task.
- `wdtop -j -1` reports the same cause as `"boot_cause":2` (`HW_BOOT_WATCHDOG` in `include/honestwd.h`).

aside negative

The IB700 fallback has no timeout flag. With `-b ib700` the boot cause is always `unknown (no chip flag)`.

---

## The supervisor: progress, not liveness
Duration: 15:00

Open `target/supervisor/honestwd.c` and `core/hw_policy.c`. The supervisor is a single-threaded message loop. It sets itself to `SCHED_FIFO` 50, above the tasks (20) and below the driver (63); as you will see, what really matters is the priority of what it receives.

### 1. One channel, many kinds of event

```c
name_attach_t *att = name_attach(NULL, HW_SERVICE_NAME, 0);
int self_coid = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
/* O_CLOEXEC: spawned tasks must not inherit (and share) the owner's open of /dev/wdt0. */
wdt_fd = open(HW_WDT_PATH, O_RDWR | O_CLOEXEC);
...
struct sigevent sev;
/* Explicit priority: PRIO_INHERIT would mean the process's *initial* priority. */
SIGEV_PULSE_INIT(&sev, self_coid, 50, HW_PULSE_TICK, 0);
timer_create(CLOCK_MONOTONIC, &sev, &tid);
```

- `name_attach()` creates a channel and registers the name `honestwd`. Tasks find it with `name_open("honestwd", 0)`.
- A channel created by `name_attach()` also receives a `_PULSE_CODE_DISCONNECT` pulse when a client's connection goes away, for example because the process died.
- A POSIX timer delivers a `HW_PULSE_TICK` pulse every 100 ms (`-p`) to the same channel. So the timer, task reports, task deaths and status queries are all handled one at a time, in one `MsgReceive()` loop, with no locks.
- **Pulse priority matters.** A QNX server thread runs at the priority of the message or pulse it receives (client-driven priority inheritance). Task pulses arrive at the tasks' priority (20). The tick pulse is given priority 50 explicitly, so the decision to kick or not is always made at 50, above the tasks, even when a task spins at its own priority. With `SIGEV_PULSE_PRIO_INHERIT`, the tick would carry the process's initial priority instead.
- You can see this on the target with `pidin`. While idle, `honestwd`'s thread showed priority `20f` (the last thing it received was a task pulse at 20) and `wdtd`'s showed `50f` (its last client was the supervisor's kick at 50), although `wdtd` set itself to 63. A receiving thread's priority follows its clients. The kick decision itself always runs at the tick's 50.

  **OBSERVED** (`evidence/target/first-run/pidin-priorities.txt`, trimmed):

  ```
    282643 honestwd             1  20f
    389122 wdtd                 1  50f
    405522 hwtask               1  20f
  ```
- **`O_CLOEXEC`.** The supervisor spawns the tasks. Without close-on-exec, every task would inherit the supervisor's open of `/dev/wdt0`, which shares the owner's OCB. Any task could then kick as the owner, and the driver would not see the supervisor's death, because the OCB would stay open inside its children.
- `MsgReceive()` returns an `rcvid_t`. 0 means a pulse; anything else is a message to reply to.

### 2. The integration API: three calls

A process becomes supervisable by including `include/hw_client.h`, a header-only client:

```c
int coid = hw_client_register("ctrl", 300);   // once, after start (retries ~2 s)
hw_client_progress(coid, ++work_counter);     // after each unit of REAL work
hw_client_alive(coid, ++beat);                // optional liveness (shown, never trusted)
```

Inside, `hw_client_register()` is `name_open("honestwd")` plus one `MsgSend()` of a REGISTER message. The other two are `MsgSendPulse()` calls, which never block, so a slow supervisor can never stall the caller:

```c
static inline int hw_client_progress(int coid, uint32_t counter)
{
    return MsgSendPulse(coid, -1, HW_PULSE_PROGRESS, (int)counter);
}
```

The demo task `target/demo/hwtask.c` uses exactly these calls. Its main loop reports progress after each unit of work; a separate heartbeat thread reports ALIVE every 50 ms, no matter what the main loop does:

```c
/* main loop, at <hz>, FIFO 20 */
do_work(progress);
hw_client_progress(coid, ++progress);

/* heartbeat thread */
hw_client_alive(coid, ++seq);
```

The heartbeat is the classic "I'm alive" signal. The supervisor records it for display and **never** counts it as health. Only a progress counter that **advances** counts:

```c
/* Replayed or frozen counters are not progress (wrap-safe comparison). */
if (t->have_progress && (int32_t)(counter - t->progress) <= 0) return 0;
t->have_progress = 1;
t->progress = counter;
t->last_progress_ns = now_ns;
```

### 3. Only the spawned process may speak for a task

The supervisor spawns each task with `posix_spawn()`, remembers its pid, and accepts a registration only from that pid (`info.pid` comes from the kernel, not from the message):

```c
if (i < 0 || T[i].pid != info.pid) {
    ev("REJECT register '%s' from pid %d (not the supervised process)", msg.reg.name, (int)info.pid);
    MsgError(rcvid, EPERM);
```

Pulses are then matched to tasks by the server connection ID (`scoid`) of the registered connection, so another process cannot send progress on a task's behalf.

### 4. Every tick: decide, act, then kick or not

On each timer pulse, `hw_policy_tick()` checks every task:

- HEALTHY, but no advancing progress for longer than its deadline: STALLED.
- STALLED or DEAD (disconnect pulse or `waitpid`): restart it (SIGKILL, reap, `posix_spawn`). A restarted task gets a 2-second grace window to register and prove progress afresh.
- After `-r` restarts (default 3) within the crash-loop window (`-w`, default 60 s), the next failure makes the task FAILED and **escalates**.

Then the kick decision for honest mode:

```c
*kick = !p->escalated && recovering_ok;
/* A stalled/dead task that is being restarted this tick is inside the
 * bounded ladder: allow the kick so the restart can complete. */
```

Escalation writes one line of "last words" to `/data/honestwd/lastwords`, `fsync()`s it, and withholds kicks for the rest of this boot. The hardware does the rest.

The escalation ladder:

| Fault | Who notices | What happens |
|---|---|---|
| A task stops making progress (deadlock, or an endless loop at its own priority) | supervisor, within deadline + one tick | kill and restart the task; kicks continue |
| A task crashes | disconnect pulse / `waitpid` | restart; kicks continue |
| A task keeps failing (crash loop): 3 restarts within 60 s, then a 4th failure | restart budget | last words, kicks withheld, **hardware reset** |
| The supervisor dies or cannot run | nobody, by design | kicks stop by themselves, **hardware reset** |

`-m naive` turns the same program into a timer-driven kicker: it records the same states but kicks on every tick and never restarts anything. That is the pattern you compare against later.

---

![Escalation ladder: restart within a bounded grace, crash-loop, withhold kicks, hardware reset, honest boot cause](../diagrams/escalation-ladder.png)

## Inject faults
Duration: 15:00

Keep terminal 1 on `tail -f $VM/output/qemu.out` and `wdtop` open in terminal 2. Every `hwfault` command first stamps a `MARK` line into the supervisor's log on the target clock, so detection latency can be read straight from the log: `DETECT` time minus `MARK` time.

All blocks in this step are **OBSERVED** in one session on the serial console (QNX 8.0 on QEMU x86_64, KVM, 1 vCPU, 2026-12-15 ~14:32–14:35 UTC), in the order shown. The numbers are single runs, not statistics.

### Fault 1: deadlock (`hang`)

```bash
tools/qnx/tssh.sh /data/hw/hwfault hang ctrl
```

`ctrl`'s main loop and its logger thread take two mutexes in opposite orders: a real ABBA deadlock. The heartbeat thread keeps sending ALIVE. In `wdtop`, ALIVE keeps climbing while AGE climbs past 300.

```
[honestwd     46.428] MARK FAULT hang ctrl (from pid 679962)
[honestwd     46.801] DETECT ctrl: ctrl made no progress (progress age 379 ms, deadline 300 ms)
[honestwd     46.805] RESTART ctrl -> pid 704530 (restart #1)
[honestwd     46.806] REGISTER ctrl pid 704530
[honestwd     46.820] HEALTHY ctrl (progress 1)
```

Detection took 373 ms here: the 300 ms deadline plus up to one 100 ms tick. Fault to healthy again took 392 ms. The machine was not reset: a deadlock that a restart can fix is fixed by a restart.

### Fault 2: an endless loop at the task's own priority (`spin`)

```bash
tools/qnx/tssh.sh /data/hw/hwfault spin ctrl
```

`ctrl`'s main loop now spins forever at `SCHED_FIFO` 20. On one vCPU, its own heartbeat thread and the other tasks at 20 stop running too. The supervisor does not: its tick pulse arrives at priority 50, preempts the spinning task, sees no progress past the deadline, and kills and restarts `ctrl`. It does not escalate.

```
[honestwd     50.569] MARK FAULT spin ctrl (from pid 720922)
[honestwd     50.901] DETECT ctrl: ctrl made no progress (progress age 330 ms, deadline 300 ms)
[honestwd     50.904] RESTART ctrl -> pid 729106 (restart #2)
[honestwd     50.905] REGISTER ctrl pid 729106
[honestwd     50.919] HEALTHY ctrl (progress 1)
```

`sensor` (deadline 500 ms) was starved too while `ctrl` spun, but `ctrl`'s shorter deadline expired first, so only `ctrl` was restarted. The challenge asks you to predict what happens when the task with the longest deadline spins instead.


![Live capture (run film-CAP-07S): the supervisor's higher-priority tick preempts the spinning task, detects it and restarts it](img/06-spin-loop-preempted-and-restarted.jpg)

### Fault 3: crash

```bash
tools/qnx/tssh.sh /data/hw/hwfault crash ctrl
```

```
[honestwd     55.051] MARK FAULT crash ctrl (from pid 761882)
[honestwd     55.206] DISCONNECT ctrl (process gone)
[honestwd     55.301] EXIT ctrl pid 729106 signal 11
[honestwd     55.302] DETECT ctrl: ctrl died (progress age 252 ms, deadline 300 ms)
[honestwd     55.303] RESTART ctrl -> pid 786450 (restart #3)
[honestwd     55.304] REGISTER ctrl pid 786450
[honestwd     55.320] HEALTHY ctrl (progress 1)
```

The kernel's disconnect pulse reports the death first; the next tick reaps the process (`signal 11` is `SIGSEGV`) and restarts it.

### Fault 4: crash loop, then a hardware reset

`ctrl` has now been restarted three times. Restarts count against its budget only while they are inside the 60 s window, so **wait a minute** before this fault to see the full sequence. (Try it without waiting, too, and count the RESTART lines.)

```bash
tools/qnx/tssh.sh /data/hw/hwfault crashloop ctrl
```

`hwfault` creates `/tmp/hw_crashloop_ctrl` and crashes `ctrl`. Every new `ctrl` process sees the flag and crashes about 150 ms after it starts. The supervisor restarts it three times within 60 s; the fourth failure escalates.

```
[honestwd    126.816] MARK FAULT crashloop ctrl (from pid 839706)
[honestwd    126.937] DISCONNECT ctrl (process gone)
[honestwd    127.001] EXIT ctrl pid 786450 signal 11
[honestwd    127.002] DETECT ctrl: ctrl died (progress age 191 ms, deadline 300 ms)
[honestwd    127.004] RESTART ctrl -> pid 864274 (restart #4)
...
[honestwd    127.403] RESTART ctrl -> pid 868370 (restart #5)
...
[honestwd    127.803] RESTART ctrl -> pid 872466 (restart #6)
[honestwd    127.804] REGISTER ctrl pid 872466
[honestwd    127.821] HEALTHY ctrl (progress 1)
[honestwd    128.118] DISCONNECT ctrl (process gone)
[honestwd    128.201] EXIT ctrl pid 872466 signal 11
[honestwd    128.202] ESCALATE ctrl: 3 restarts in 60s, still dying
[honestwd    128.246] WITHHOLD kicks permanently; hardware reset in <= 2998 ms
[honestwd    128.247] NO-KICK: not every task proved progress

non UEFI or UEFI+CSM boot
...
Startup complete
honestwd: boot Tue Dec 15 14:33:47 UTC 2026 mode=honest backend=esb
[wdtd      1.974] esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfeb82000 size 16, boot cause WATCHDOG
[honestwd      1.982] BOOT previous reset: WATCHDOG: ctrl: 3 restarts in 60s, still dying
```

(The restart numbers are #4 to #6 because the counter in the message counts every restart this boot; the budget counts only those inside the window.) After the reset the system says why it rebooted: the chip's flag says WATCHDOG, and the supervisor's last words say which task and why. `autostart.sh` deletes the crash-loop flags at boot, so the stack comes back healthy.


![Live capture (run film-CAP-04): three restarts in 60 s, then the supervisor escalates and withholds every kick](img/03-crashloop-escalated-kicks-withheld.jpg)

### Fault 5: a runaway at the highest application priority

```bash
tools/qnx/tssh.sh /data/hw/hwfault runaway &
```

`hwfault` raises itself to the highest `SCHED_FIFO` priority it is allowed, at most 253 (QNX 8 reserves 254 and 255), and spins. On one vCPU, nothing at a lower priority runs again: not the tasks, not the supervisor, not the driver, not `sshd`. No software decides anything. The emulated chip keeps counting, and resets the VM.

```
[honestwd     28.539] MARK FAULT runaway fifo-max (from pid 679962)

non UEFI or UEFI+CSM boot
...
Startup complete
honestwd: boot Tue Dec 15 14:34:18 UTC 2026 mode=honest backend=esb
[honestwd      1.334] BOOT previous reset: WATCHDOG: no last words (supervisor could not run)
```

`hwfault` also prints the priority it actually got (`runaway: spinning at SCHED_FIFO <n> forever`) to its own terminal. <!-- TO-VERIFY on target: the priority value printed -->

aside negative

This fault depends on `-smp 1`. With more vCPUs the runaway takes one CPU, the supervisor keeps running on another, and (correctly) nothing is reset. Try it in the challenge.

`killsup`, the sixth fault, is the one you already ran in "Start the stack and watch the hardware reset the VM".

---


![Measured over 66 faults (bench-20261215T143716Z): detection per run for deadlock, endless loop and crash](../../evidence/bench/bench-20261215T143716Z/charts/detect.png)

![Measured: unrecoverable faults end in a hardware reset and service returns about 1.2 s later](../../evidence/bench/bench-20261215T143716Z/charts/ladder.png)

## Naive versus honest
Duration: 10:00

Now run the same faults against a timer-driven kick. Switch the mode and reboot:

```bash
tools/qnx/tssh.sh 'echo naive > /data/hw/mode; sync'
bash tools/qnx/run_qemu.sh $VM stop; bash tools/qnx/run_qemu.sh $VM start
# the stack starts at boot in naive mode
tools/qnx/tssh.sh /data/hw/hwfault hang ctrl
```

The project's bench ran this once on the target (`evidence/bench/bench-20261215T143716Z`): in naive mode the deadlocked `ctrl` stayed STALLED for the whole 30 s test (progress age 30 163 ms), the watchdog kept being fed every 100 ms throughout the hang, and the VM was never reset. The `wdtop` frame below shows what to expect; it is drawn from the code, not a capture.

In naive mode the supervisor kicks on every timer tick. A timer-driven kick proves the kicker runs; it cannot prove the work progresses. `wdtop` shows the mode in red. Watch three columns for a minute:

- `ctrl` ALIVE keeps climbing: the heartbeat says all is well.
- `kicks sent` keeps climbing and `withheld` stays at 0: the hardware is fed.
- `ctrl` PROGRESS is frozen and AGE grows without limit. The controller is dead in all but name, and nothing will ever reset it.

(Our naive mode still computes the STALLED state, so that `wdtop` can show you what a plain timer kicker cannot see. A real timer kicker has no such column.)

**Expected output** (wdtop after ~60 s) <!-- TO-VERIFY on target -->

```
  mode: NAIVE (timer kicks)   prev reset: normal power-on
  TASK     STATE          PID   PROGRESS    ALIVE    AGE ms  RESTART
  ctrl     STALLED      <pid>     <frozen>   <climbing> <~60000>/300   0
  ...
  kicks sent <climbing>   withheld 0
  hardware: Intel 6300ESB  ARMED  timeout 2998 ms  last kick <~100> ms ago
```

Fill in the comparison as you go (one row per fault, same commands in both modes):

| Fault | Naive (timer kicks) | Honest (progress kicks) |
|---|---|---|
| `hang ctrl` | stays hung; kicks continue; no reset | restart; detected p50 318 ms over 20 bench runs (373 ms in the single run shown above) |
| `crash ctrl` | stays dead; kicks continue | restart; service back |
| `spin ctrl` | spins forever; kicks continue (the tick at 50 preempts it) | restart; service back |
| `crashloop ctrl` | stays dead; kicks continue | 3 restarts within 60 s, the 4th failure escalates: hardware reset with last words |
| `killsup` | hardware reset (no owner) | hardware reset (no owner) |
| `runaway` (1 vCPU) | hardware reset | hardware reset |

The last two rows are the same in both modes. That is the point of the hardware: some failures leave no software able to act. The first four rows are what a timer-driven kick cannot see. That is not a flaw of timer kickers such as QNX's `wdtkick`, which is the right tool to show that the OS is running; it is a different question, and this codelab adds the application's answer.

When you are done, go back to honest mode:

```bash
qssh 'echo honest > /data/hw/mode; sync'
```

---


![Live capture (run film-CAP-02): naive mode — the watchdog is still fed while ctrl has made no progress](img/01-naive-watchdog-still-fed-ctrl-stalled.jpg)

![Live capture (run film-CAP-03): honest mode — the same deadlock is detected, ctrl is restarted and healthy again](img/02-honest-hang-detected-restarted-healthy.jpg)

![Measured: the same deadlock under the two policies](../../evidence/bench/bench-20261215T143716Z/charts/naive_vs_honest.png)

## Challenge: predict, then observe
Duration: 10:00

For each change, **write your prediction down first**, then run it. Run the stack by hand so that you can change the arguments: set the mode to `off`, reboot, then in an interactive session (`qssh -t`) start the driver and the supervisor in the foreground:

```bash
export PCI_HW_MODULE=${PCI_HW_MODULE:-/lib/dll/pci/pci_hw-Intel_x86.so}
mkdir -p /tmp/hw && cp /data/hw/hwtask /tmp/hw/
/data/hw/wdtd -b esb &
waitfor /dev/wdt0 5
/data/hw/honestwd -T 3000 -r 3 -w 60000 -x /tmp/hw/hwtask ctrl:300:100 sensor:500:50 comms:1000:10
```

1. **Loosen a deadline.** Use `ctrl:1000:100` and run `hwfault hang ctrl` from another session. When does DETECT appear relative to the MARK? Why can it never be less than the deadline?
2. **A deadline the task cannot meet.** Use `ctrl:300:2` (two progress reports a second against a 300 ms deadline). Predict the sequence of events and how it ends. (Hint: count restarts.)
3. **Smaller restart budget.** Use `-r 1` and `hwfault crashloop ctrl`. How many RESTART lines do you get before ESCALATE?
4. **Same-priority starvation.** Run `hwfault spin comms` (deadline 1000 ms). `ctrl` and `sensor` run at the same FIFO priority 20 on one vCPU. Which tasks get restarted, in what order, and why? Compare with `hwfault spin ctrl`.
5. **Longer and shorter hardware timeouts.** Use `-T 10000`, then `-T 400`. What does the driver report for each, and why does one of them fail? (Read the range check in `io_devctl`.)
6. **More CPUs.** Stop the VM, start it with `QEMU_SMP=2 bash $REPO/tools/qnx/run_qemu.sh $VM start`, and run `hwfault runaway`. Does the VM reset? Is that right?

**Observed results** <!-- TO-VERIFY on target: fill one line per challenge -->

```
1. DETECT - MARK = <your result> ms
2. <sequence>
3. RESTART lines before ESCALATE: <your result>
4. spin comms: <which tasks restarted, in order>
5. -T 10000 -> <your result> ms; -T 400 -> WDT START failed: Invalid argument
6. -smp 2 runaway: {reset or not}
```

---

## Reset
Duration: 3:00

**Back to a clean state on the target:**

```bash
qssh 'echo off > /data/hw/mode; rm -f /tmp/hw_crashloop_*; rm -f /data/honestwd/lastwords; sync'
```

If the watchdog is armed, it cannot be stopped. Either let it reset the guest (`qssh /data/hw/hwfault killsup`) or restart QEMU from the host:

```bash
bash $REPO/tools/qnx/run_qemu.sh $VM stop
bash $REPO/tools/qnx/run_qemu.sh $VM start
```

**Remove the project from the target completely:** `qssh 'rm -rf /data/hw /data/honestwd; sync'`.

**Start again from a fresh image** (on the host):

```bash
cd $VM && mkqnximage --wipe     # or: rm -rf $VM and repeat the boot step
```

`qemu.out` may be overwritten when QEMU starts again. Copy it first if you want to keep a run.

---

## Troubleshooting
Duration: 5:00

**`qcc` fails with a licence error, or `mkqnximage` refuses to run**

- Your licence is not deployed. Open QNX Software Center, go to *Manage licenses*, deploy it, then open a new shell and `source ~/qnx800/qnxsdp-env.sh` again.
- No licence at all? You can still read the code and run `make test` on the host. Every target step needs SDP 8.0.

**`mkqnximage` refuses to build in a directory that is not empty**

- The only thing that should be in the directory before the first build is `local/snippets/post_start.custom`, as shown (that is how the observed image was built). If `mkqnximage` still refuses, see `mkqnximage --help` for your SDP's option to force a build.

**`ssh: connect to host 127.0.0.1 port 11022: Connection refused`, or QEMU fails with "Could not set up host forwarding rule"**

- The guest is still booting: wait and retry. Check `$VM/output/qemu.out`.
- Something else uses port 11022: `ss -ltnp | grep 11022`. Stop it, or change `11022` in `run_qemu.sh`, `tools/qnx/tssh.sh` and your `qssh` alias.

**ssh asks for a password**

- The image was built without `--ssh-ident` or with another key. Rebuild with `--ssh-ident=$HOME/.ssh/id_ed25519.pub`.

**`pci-server` is not running, or `wdtd` says `esb: no 8086:25ab on the PCI bus`**

- Check that QEMU was started with the device: `ps -ef | grep [i]6300esb` on the host.
- The default `mkqnximage` QEMU image starts `pci-server`: the boot log prints `---> Starting PCI Services` (observed). If yours does not, check `pidin ar | grep pci` and the image's startup scripts in `output/build/`.
- `wdtd` crashes or `libpci` reports a missing hardware module when started by hand: `PCI_HW_MODULE` is not set in your shell. `autostart.sh` sets it if it is unset; by hand, export the same value that `pci-server` was started with (look at the image's startup script in `output/build/`; `autostart.sh` looks for `/lib/dll/pci/pci_hw-Intel_x86.so`, then `/proc/boot/pci_hw-Intel_x86.so`).

**The 6300ESB cannot be used at all: use the IB700 fallback**

- Start QEMU with the ISA watchdog and tell the driver to use it:

  ```bash
  bash $REPO/tools/qnx/run_qemu.sh $VM stop
  WDT=ib700 bash $REPO/tools/qnx/run_qemu.sh $VM start
  qssh 'echo ib700 > /data/hw/backend; sync'      # autostart then runs wdtd -b ib700
  ```

- `autostart.sh` never falls back to the IB700 by itself: that ISA part cannot be detected, so `wdtd` could "arm" a chip that is not there. Choose it explicitly, as above.
- By hand: `/data/hw/wdtd -b ib700 &`. The IB700 uses I/O ports `0x441`/`0x443`, rounds the timeout to a whole even number of seconds (2 to 30 s), and has no boot-cause flag.

**`ThreadCtl(_NTO_TCTL_IO): Operation not permitted`, `mmap_device_memory` fails, or `pci_device_attach` is refused**

- Run `wdtd` as root. On an image with security policies, `wdtd` needs the I/O privilege and physical-memory mapping abilities, and `honestwd` needs to change priorities and spawn.
- `pci_device_attach: ...` with an "owner" error means another driver already owns the chip, for example a second `wdtd`. `slay wdtd` and start one.

**`honestwd: WDT START failed: Device or resource busy`**

- The driver is already armed by another owner in this boot, or `wdtd` was restarted and found the chip already locked. It cannot be disarmed: reboot.

**`WDT START failed` with `EPERM` ("Operation not permitted")**

- START needs an open for writing. Open `/dev/wdt0` with `O_RDWR` (as `honestwd` does), and run as root: the device node is mode `0600`.

**`WDT START failed` with `EIO` (an I/O error)**

- The driver wrote ENABLE + LOCK but the lock register did not read back as armed, so it refused to report "armed". Check the `esb: lock 0x68 <- 0x03 ... register now 0x..` line in the driver's log, and that QEMU really has `-device i6300esb`.

**The VM resets over and over**

- Something in the boot-time configuration fails every time: for example a task binary missing from `/data/hw`, or a deadline the task cannot meet left in `autostart.sh`. Each boot the supervisor restarts the task, gives up and lets the dog fire.
- Crash-loop flags are not the cause: they live in `/tmp` and `autostart.sh` deletes them at boot. `hwfault clear` removes them during a session.
- To break the loop, boot once **without** a watchdog device. The 6300ESB backend then finds no chip and exits, `/dev/wdt0` never appears, and `autostart.sh` gives up (`honestwd: /dev/wdt0 did not appear`). Log in and switch the stack off:

  ```bash
  bash $REPO/tools/qnx/run_qemu.sh $VM stop
  WDT=none bash $REPO/tools/qnx/run_qemu.sh $VM start
  sleep 20; qssh 'echo off > /data/hw/mode; sync'
  bash $REPO/tools/qnx/run_qemu.sh $VM stop; bash $REPO/tools/qnx/run_qemu.sh $VM start
  ```

**`honestwd: already running`**

- `autostart.sh` does nothing if `/dev/wdt0` already exists. The stack is up; use `wdtop`.

**`wdtop` shows `supervisor: STALE`**

- The supervisor did not answer within 300 ms: it is dead or starved. That is what `wdtop` is for. Check the console log in `qemu.out`.

---

## What you built, and where it leads
Duration: 2:00

You built:

- a PCI device driver for a real Intel watchdog part, with `libpci` and `mmap_device_memory()`;
- a resource manager with custom `devctl()` commands, one owner, and no way to disarm;
- a supervisor that uses `name_attach()`, pulses, a timer pulse at an explicit priority and disconnect pulses to kick the hardware only for proven progress, with bounded restarts and escalation;
- a three-call client API (`include/hw_client.h`) that makes any process supervisable;
- an honest boot-cause report that survives the reset;
- and a habit: verify hardware by its behaviour, not by a register read-back (the config-cycle width step);

and you watched a VM get reset by its (emulated) hardware when software could no longer act.

Where to take it next:

- Drive the watchdog of a physical board with the same supervisor. That has not been done in this project.
- Make the progress report richer: for example require each control cycle to report its output and check it against a plausibility bound.
- Read QNX's `wdtkick` utility documentation. `wdtkick` is a useful BSP tool that kicks a watchdog on a fixed period to show the OS is running. This codelab builds on the same hardware path and makes the kick conditional on proof of application progress.

Reference documentation:

- QNX 8.0 `libpci`: `pci_device_find()`, `pci_device_attach()`, `pci_device_read_ba()`.
- `mmap_device_memory()`, `ThreadCtl()`, `resmgr_attach()`, `iofunc_devctl_default()`.
- `name_attach()`, `MsgReceive()`, `MsgSendPulse()`, `timer_create()`, `_PULSE_CODE_DISCONNECT`.
- QEMU invocation: `-device i6300esb`, `-action watchdog=reset`.
