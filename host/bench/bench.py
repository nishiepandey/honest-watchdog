#!/usr/bin/env python3
"""Honest Watchdog bench (host side, Python 3.8+, stdlib only).

Drives real faults on the QNX 8.0 QEMU target over ssh and measures:
  detect_ms   fault MARK -> supervisor DETECT/EXIT/DISCONNECT   (target clock, one process)
  recover_ms  fault MARK -> task HEALTHY again                  (target clock)
  reset_ms    host inject -> QEMU WATCHDOG event (QMP)          (host clock)
  service_ms  QEMU RESET event -> supervisor ARMED on new boot  (host clock, console arrival)
Target and host clocks are never subtracted from each other.

Usage:
  bench.py [--vm ~/qnxvm/honest-watchdog] [--out evidence/bench/<run_id>]
           [--hang N] [--crash N] [--naive-secs S] [--crashloop N] [--runaway N] [--killsup N]
Holds no lock itself: the caller must hold ops/lock.py (QEMU is a heavy job).
"""
import argparse
import csv
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TSSH = os.path.join(REPO, "tools", "qnx", "tssh.sh")
BENCH_WINDOW_MS = 3000          # crash-loop window used for the bench (disclosed in env.json)
SPACING_S = BENCH_WINDOW_MS / 1000 + 0.5
LINE_RE = re.compile(r"\[(honestwd|wdtd)\s+([0-9.]+)\]\s+(\S+)\s*(.*)")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Console(threading.Thread):
    """Tails the QEMU serial log; stamps each line with host monotonic time."""

    def __init__(self, path, sink):
        super().__init__(daemon=True)
        self.path, self.sink = path, sink
        self.lines = []          # (host_mono, text)
        self.lock = threading.Lock()

    def run(self):
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            buf = b""
            while True:
                chunk = f.read(65536)
                if not chunk:
                    time.sleep(0.01)
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    text = raw.decode("utf-8", "replace").rstrip("\r")
                    now = time.monotonic()
                    with self.lock:
                        self.lines.append((now, text))
                    self.sink.write(json.dumps({"host_mono": round(now, 4), "utc": utc(), "line": text}) + "\n")
                    self.sink.flush()

    def since(self, idx):
        with self.lock:
            return self.lines[idx:]

    def mark(self):
        with self.lock:
            return len(self.lines)

    def wait_for(self, pattern, start_idx, timeout):
        rx = re.compile(pattern)
        deadline = time.monotonic() + timeout
        i = start_idx
        while time.monotonic() < deadline:
            for k, (t, text) in enumerate(self.since(i)):
                if rx.search(text):
                    return t, text, i + k
            i = self.mark()
            time.sleep(0.01)
        return None


