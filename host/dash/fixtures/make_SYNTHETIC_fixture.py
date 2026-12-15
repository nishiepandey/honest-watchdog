#!/usr/bin/env python3
"""Generate host/dash/fixtures/SYNTHETIC-stream.jsonl.

SYNTHETIC — every record is invented by this script for dashboard layout work
and film rehearsal. It is NOT target data, NOT a measurement, and must never be
shown or cited as evidence. Each record carries "synthetic": true.

Scenario (~38 s, deterministic): honest mode healthy -> hang ctrl -> detect +
restart -> crash-loop ctrl -> escalate -> kicks withheld -> target silent
(machine reset) -> new boot with "previous reset: WATCHDOG: ..." -> healthy.
"""
import json
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "SYNTHETIC-stream.jsonl")
H0 = 1000.0                 # fake host monotonic origin
UTC0 = "2026-12-15T00:00:%06.3fZ"
TASKS = [("ctrl", 100, 300), ("sensor", 50, 500), ("comms", 10, 1000)]
recs = []


def add(t, src, line):
    recs.append({"mono": round(H0 + t, 6), "utc": "SYNTHETIC+%.3fs" % t, "src": src, "line": line, "synthetic": True})


def hw(tt, text):
    return "[honestwd %10.3f] %s" % (tt, text)


def drv(tt, text):
    return "[wdtd %10.3f] %s" % (tt, text)


# per-task model state
st = {n: {"state": "HEALTHY", "pid": 4101 + i, "prog": 0, "alive": 0, "base": 0.0, "frozen": None, "restarts": 0}
      for i, (n, _, _) in enumerate(TASKS)}


REASON = "ctrl: 3 restarts in 60s, still dying"


def wdtop(t, tt, kicks, withheld, since_kick, boot_cause, prev, escalated=0, mode="honest", supervisor="LIVE"):
    tasks = []
    for n, hz, dl in TASKS:
        s = st[n]
        if s["frozen"] is not None:
            age = int((t - s["frozen"]) * 1000)
        else:
            s["prog"] = int((t - s["base"]) * hz) + 1
            age = int((1000.0 / hz) * ((t * 7.3) % 1.0))
        s["alive"] = int(t * 10)
        tasks.append({"name": n, "state": s["state"], "pid": s["pid"], "progress": s["prog"],
                      "alive": s["alive"], "age_ms": age, "deadline_ms": dl, "restarts": s["restarts"]})
    if supervisor != "LIVE":
        tasks, mode, kicks, withheld = [], "?", 0, 0
    obj = {"t": round(tt, 3), "supervisor": supervisor, "mode": mode, "escalated": escalated, "kicks": kicks,
           "withheld": withheld, "hw_armed": 1, "hw_backend": "i6300esb", "hw_timeout_ms": 3000,
           "ms_since_kick": round(since_kick, 1), "boot_cause": boot_cause, "prev_reset": prev,
           "reason": REASON if escalated else "", "tasks": tasks}
    add(t, "wdtop", json.dumps(obj, separators=(",", ":")))


