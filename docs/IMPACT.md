# Why an honest watchdog matters

## The problem

A hardware watchdog timer resets a computer that stops "checking in". It only protects anyone if checking in means *the software is doing its job*. A common shortcut is to kick the watchdog from a timer interrupt or a dedicated kicker thread. That proves only that the kicker runs. A controller whose main loop is deadlocked, or a task that has died, can then sit "healthy" indefinitely, because the one component that is supposed to notice is still being fed.

Honest Watchdog makes the kick conditional. On QNX 8.0, a supervisor feeds the hardware only while **every** critical process proves *progress*: a counter that must advance within that process's deadline. "Alive" heartbeats never count. A failed task is restarted within a bounded grace period. If that does not help, or nothing can run, the kicks stop, the hardware resets the machine, and the next boot states why.

## What the record says (sources read for this document)

- **Bookout v. Toyota (2013), Michael Barr's trial slides.** On slide 41, "TOYOTA’S DEFECTIVE WATCHDOG DESIGN", one of the listed faults is that the watchdog supervisor "Resets the watchdog timer hardware in a timer tick ISR". The same slide says it could never detect the death of most tasks, and that detecting task death should have been its primary purpose. Slide 40 says that with multiple tasks, the health of every task must be checked. [1]
- **Jack Ganssle, "Great Watchdog Timers For Embedded Systems".** Under "Watchdog Timers for Multitasking", he says a system that tickles the dog from an ISR or a special task, but "does not examine the health of all other tasks is not robust". He also asks for a timeout to leave debug breadcrumbs behind. [2]
- **NASA Software Safety Guidebook (NASA-GB-8719.13, 2004), p. 93.** "Do NOT use an interrupt to tickle the watchdog." Its reason: the interrupt can keep running while every real process is blocked. [3]
- **FDA device recalls.** A query of openFDA's device-recall data on 15 Dec 2026 returned 11 recall records (7 recall events) that mention "watchdog" in the reason for recall. [4] Some examples:
  - A maternal/fetal monitor was recalled because its main board lacked a required external safety watchdog circuit (Z-1291-03).
  - An implanted nerve stimulator had "Burst Watchdog Timeout" resets that disabled stimulation (Z-0659-2016).
  - An implanted infusion pump shut down on a watchdog-timeout alarm triggered by a software defect (Z-1712-2019 to Z-1716-2019).
  - A blood-gas analyser's software watchdog restarted a frozen analyser, but the sample being processed was lost (Z-1659-2025).

  Watchdogs are required in life-critical devices, and they do fire there. When one fires, the questions are whether the reset was right and why it happened.

## Where it fits next to what QNX ships

The three pieces below do different jobs and can be used together. QNX documents `wdtkick` as a kicker that enables a hardware or virtual watchdog and then writes to its registers at regular intervals (by default every 15 000 ms, from a priority-10 thread) to show that the OS is running. BSPs deliver it. [5] QNX describes HAM as a software "smart watchdog" that performs multistage recovery of processes. [6] We did not evaluate HAM and do not claim it lacks anything.

| | `wdtkick` | HAM | Honest Watchdog |
|---|---|---|---|
| What it is | A timer-driven kicker shipped in BSPs | A software monitor that restarts processes | The only process allowed to feed the hardware timer |
| What it proves | The OS is running | A monitored process is present and recoverable | Every critical process advanced its own counter within its deadline |
| What it acts on | The hardware watchdog | Processes and services | Processes first, then the hardware reset line |
| After a reset | — | — | Chip boot-cause flag plus "last words" |

Honest Watchdog drives the same kind of hardware path as `wdtkick` and makes each kick conditional on progress.

## Why QNX is the right foundation

- **Microkernel.** QNX documents memory protection for OS components such as device drivers, not only for applications. [7] Our driver (`wdtd`) and supervisor (`honestwd`) are ordinary processes, so we can kill the supervisor on purpose and the hardware still guards the machine.
- **Message passing and pulses.** Tasks report progress with non-blocking pulses. A channel created by `name_attach()` delivers a disconnect pulse when a client goes away. [8] The kernel reports a dead task, so nothing has to poll for it.
- **Priorities.** The tasks run at SCHED_FIFO 20 and the supervisor at 50. The supervisor's 100 ms decision tick is a pulse with an explicit priority of 50, so it runs above the work it guards. Message passing carries the sender's priority. 63 is only the driver's idle priority: it handles each request at the caller's priority, and `pidin` on the target shows it idling at 50. [9] The one exception is the deliberate runaway fault, which takes the highest FIFO priority an ordinary thread may take (≤ 253; QNX 8 reserves 254 and 255). [10]
- **Resource managers.** `/dev/wdt0` is a resource manager.
  - Ownership is tied to one open, which needs write access and is close-on-exec, so children never share it.
  - Arming is confirmed by reading back the chip's lock register.
  - Once the owner dies, nobody else can feed the dog.