class QMP(threading.Thread):
    """Records QEMU events (WATCHDOG, RESET, ...) with host monotonic time."""

    def __init__(self, path, sink):
        super().__init__(daemon=True)
        self.path, self.sink = path, sink
        self.events = []
        self.lock = threading.Lock()
        self.ok = False

    def run(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.path)
        f = s.makefile("rwb", buffering=0)
        f.readline()  # greeting
        f.write(b'{"execute":"qmp_capabilities"}\n')
        self.ok = True
        for raw in f:
            now = time.monotonic()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "event" in msg:
                with self.lock:
                    self.events.append((now, msg["event"], msg))
                self.sink.write(json.dumps({"host_mono": round(now, 4), "utc": utc(), **msg}) + "\n")
                self.sink.flush()

    def wait_for(self, name, after, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                for t, ev, _ in self.events:
                    if ev == name and t >= after:
                        return t
            time.sleep(0.01)
        return None


def ssh(cmd, timeout=20):
    return subprocess.run([TSSH, cmd], capture_output=True, text=True, timeout=timeout)


def ssh_detached(cmd):
    # One detached local ssh per background job (QNX sshd waits for backgrounded children).
    return subprocess.Popen([TSSH, cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def thermal_ok(limit=83, resume=75):
    log = os.path.join(REPO, "ops", "thermal.log")
    waited = False
    while True:
        try:
            last = open(log).read().strip().splitlines()[-1]
            temp = int(re.search(r"x86_pkg_temp=(\d+)C", last).group(1))
        except Exception:
            return
        if temp < (resume if waited else limit):
            return
        if not waited:
            print(f"  thermal pause at {temp}C", flush=True)
        waited = True
        time.sleep(15)


def tgt(text):
    m = LINE_RE.search(text)
    return float(m.group(2)) if m else None


def wait_healthy(timeout=20):
    """Poll wdtop -j -1 until every task is HEALTHY."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = ssh("/data/hw/wdtop -j -1", timeout=8)
            d = json.loads(r.stdout.strip().splitlines()[-1])
            if d.get("supervisor") == "LIVE" and d["tasks"] and all(t["state"] == "HEALTHY" for t in d["tasks"]):
                return d
        except Exception:
            pass
        time.sleep(0.5)
    return None


def run_task_fault(con, kind, task, n, rows):
    for i in range(n):
        thermal_ok()
        if not wait_healthy():
            rows.append({"condition": kind, "run": i, "outcome": "not-healthy-before"})
            continue
        idx = con.mark()
        r = ssh(f"/data/hw/hwfault {kind} {task}")
        m = con.wait_for(rf"MARK FAULT {kind} {task}", idx, 5)
        d = con.wait_for(rf"(DETECT {task}|EXIT {task}|DISCONNECT {task})", idx, 5)
        h = con.wait_for(rf"HEALTHY {task}", d[2] if d else idx, 8)
        row = {"condition": kind, "run": i, "task": task, "rc": r.returncode}
        if m and d:
            row["detect_ms"] = round((tgt(d[1]) - tgt(m[1])) * 1000, 1)
            row["detect_line"] = d[1][-90:]
        if m and h:
            row["recover_ms"] = round((tgt(h[1]) - tgt(m[1])) * 1000, 1)
        row["outcome"] = "recovered" if h else "NOT-RECOVERED"
        rows.append(row)
        print(f"  {kind} #{i}: {row.get('detect_ms')} ms detect, {row.get('recover_ms')} ms recover", flush=True)
        time.sleep(SPACING_S)   # keep restarts outside the crash-loop window


def run_naive_hang(con, secs, rows, qmp):
    """Same hang under NAIVE mode: does the hardware ever fire?"""
    # The dog is armed with no way out, so switching mode = write the mode file and
    # let the hardware reset the machine after killing the supervisor.
    t0 = time.monotonic()
    i0 = con.mark()
    ssh("echo naive > /data/hw/mode; sync; sync; /data/hw/hwfault killsup")
    con.wait_for(r"ARMED hardware watchdog.*NAIVE", i0, 150)
    wait_healthy(30)
    idx = con.mark()
    t_inj = time.monotonic()
    ssh("/data/hw/hwfault hang ctrl")
    time.sleep(secs)
    st = json.loads(ssh("/data/hw/wdtop -j -1").stdout.strip().splitlines()[-1])
    wd = qmp.wait_for("WATCHDOG", t_inj, 0.1)
    ctrl = [t for t in st["tasks"] if t["name"] == "ctrl"][0]
    rows.append({"condition": "naive-hang", "run": 0, "task": "ctrl", "hang_secs": secs,
                 "ctrl_state": ctrl["state"], "ctrl_age_ms": ctrl["age_ms"], "kicks_total_since_arm": st["kicks"],
                 "hw_reset": bool(wd), "outcome": "hung-undetected" if not wd and ctrl["state"] != "HEALTHY" else "other"})
    print(f"  naive hang {secs}s: ctrl {ctrl['state']} age {ctrl['age_ms']} ms, hw_reset={bool(wd)}", flush=True)
    # back to honest via reboot (killing the naive supervisor would reset us)
    i1 = con.mark()
    ssh("echo honest > /data/hw/mode; sync; sync; /data/hw/hwfault killsup")
    con.wait_for(r"ARMED hardware watchdog.*HONEST", i1, 150)
    return t0


def reboot_with(con, setup_cmd, expect, timeout=150):
    """Apply a config change: the dog is armed with no way out, so kill the
    supervisor and let the hardware reset the machine into the new config."""
    i0 = con.mark()
    ssh(f"{setup_cmd}; sync; sync; /data/hw/hwfault killsup")
    return con.wait_for(expect, i0, timeout)


def run_reset(con, qmp, kind, n, rows):
    for i in range(n):
        thermal_ok()
        if not wait_healthy(60):
            rows.append({"condition": kind, "run": i, "outcome": "not-healthy-before"})
            continue
        idx = con.mark()
        t_inj = time.monotonic()
        if kind == "crashloop":
            ssh("/data/hw/hwfault crashloop ctrl")
        elif kind == "runaway":
            ssh_detached("/data/hw/hwfault runaway")
        elif kind == "killsup":
            ssh("/data/hw/hwfault killsup")
        t_wd = qmp.wait_for("WATCHDOG", t_inj, 60)
        t_rs = qmp.wait_for("RESET", t_inj, 60)
        armed = con.wait_for(r"ARMED hardware watchdog", idx, 120)
        boot = con.wait_for(r"BOOT previous reset: (.*)", idx, 120)
        row = {"condition": kind, "run": i}
        if t_wd:
            row["reset_ms"] = round((t_wd - t_inj) * 1000, 1)
        if t_rs and armed:
            row["service_ms"] = round((armed[0] - t_rs) * 1000, 1)
        if boot:
            row["prev_reset"] = boot[1].split("BOOT previous reset: ", 1)[-1][:80]
        row["outcome"] = "hw-reset+service" if (t_wd and armed) else "FAILED"
        rows.append(row)
        print(f"  {kind} #{i}: reset {row.get('reset_ms')} ms, service {row.get('service_ms')} ms, prev={row.get('prev_reset')}", flush=True)
        ssh("/data/hw/hwfault clear")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vm", default=os.path.expanduser("~/qnxvm/honest-watchdog"))
    ap.add_argument("--out")
    ap.add_argument("--hang", type=int, default=20)
    ap.add_argument("--crash", type=int, default=20)
    ap.add_argument("--spin", type=int, default=10)
    ap.add_argument("--naive-secs", type=int, default=30)
    ap.add_argument("--crashloop", type=int, default=5)
    ap.add_argument("--runaway", type=int, default=5)
    ap.add_argument("--killsup", type=int, default=5)
    a = ap.parse_args()
    run_id = "bench-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = a.out or os.path.join(REPO, "evidence", "bench", run_id)
    os.makedirs(out, exist_ok=True)
    con = Console(os.path.join(a.vm, "output", "qemu.out"), open(os.path.join(out, "console.jsonl"), "a"))
    qmp = QMP(os.path.join(a.vm, "output", "qmp.sock"), open(os.path.join(out, "qmp.jsonl"), "a"))
    con.start()
    qmp.start()
    time.sleep(0.5)
    env = {"run_id": run_id, "started_utc": utc(), "where": "QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU), emulated Intel 6300ESB",
           "host": os.uname().release, "qmp_connected": qmp.ok, "args": vars(a)}
    env["target_uname"] = ssh("uname -a").stdout.strip()
    env["binaries"] = ssh("cd /data/hw && ls -l").stdout
    json.dump(env, open(os.path.join(out, "env.json"), "w"), indent=1)
    rows = []
    print(f"run {run_id} -> {out}", flush=True)
    print(f"  configuring crash-loop window {BENCH_WINDOW_MS} ms (reset into new config)", flush=True)
    if not reboot_with(con, f"echo {BENCH_WINDOW_MS} > /data/hw/window; echo honest > /data/hw/mode",
                       rf"POLICY crash-loop = \d+ restarts within {BENCH_WINDOW_MS} ms"):
        print("  could not configure the bench window; aborting", flush=True)
        return 1
    env["bench_config"] = {"window_ms": BENCH_WINDOW_MS, "spacing_s": SPACING_S, "hw_timeout_ms": 3000,
                           "period_ms": 100, "max_restarts": 3,
                           "tasks": "ctrl:300ms@100Hz sensor:500ms@50Hz comms:1000ms@10Hz"}
    if a.hang:
        run_task_fault(con, "hang", "ctrl", a.hang, rows)
    if a.crash:
        run_task_fault(con, "crash", "ctrl", a.crash, rows)
    if a.spin:
        run_task_fault(con, "spin", "ctrl", a.spin, rows)
    if a.naive_secs:
        run_naive_hang(con, a.naive_secs, rows, qmp)
    for kind in ("crashloop", "runaway", "killsup"):
        n = getattr(a, kind)
        if n:
            run_reset(con, qmp, kind, n, rows)
    print("  restoring default crash-loop window (reset)", flush=True)
    reboot_with(con, "rm -f /data/hw/window; echo honest > /data/hw/mode", r"POLICY crash-loop = \d+ restarts within 60000 ms")
    keys = sorted({k for r in rows for k in r})
    with open(os.path.join(out, "runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    env["finished_utc"] = utc()
    json.dump(env, open(os.path.join(out, "env.json"), "w"), indent=1)
    print(f"done: {len(rows)} rows -> {out}/runs.csv", flush=True)


if __name__ == "__main__":
    sys.exit(main())