# ---- boot A: target clock = t + 20
PREV_A = "normal power-on"
kicks, withheld, last_kick = 200, 0, 0.0
t = 0.0
events = {
    6.00: [hw(26.000, "MARK FAULT hang ctrl (from pid 4190)")],
    6.31: [hw(26.312, "DETECT ctrl: ctrl made no progress (progress age 312 ms, deadline 300 ms)"),
           hw(26.314, "RESTART ctrl -> pid 4201 (restart #1)")],
    6.42: [hw(26.420, "REGISTER ctrl pid 4201"), hw(26.431, "HEALTHY ctrl (progress 1)")],
    12.0: [hw(32.000, "MARK FAULT crashloop ctrl (from pid 4191)")],
    12.05: [hw(32.051, "EXIT ctrl pid 4201 signal 11"),
            hw(32.100, "DETECT ctrl: ctrl died (progress age 0 ms, deadline 300 ms)"),
            hw(32.102, "RESTART ctrl -> pid 4202 (restart #2)")],
    12.65: [hw(32.650, "EXIT ctrl pid 4202 signal 11"),
            hw(32.700, "DETECT ctrl: ctrl died (progress age 0 ms, deadline 300 ms)"),
            hw(32.702, "RESTART ctrl -> pid 4203 (restart #3)")],
    13.25: [hw(33.250, "EXIT ctrl pid 4203 signal 11"),
            hw(33.300, "ESCALATE ctrl: 3 restarts in 60s, still dying"),
            hw(33.301, "WITHHOLD kicks permanently; hardware reset in <= 3000 ms"),
            hw(33.302, "NO-KICK: not every task proved progress")],
}
ev_times = sorted(events)
escalated = 0
while t < 16.3:
    for et in [e for e in ev_times if e <= t]:
        for ln in events.pop(et):
            add(et, "console", ln)
        ev_times.remove(et)
        if et == 6.00:
            st["ctrl"]["frozen"] = 6.0
        if et == 6.31:
            st["ctrl"].update(state="RESTARTING", restarts=1, pid=4201)
        if et == 6.42:
            st["ctrl"].update(state="HEALTHY", frozen=None, base=6.42)
        if et in (12.05, 12.65):
            st["ctrl"].update(state="RESTARTING", restarts=st["ctrl"]["restarts"] + 1, frozen=et,
                              pid=st["ctrl"]["pid"] + 1)
        if et == 13.25:
            st["ctrl"].update(state="FAILED", frozen=13.25)
            escalated = 1
    if 6.0 <= t < 6.42 and t > 6.30:
        st["ctrl"]["state"] = "STALLED" if t < 6.31 else st["ctrl"]["state"]
    if not escalated:
        kicks = 200 + int(t * 10)
        last_kick = int(t * 10) / 10.0
    else:
        withheld = int((t - 13.25) * 10)
    wdtop(t, t + 20.0, kicks, withheld, (t - last_kick) * 1000 + 3.0, 1, PREV_A, escalated)
    t = round(t + 0.2, 3)

def qmp(t, event, data):
    add(t, "qmp", json.dumps({"timestamp": {"seconds": 1700000000 + int(t), "microseconds": int((t % 1) * 1e6)},
                              "event": event, "data": data}, separators=(",", ":")))


# ---- QEMU's watchdog fires at ~16.3; silence until 22.4. boot B: target clock = t - 19.0
qmp(16.30, "WATCHDOG", {"action": "reset"})
qmp(16.31, "RESET", {"guest": False, "reason": "watchdog"})
B = 19.0
PREV_B = "WATCHDOG: ctrl: 3 restarts in 60s, still dying"
add(22.40, "console", "Startup: x86_64 (SYNTHETIC fixture line)")
add(22.55, "console", "Welcome to QNX 8.0 (SYNTHETIC fixture line)")
add(23.30, "console", "honestwd: boot Tue Dec 15 00:00:23 UTC 2026 mode=honest backend=esb")
add(23.50, "console", drv(23.50 - B, "esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfebf1000 size 16, boot cause WATCHDOG"))
add(23.51, "console", drv(23.51 - B, "/dev/wdt0 ready (disarmed until an owner sends START)"))
add(23.60, "console", hw(23.60 - B, "BOOT previous reset: " + PREV_B))
add(23.61, "console", drv(23.61 - B, "ARMED backend=i6300esb timeout=3000 ms owner pid 4099 (no way out until reset)"))
add(23.62, "console", hw(23.62 - B, "ARMED hardware watchdog: Intel 6300ESB (PCI), timeout 3000 ms, mode HONEST "
                                     "(kicks only on progress), period 100 ms, max 3 restarts/60 s"))