**Measured on QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU), bench `evidence/bench/bench-20261215T143716Z`:**

- A deadlocked control loop whose heartbeat thread kept saying "alive" was detected in 318 ms p50 (369 ms max, 20 runs) and restarted.
- In naive (timer) mode, the same deadlock went 30 s with no reset.
- In every unrecoverable fault (15 runs), the emulated 6300ESB reset the VM about 3–4 s after the host issued the fault command.
- The next boot reported `previous reset: WATCHDOG` correctly 15/15. The details are in `docs/ARCHITECTURE.md` §9.

This is functional evidence from emulated hardware, not a silicon latency figure.

## Who benefits: a hypothetical example

*Hypothetical:* Priya is the firmware engineer responsible for a mobile hospital delivery robot running QNX.

- Its motion controller runs a 100 Hz loop. A separate thread reports "I'm alive" to the watchdog supervisor.
- One night, a rare lock-order bug in a logging path deadlocks the loop. The heartbeat thread keeps saying "alive".
- With a timer-fed watchdog, the robot stays "healthy" until a nurse notices it is frozen in a corridor.
- With Honest Watchdog, the motion task stops advancing its counter. It is detected and restarted. In our QEMU bench the same fault was detected in 318 ms p50.
- If it crash-loops (3 restarts within 60 s, then a 4th failure), the hardware resets the robot. The next boot logs which task failed and why.

The integration cost is one pulse per loop iteration and a REGISTER at start. Other teams with the same needs include lab-automation arms, infusion and imaging equipment, and industrial controllers on QNX.

## Sources (fetched with `curl -sL`, 15 Dec 2026)

| # | Source | What was read | Check |
|---|---|---|---|
| 1 | M. Barr, *Bookout v. Toyota: 2005 Camry L4 Software Analysis* (slides). https://www.safetyresearch.net/Library/BarrSlides_FINAL_SCRUBBED.pdf | Full text via `pdftotext`; PDF pages 40, 41, 49 | sha256 `3b9bce81d2937672…` |
| 2 | J. Ganssle, *Great Watchdog Timers For Embedded Systems*. http://www.ganssle.com/watchdogs.htm now redirects to a retirement notice, so the archived copy was read: https://web.archive.org/web/20260110201739/https://www.ganssle.com/watchdogs.htm | Full text | sha256 `4956405d2639478f…` |
| 3 | NASA-GB-8719.13, *NASA Software Safety Guidebook*, 31 Mar 2004. https://standards.nasa.gov/sites/default/files/standards/NASA/Baseline/0/nasa-gb-871913.pdf | pp. 92–93 (PDF pp. 93–94) | sha256 `d4742a244ac188fc…` |
| 4 | openFDA device recall API. https://api.fda.gov/device/recall.json?search=reason_for_recall:%22watchdog%22&limit=100 | All 11 records | sha256 `5f84de785c426fd8…` (result changes over time) |
| 5 | QNX SDP 8.0 Utilities Reference, `wdtkick`. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/w/wdtkick.html | Full page | — |
| 6 | QNX SDP 8.0 System Architecture, *High Availability Manager*. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ham_HAM.html | Full page | — |
| 7 | QNX SDP 8.0 System Architecture, microkernel architecture. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/intro_MICROKERNELARCH.html | Full page | — |
| 8 | QNX SDP 8.0 C Library Reference, `name_attach()`. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html | Channel flags and disconnect pulse | — |
| 9 | QNX SDP 8.0 C Library Reference, `MsgReceive()`. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceive.html, and `sigevent` (pulse priority). https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/s/sigevent.html | Effective priority changes on receive; `sigev_priority` | — |
| 10 | QNX SDP 8.0 migration guide, kernel changes. https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.migration/topic/kernel.html | "Reserved higher priority levels" (255 IPI, 254 clock IST by default) | — |

**UNVERIFIED and therefore not claimed:** what IEC 62304 or IEC 61508 require about watchdogs (paywalled, not read), robot-specific watchdog incidents (none found and read), and the outcome or verdict of *Bookout v. Toyota* (the slides were read, the court record was not).