for i, (n, hz, dl) in enumerate(TASKS):
    add(23.63 + i * 0.01, "console", hw(23.63 + i * 0.01 - B, "SPAWN %s pid %d deadline %d ms rate %d Hz" % (n, 4101 + i, dl, hz)))
for i, (n, hz, dl) in enumerate(TASKS):
    add(23.80 + i * 0.02, "console", hw(23.80 + i * 0.02 - B, "HEALTHY %s (progress 1)" % n))
for i, (n, _, _) in enumerate(TASKS):
    st[n].update(state="HEALTHY", pid=4101 + i, base=23.8, frozen=None, restarts=0)
t = 24.0
while t < 32.0:
    wdtop(t, t - B, int((t - 23.7) * 10), 0, ((t * 7.3) % 1) * 100 + 3.0, 2, PREV_B, 0)
    t = round(t + 0.2, 3)

# ---- supervisor killed at 32.0 (owner gone): the driver still answers wdtop, nobody kicks
add(32.00, "console", drv(32.00 - B, "owner closed /dev/wdt0 while ARMED: nobody can kick now; hardware reset in <= 3000 ms"))
while t < 35.0:
    wdtop(t, t - B, 0, 0, (t - 31.95) * 1000, 2, "", 0, supervisor="STALE")
    t = round(t + 0.2, 3)
qmp(34.96, "WATCHDOG", {"action": "reset"})
qmp(34.97, "RESET", {"guest": False, "reason": "watchdog"})

# ---- boot C in NAIVE mode (mode file written before the kill); target clock = t - 37.0
C = 37.0
PREV_C = "WATCHDOG: no last words (supervisor could not run)"
add(40.40, "console", "Startup: x86_64 (SYNTHETIC fixture line)")
add(40.55, "console", "Welcome to QNX 8.0 (SYNTHETIC fixture line)")
add(41.30, "console", "honestwd: boot Tue Dec 15 00:00:41 UTC 2026 mode=naive backend=esb")
add(41.50, "console", drv(41.50 - C, "esb: found 8086:25ab at bdf 0x20, BAR0 mem 0xfebf1000 size 16, boot cause WATCHDOG"))
add(41.51, "console", drv(41.51 - C, "/dev/wdt0 ready (disarmed until an owner sends START)"))
add(41.60, "console", hw(41.60 - C, "BOOT previous reset: " + PREV_C))
add(41.62, "console", hw(41.62 - C, "ARMED hardware watchdog: Intel 6300ESB (PCI), timeout 3000 ms, mode NAIVE "
                                     "(kicks on a timer), period 100 ms, max 3 restarts/60 s"))
for i, (n, hz, dl) in enumerate(TASKS):
    add(41.63 + i * 0.01, "console", hw(41.63 + i * 0.01 - C, "SPAWN %s pid %d deadline %d ms rate %d Hz" % (n, 4101 + i, dl, hz)))
    add(41.80 + i * 0.02, "console", hw(41.80 + i * 0.02 - C, "HEALTHY %s (progress 1)" % n))
    st[n].update(state="HEALTHY", pid=4101 + i, base=41.8, frozen=None, restarts=0)
add(46.00, "console", hw(46.00 - C, "MARK FAULT hang ctrl (from pid 4190)"))
t = 42.0
while t < 60.0:
    if t >= 46.0 and st["ctrl"]["frozen"] is None:
        st["ctrl"]["frozen"] = 46.0
    if t >= 46.3:
        st["ctrl"]["state"] = "STALLED"           # computed, but NAIVE never acts on it
    wdtop(t, t - C, int((t - 41.7) * 10), 0, ((t * 7.3) % 1) * 100 + 3.0, 2, PREV_C, 0, mode="naive")
    t = round(t + 0.2, 3)

recs.sort(key=lambda r: r["mono"])
with open(OUT, "w", encoding="utf-8") as f:
    for r in recs:
        f.write(json.dumps(r) + "\n")
print("wrote %d SYNTHETIC records to %s" % (len(recs), OUT))
