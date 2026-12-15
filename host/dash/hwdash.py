#!/usr/bin/env python3
"""hwdash — host-side dashboard for Honest Watchdog (Python 3 stdlib only).

Modes (exactly one):
  --live    [--vm DIR] [--run-id ID]  spawn `tools/qnx/tssh.sh /data/hw/wdtop -j`
                                      and tail <vm>/output/qemu.out; record every
                                      line with host time to evidence/runs/<id>/
  --replay  RUN_DIR [--speed X]       replay a recorded run at its recorded timing
  --fixture                           replay the SYNTHETIC dev fixture (layout only)
  [--qmp SOCK]                        live: also record QEMU QMP events (WATCHDOG, RESET)
  [--film]                            larger type for video capture (or open /?scale=film)
  --selftest                          parse the fixture + sample lines, exit 0/1

Serves one static page on http://127.0.0.1:<port> (default 8765) with
Server-Sent Events at /events and a JSON snapshot at /api/state.

Honesty: every record carries its source (wdtop | console | host) and the host
receive time. Records are never invented in --live; the page derives STALE /
TARGET SILENT from the stream clock, never from a guess.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
PAGE = os.path.join(HERE, "static", "index.html")
FIXTURE = os.path.join(HERE, "fixtures", "SYNTHETIC-stream.jsonl")
TSSH = os.path.join(REPO, "tools", "qnx", "tssh.sh")
SOURCE_LABEL = "QNX 8.0 · QEMU x86_64 · 1 vCPU · emulated Intel 6300ESB"

WDTOP_SILENCE_KILL_S = 5.0   # restart the ssh link if wdtop is silent this long
BOOT_DEDUP_S = 15.0          # boot triggers within this window are one boot
DEFAULT_DEADLINES = {"ctrl": 300, "sensor": 500, "comms": 1000}  # target/image/autostart.sh
HW_BACKEND_CHIP = {"i6300esb": "Intel 6300ESB (PCI 8086:25ab)", "ib700": "IB700 (ISA)"}


def utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ----------------------------------------------------------------- parsing --
# Fallback only: older wdtop builds printed these strings with %s (no escaping).
_REPAIR_RES = [re.compile(r'("prev_reset":")(.*?)(","(?:reason|tasks)":)', re.S),
               re.compile(r'("reason":")(.*?)(","tasks":\[)', re.S)]


def _repair(line):
    for rx in _REPAIR_RES:
        m = rx.search(line)
        if m:
            fixed = json.dumps(m.group(2))[1:-1]
            line = line[:m.start(2)] + fixed + line[m.end(2):]
    return line


def parse_wdtop(line: str):
    """Parse one `wdtop -j` line. Returns (dict, None) or (None, error).

    Current wdtop emits valid JSON (escaped prev_reset/reason, hw_backend,
    per-task deadline_ms). For older builds that printed prev_reset/reason
    unescaped, the line is repaired by re-escaping just those fields."""
    line = line.strip()
    if not line.startswith("{"):
        return None, "not a JSON object"
    try:
        obj = json.loads(line)
    except ValueError:
        try:
            obj = json.loads(_repair(line))
            obj["_repaired"] = True
        except ValueError:
            return None, "bad JSON (repair failed)"
    if not isinstance(obj, dict) or "t" not in obj or "supervisor" not in obj:
        return None, "missing t/supervisor"
    if not isinstance(obj.get("tasks", []), list):
        return None, "tasks not a list"
    return obj, None


_CON_RE = re.compile(r"\[(honestwd|wdtd)\s+(\d+\.\d+)\]\s?(.*)$")
_HW_KINDS = [
    ("BOOT previous reset:", "BOOT"), ("ARMED", "ARMED"), ("SPAWN", "SPAWN"),
    ("REGISTER", "REGISTER"), ("HEALTHY", "HEALTHY"), ("DETECT", "DETECT"),
    ("RESTART", "RESTART"), ("EXIT", "EXIT"), ("DISCONNECT", "DISCONNECT"),
    ("ESCALATE", "ESCALATE"), ("WITHHOLD", "WITHHOLD"), ("NO-KICK", "NOKICK"),
    ("KICK resumed", "KICK_RESUMED"), ("KICK refused", "KICK_REFUSED"),
    ("MARK", "MARK"), ("REJECT", "REJECT"), ("JOURNAL", "JOURNAL"),
]
_TASK_RE = re.compile(r"^(?:DETECT|RESTART|EXIT|DISCONNECT|HEALTHY|SPAWN|REGISTER)\s+([A-Za-z0-9_]+)")
_SPAWN_RE = re.compile(r"^SPAWN\s+(\S+)\s+pid\s+-?\d+\s+deadline\s+(\d+)\s+ms")


def parse_console(line: str) -> dict:
    """Classify one serial-console line. Ordinary QNX output -> kind OTHER."""
    s = line.rstrip("\r\n")
    m = _CON_RE.search(s)
    if not m:
        if s.startswith("honestwd: boot"):
            return {"kind": "AUTOSTART", "proc": "autostart", "text": s}
        return {"kind": "OTHER", "proc": None, "text": s}
    proc, tt, text = m.group(1), float(m.group(2)), m.group(3).strip()
    ev = {"proc": proc, "tt": tt, "text": text}
    if proc == "wdtd":
        if text.endswith("ready (disarmed until an owner sends START)") or re.search(r"/dev/wdt\d+ ready", text):
            ev["kind"] = "DRV_READY"
        elif text.startswith("ARMED"):
            ev["kind"] = "DRV_ARMED"
        elif text.startswith("esb: found") or text.startswith("ib700: ports"):
            ev["kind"] = "DRV_FOUND"
        elif text.startswith("owner closed"):
            ev["kind"] = "DRV_OWNER_CLOSED"
        else:
            ev["kind"] = "DRV_OTHER"
        return ev
    ev["kind"] = "HW_OTHER"
    for prefix, kind in _HW_KINDS:
        if text.startswith(prefix):
            ev["kind"] = kind
            break
    t = _TASK_RE.match(text)
    if t:
        ev["task"] = t.group(1).rstrip(":")
    if ev["kind"] == "BOOT":
        ev["prev_reset"] = text[len("BOOT previous reset:"):].strip()
    if ev["kind"] == "MARK" and text.startswith("MARK FAULT"):
        ev["kind"] = "FAULT"
    sp = _SPAWN_RE.match(text)
    if sp:
        ev["deadline_ms"] = int(sp.group(2))
    return ev


# ------------------------------------------------------------- derivation --
class Derive:
    """Stream-time state that the page needs but cannot see from one line:
    new-boot detection, chip identity, per-task deadlines, fault->reset timing."""

    def __init__(self):
        self.last_boot_mono = None
        self.boot_no = 0
        self.prev_reset = None
        self.chip = None
        self.deadlines = dict(DEFAULT_DEADLINES)
        self.deadline_src = "autostart.sh defaults"
        self.last_data_mono = None      # last wdtop or tagged console line
        self.last_wdtop_t = None
        self.withhold_mono = None
        self._stop_to_fire = None
        self.fired_mono = None
        self.reset_mono = None

    def _boot(self, mono, trigger, prev=None):
        out = []
        if self.last_boot_mono is not None and mono - self.last_boot_mono < BOOT_DEDUP_S:
            if prev is not None:
                self.prev_reset = prev
                out.append({"type": "boot_update", "mono": mono, "boot_no": self.boot_no, "prev_reset": prev})
            return out
        self.boot_no += 1
        self.last_boot_mono = mono
        if prev is not None:
            self.prev_reset = prev
        b = {"type": "boot", "mono": mono, "boot_no": self.boot_no, "trigger": trigger,
             "prev_reset": prev}
        if self.last_data_mono is not None:
            b["silence_s"] = round(mono - self.last_data_mono, 3)
        if self.withhold_mono is not None and mono - self.withhold_mono < 300:
            b["withhold_to_boot_s"] = round(mono - self.withhold_mono, 3)
        if self.fired_mono is not None and mono - self.fired_mono < 300 and self._stop_to_fire is not None:
            b["stop_to_fire_s"] = self._stop_to_fire
        self.withhold_mono = None
        out.append(b)
        return out

    def feed(self, rec, parsed):
        """Returns a list of derived messages (never persisted; recomputed on replay)."""
        mono, out = rec["mono"], []
        if rec["src"] == "qmp" and parsed:
            ev = parsed.get("event")
            if ev == "WATCHDOG":
                self.fired_mono = mono
                self._stop_to_fire = (round(mono - self.withhold_mono, 3)
                                      if self.withhold_mono is not None and mono - self.withhold_mono < 60 else None)
                out.append({"type": "hw_fired", "mono": mono, "action": (parsed.get("data") or {}).get("action"),
                            "stop_to_fire_s": self._stop_to_fire})
            elif ev == "RESET":
                self.reset_mono = mono
                out.append({"type": "hw_reset", "mono": mono, "data": parsed.get("data")})
            return out
        if rec["src"] == "console" and parsed and parsed.get("kind") == "ARMED" and self.reset_mono is not None:
            out.append({"type": "service", "mono": mono, "reset_to_armed_s": round(mono - self.reset_mono, 3)})
            self.reset_mono = None
        if rec["src"] == "wdtop" and parsed:
            chip = HW_BACKEND_CHIP.get(parsed.get("hw_backend"))
            if chip and chip != self.chip:
                self.chip = chip
                out.append({"type": "chip", "mono": mono, "chip": chip, "src": "wdtop hw_backend"})
            dls = {t_.get("name"): t_.get("deadline_ms") for t_ in parsed.get("tasks", [])
                   if isinstance(t_, dict) and isinstance(t_.get("deadline_ms"), int) and t_.get("deadline_ms") > 0}
            if dls and (self.deadline_src != "wdtop deadline_ms" or
                        any(self.deadlines.get(k) != v for k, v in dls.items())):
                self.deadlines.update(dls)
                self.deadline_src = "wdtop deadline_ms"
                out.append({"type": "deadlines", "mono": mono, "deadlines": dict(self.deadlines),
                            "src": self.deadline_src})
            t = parsed.get("t")
            if isinstance(t, (int, float)) and self.last_wdtop_t is not None and t < self.last_wdtop_t - 2.0:
                out += self._boot(mono, "wdtop target clock restarted (%.1f s -> %.1f s)" % (self.last_wdtop_t, t))
            if isinstance(t, (int, float)):
                self.last_wdtop_t = t
            self.last_data_mono = mono
        elif rec["src"] == "console" and parsed:
            k = parsed["kind"]
            if k == "AUTOSTART":
                out += self._boot(mono, "autostart line on serial console")
            elif k == "DRV_READY":
                out += self._boot(mono, "wdtd /dev/wdt0 ready")
            elif k == "BOOT":
                out += self._boot(mono, "honestwd BOOT line", parsed.get("prev_reset", ""))
            elif k == "DRV_FOUND" and not self.chip:
                self.chip = "Intel 6300ESB (PCI 8086:25ab)" if "8086:25ab" in parsed["text"] else "IB700 (ISA)"
                out.append({"type": "chip", "mono": mono, "chip": self.chip})
            elif k == "ARMED" and "Intel 6300ESB" in parsed["text"] and not self.chip:
                self.chip = "Intel 6300ESB (PCI 8086:25ab)"
                out.append({"type": "chip", "mono": mono, "chip": self.chip})
            elif k == "SPAWN" and "deadline_ms" in parsed and parsed.get("task") \
                    and self.deadline_src != "wdtop deadline_ms":
                self.deadlines[parsed["task"]] = parsed["deadline_ms"]
                self.deadline_src = "SPAWN lines on serial console"
                out.append({"type": "deadlines", "mono": mono, "deadlines": dict(self.deadlines),
                            "src": self.deadline_src})
            elif k in ("WITHHOLD", "DRV_OWNER_CLOSED"):
                self.withhold_mono = mono
            if parsed.get("proc") in ("honestwd", "wdtd"):
                self.last_data_mono = mono
        return out


# -------------------------------------------------------------------- hub --
class Hub:
    """Ordered ingest -> parse -> derive -> broadcast to SSE subscribers."""

    def __init__(self, meta, clock):
        self.meta = meta
        self.clock = clock               # () -> stream time (host monotonic or replay virtual)
        self.lock = threading.Lock()
        self.subs = []
        self.derive = Derive()
        self.last_wdtop = None
        self.backlog = collections.deque(maxlen=60)   # console/host/derived for late joiners
        self.counts = collections.Counter()
        self.sink = None                 # live: callable(rec) that persists

    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            q.put({"type": "meta", **self.meta})
            q.put(self.clock_msg())
            for m in list(self.backlog):
                q.put(dict(m, backfill=True))
            if self.last_wdtop:
                q.put(dict(self.last_wdtop, backfill=True))
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    def _send(self, msg):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except queue.Full:            # a stuck client: drop it, never block ingest
                self.subs.remove(q)

    def clock_msg(self):
        return {"type": "clock", "stream_t": self.clock(), "host_utc": utc_iso(),
                "ended": bool(self.meta.get("ended"))}

    def tick(self):
        with self.lock:
            self._send(self.clock_msg())

    def broadcast(self, msg):
        with self.lock:
            self._send(msg)

    def ingest(self, rec):
        with self.lock:
            if self.sink:
                self.sink(rec)
            self.counts[rec["src"]] += 1
            msg = {"type": "rec", "src": rec["src"], "mono": rec["mono"], "utc": rec["utc"], "line": rec["line"]}
            parsed = None
            if rec["src"] == "wdtop":
                parsed, err = parse_wdtop(rec["line"])
                if parsed is not None:
                    msg["wd"] = parsed
                else:
                    msg["parse_error"] = err
                    self.counts["wdtop_parse_error"] += 1
            elif rec["src"] == "console":
                parsed = parse_console(rec["line"])
                msg["ev"] = parsed
            elif rec["src"] == "qmp":
                try:
                    q = json.loads(rec["line"])
                    parsed = {"event": q.get("event"), "data": q.get("data")} if isinstance(q, dict) else None
                except ValueError:
                    parsed = None
                msg["qmp"] = parsed
            for d in self.derive.feed(rec, parsed):
                self.backlog.append(d)
                self._send(d)
            if rec["src"] == "wdtop" and parsed is not None:
                self.last_wdtop = msg
            elif rec["src"] in ("host", "qmp") or (parsed and parsed.get("kind") not in ("OTHER",)):
                self.backlog.append(msg)
            self._send(msg)

    def state(self):
        d = self.derive
        with self.lock:
            return {"meta": self.meta, "stream_t": self.clock(), "host_utc": utc_iso(),
                    "counts": dict(self.counts), "subscribers": len(self.subs),
                    "last_wdtop": self.last_wdtop, "boot_no": d.boot_no, "prev_reset": d.prev_reset,
                    "chip": d.chip, "deadlines": d.deadlines}


# ------------------------------------------------------------------- live --
class Recorder:
    def __init__(self, run_dir, meta):
        os.makedirs(run_dir, exist_ok=True)
        self.stream = open(os.path.join(run_dir, "stream.jsonl"), "a", buffering=1, encoding="utf-8")
        self.console = open(os.path.join(run_dir, "console.log"), "a", buffering=1, encoding="utf-8")
        self.qmp = open(os.path.join(run_dir, "qmp.jsonl"), "a", buffering=1, encoding="utf-8")
        self.seq = 0
        with open(os.path.join(run_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)

    def write(self, rec):
        self.seq += 1
        rec["seq"] = self.seq
        self.stream.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if rec["src"] == "console":
            self.console.write("%s %.6f | %s\n" % (rec["utc"], rec["mono"], rec["line"]))
        elif rec["src"] == "qmp":          # same shape as host/bench/bench.py qmp.jsonl
            try:
                q = json.loads(rec["line"])
            except ValueError:
                q = {"raw": rec["line"]}
            self.qmp.write(json.dumps(dict({"host_mono": round(rec["mono"], 4), "utc": rec["utc"]}, **q)) + "\n")

    def close(self):
        self.stream.close()
        self.console.close()
        self.qmp.close()


def mkrec(src, line):
    return {"mono": time.monotonic(), "utc": utc_iso(), "src": src, "line": line}


def wdtop_link(hub, stop, cmd):
    """Run `tssh.sh /data/hw/wdtop -j`; restart with backoff on exit/unreachable.
    A watchdog kills the link if no line arrives for WDTOP_SILENCE_KILL_S
    (an ssh through QEMU user-mode NAT can hang forever after a guest reset)."""
    backoff = 1.0
    while not stop.is_set():
        started = time.monotonic()
        hub.ingest(mkrec("host", "wdtop link: starting `%s`" % " ".join(cmd)))
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 start_new_session=True, bufsize=1, universal_newlines=True, errors="replace")
        except OSError as e:
            hub.ingest(mkrec("host", "wdtop link: cannot start: %s" % e))
            stop.wait(5.0)
            continue
        CHILDREN.add(p)
        last = [time.monotonic()]

        def pump_err():
            for ln in p.stderr:
                ln = ln.rstrip("\n")
                if ln:
                    hub.ingest(mkrec("host", "wdtop link stderr: " + ln[:300]))

        def guard():
            while p.poll() is None and not stop.is_set():
                if time.monotonic() - last[0] > WDTOP_SILENCE_KILL_S:
                    hub.ingest(mkrec("host", "wdtop link: no line for %.0f s, killing ssh" % WDTOP_SILENCE_KILL_S))
                    kill_group(p)
                    return
                stop.wait(0.5)
            if stop.is_set():
                kill_group(p)

        threading.Thread(target=pump_err, daemon=True).start()
        threading.Thread(target=guard, daemon=True).start()
        for ln in p.stdout:
            last[0] = time.monotonic()
            ln = ln.rstrip("\n")
            if ln:
                hub.ingest(mkrec("wdtop", ln))
        rc = p.wait()
        CHILDREN.discard(p)
        if stop.is_set():
            break
        if time.monotonic() - started > 10:
            backoff = 1.0
        hub.ingest(mkrec("host", "wdtop link: exited rc=%s after %.1f s; retry in %.0f s"
                         % (rc, time.monotonic() - started, backoff)))
        stop.wait(backoff)
        backoff = min(backoff * 2, 8.0)


CHILDREN = set()   # live wdtop link processes, killed on shutdown


def kill_group(p):
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def console_tail(hub, stop, path):
    """Tail QEMU's serial file from its current end; survives absence,
    truncation and replacement. Polls at 10 Hz (no busy loop)."""
    f, ino, pos, buf, announced = None, None, 0, b"", False
    while not stop.is_set():
        if f is None:
            try:
                f = open(path, "rb")
                st = os.fstat(f.fileno())
                ino = st.st_ino
                if not announced:
                    f.seek(0, os.SEEK_END)          # start at the current end
                    announced = True
                    hub.ingest(mkrec("host", "console tail: following %s from byte %d" % (path, f.tell())))
                else:
                    hub.ingest(mkrec("host", "console tail: reopened %s (new file)" % path))
                pos = f.tell()
            except OSError:
                if not announced:
                    hub.ingest(mkrec("host", "console tail: %s not present yet; waiting" % path))
                    announced = True
                f = None
                stop.wait(1.0)
                continue
        chunk = f.read(65536)
        if chunk:
            pos += len(chunk)
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for ln in lines:
                s = ln.decode("utf-8", "replace").rstrip("\r")
                if s.strip():
                    hub.ingest(mkrec("console", s))
            if len(buf) > 8192:                      # unterminated garbage: flush it
                hub.ingest(mkrec("console", buf.decode("utf-8", "replace")))
                buf = b""
            continue
        try:
            st = os.stat(path)
            if st.st_ino != ino or st.st_size < pos:
                f.close()
                f, buf = None, b""
                if st.st_size < pos and st.st_ino == ino:
                    f = open(path, "rb")
                    pos = 0
                    hub.ingest(mkrec("host", "console tail: file truncated; reading from start"))
                continue
        except OSError:
            pass
        stop.wait(0.1)
    if f:
        f.close()


def qmp_link(hub, stop, path):
    """Record QEMU QMP events with host time. QMP accepts one client at a time
    (host/bench/bench.py may hold it): on refusal, note it softly and retry."""
    delay, noted = 5.0, None
    while not stop.is_set():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(3.0)
            s.connect(path)
            f = s.makefile("rwb", buffering=0)
            greet = f.readline()
            if not greet:
                raise OSError("no QMP greeting (another client connected?)")
            f.write(b'{"execute":"qmp_capabilities"}\n')
            s.settimeout(1.0)
            hub.ingest(mkrec("host", "qmp: connected to %s" % path))
            noted = None
            buf = b""
            while not stop.is_set():
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    raise OSError("QMP socket closed (QEMU exited?)")
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    try:
                        msg = json.loads(ln)
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and "event" in msg:
                        hub.ingest(mkrec("qmp", json.dumps(msg, separators=(",", ":"))))
        except OSError as e:
            why = str(e) or e.__class__.__name__
            if why != noted:
                hub.ingest(mkrec("host", "qmp: not connected (%s); dashboard continues without QEMU events, retrying every %.0f s"
                                 % (why, delay)))
                noted = why
        finally:
            s.close()
        stop.wait(delay)


# ----------------------------------------------------------------- replay --
def load_stream(path):
    recs = []
    with open(path, encoding="utf-8") as f:
        for n, ln in enumerate(f, 1):
            ln = ln.strip()
            if not ln:
                continue
            try:
                r = json.loads(ln)
            except ValueError:
                sys.stderr.write("%s:%d: skipped unparsable record\n" % (path, n))
                continue
            if all(k in r for k in ("mono", "src", "line")):
                r.setdefault("utc", "")
                recs.append(r)
    qpath = os.path.join(os.path.dirname(path), "qmp.jsonl")
    if os.path.exists(qpath) and not any(r["src"] == "qmp" for r in recs):
        with open(qpath, encoding="utf-8") as f:      # e.g. a bench run: merge QEMU events by host time
            for ln in f:
                try:
                    q = json.loads(ln)
                    mono = float(q.pop("host_mono"))
                except (ValueError, KeyError, TypeError):
                    continue
                utc = q.pop("utc", "")
                recs.append({"mono": mono, "utc": utc, "src": "qmp", "line": json.dumps(q, separators=(",", ":"))})
    recs.sort(key=lambda r: (r["mono"], r.get("seq", 0)))
    return recs


class ReplayClock:
    def __init__(self, t0, speed):
        self.t0, self.speed = t0, speed
        self.h0 = time.monotonic()
        self.frozen = None

    def __call__(self):
        if self.frozen is not None:
            return self.frozen
        return self.t0 + (time.monotonic() - self.h0) * self.speed

    def rebase(self, t0):
        self.t0, self.h0, self.frozen = t0, time.monotonic(), None


def replay(hub, stop, recs, clock, speed, loop):
    offset, n = 0.0, 0
    if not recs:
        hub.meta["ended"] = True
        return
    span = recs[-1]["mono"] - recs[0]["mono"]
    while not stop.is_set():
        n += 1
        clock.rebase(recs[0]["mono"] + offset)
        if n > 1:                       # a fixture loop is a fresh scenario, not a reboot
            with hub.lock:
                hub.derive = Derive()
                hub.last_wdtop = None
                hub.backlog.clear()
                hub._send({"type": "loop", "n": n})
            hub.ingest({"mono": clock(), "utc": "", "src": "host",
                        "line": "SYNTHETIC fixture restarted (loop %d)" % n})
        for r in recs:
            target = clock.h0 + (r["mono"] + offset - clock.t0) / speed
            delay = target - time.monotonic()
            if delay > 0 and stop.wait(delay):
                return
            rr = dict(r)
            rr["mono"] = r["mono"] + offset
            hub.ingest(rr)
        if not loop:
            clock.frozen = recs[-1]["mono"] + offset
            hub.meta["ended"] = True
            hub.broadcast({"type": "end", "mono": clock.frozen})
            return
        if stop.wait(3.0 / speed):
            return
        offset += span + 3.0 + 1.0


# ------------------------------------------------------------------- http --
def make_handler(hub):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "hwdash/1"

        def log_message(self, fmt, *a):
            pass

        def _body(self, code, ctype, data):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with open(PAGE, "rb") as f:
                    self._body(200, "text/html; charset=utf-8", f.read())
            elif path == "/api/state":
                self._body(200, "application/json", json.dumps(hub.state()).encode())
            elif path == "/events":
                self.sse()
            else:
                self._body(404, "text/plain", b"not found\n")

        def sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            q = hub.subscribe()
            try:
                self.wfile.write(b"retry: 1000\n\n")
                while True:
                    try:
                        m = q.get(timeout=5.0)
                    except queue.Empty:
                        if q not in hub.subs:
                            return
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    self.wfile.write(("data: " + json.dumps(m, ensure_ascii=False) + "\n\n").encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)
    return H


def serve(hub, port, stop, workers):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(hub))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()

    def ticker():
        while not stop.wait(0.25):
            hub.tick()
    threading.Thread(target=ticker, daemon=True).start()
    for w in workers:
        threading.Thread(target=w, daemon=True).start()
    print("hwdash: %s mode, run %s -> http://127.0.0.1:%d" % (hub.meta["mode"], hub.meta["run_id"], port), flush=True)

    def on_sig(*_):
        stop.set()
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)
    while not stop.wait(0.5):
        pass
    srv.shutdown()
    for p in list(CHILDREN):
        kill_group(p)
    time.sleep(0.3)


# --------------------------------------------------------------- selftest --
def selftest():
    fails = []

    def check(cond, what):
        if not cond:
            fails.append(what)

    recs = load_stream(FIXTURE)
    check(len(recs) > 50, "fixture has records")
    check(all(r.get("synthetic") for r in recs), "every fixture record is marked synthetic")
    hub = Hub({"mode": "selftest", "run_id": "selftest"}, time.monotonic)
    derived = []
    orig = hub._send
    hub._send = lambda m: (derived.append(m) if m.get("type") not in ("rec", "clock") else None, orig(m))
    for r in recs:
        hub.ingest(r)
    check(hub.counts["wdtop"] > 20 and hub.counts["wdtop_parse_error"] == 0, "wdtop lines parse")
    kinds = collections.Counter()
    for r in recs:
        if r["src"] == "console":
            kinds[parse_console(r["line"])["kind"]] += 1
    for k in ("FAULT", "DETECT", "RESTART", "ESCALATE", "WITHHOLD", "BOOT", "DRV_READY", "ARMED"):
        check(kinds[k] > 0, "console kind %s present" % k)
    boots = [d for d in derived if d["type"] == "boot"]
    check(len(boots) == 2, "two new boots derived (got %d)" % len(boots))
    check(hub.derive.prev_reset and hub.derive.prev_reset.startswith("WATCHDOG:"), "prev_reset is WATCHDOG")
    check(boots and boots[0].get("withhold_to_boot_s", 0) > 0, "withhold->boot measured")
    fired = [d for d in derived if d["type"] == "hw_fired"]
    check(len(fired) == 2 and all(f_.get("action") == "reset" for f_ in fired), "QMP WATCHDOG events derived")
    check(all(f_.get("stop_to_fire_s") and 0 < f_["stop_to_fire_s"] < 10 for f_ in fired), "kicks stopped -> WATCHDOG measured")
    check(boots and boots[0].get("stop_to_fire_s"), "boot carries stop->fire")
    check(len([d for d in derived if d["type"] == "service"]) == 2, "QEMU RESET -> ARMED measured")
    check(hub.counts["qmp"] == 4, "qmp records ingested")
    wds = [parse_wdtop(r["line"])[0] for r in recs if r["src"] == "wdtop"]
    check(any(w_["mode"] == "naive" and any(t_["state"] == "STALLED" for t_ in w_["tasks"]) for w_ in wds),
          "fixture has a naive-mode stall for the WATCHDOG STILL FED verdict")
    check(any(w_["supervisor"] == "STALE" for w_ in wds), "fixture has supervisor STALE frames")
    check(hub.derive.chip and "6300ESB" in hub.derive.chip, "chip from wdtop hw_backend")
    check(hub.derive.deadline_src == "wdtop deadline_ms" and hub.derive.deadlines.get("ctrl") == 300,
          "deadlines from wdtop deadline_ms")
    esc = [parse_wdtop(r["line"])[0] for r in recs if r["src"] == "wdtop"]
    check(all(not w_.get("_repaired") for w_ in esc), "fixture wdtop lines are valid JSON without repair")
    check(any(w_["escalated"] == 1 and w_["reason"].startswith("ctrl: 3 restarts") for w_ in esc), "reason when escalated")
    # current wdtop: valid escaped JSON
    good = ('{"t":1.000,"supervisor":"LIVE","mode":"honest","escalated":1,"kicks":1,"withheld":0,"hw_armed":1,'
            '"hw_backend":"i6300esb","hw_timeout_ms":3000,"ms_since_kick":12.0,"boot_cause":2,'
            '"prev_reset":"WATCHDOG: say \\"hi\\"","reason":"ctrl: 3 restarts in 60s, still dying","tasks":[]}')
    w, err = parse_wdtop(good)
    check(w is not None and not w.get("_repaired") and w["prev_reset"] == 'WATCHDOG: say "hi"', "escaped JSON (%s)" % err)
    # fallback: older wdtop printed prev_reset/reason unescaped
    raw = ('{"t":1.000,"supervisor":"LIVE","mode":"honest","escalated":0,"kicks":1,"withheld":0,"hw_armed":1,'
           '"hw_timeout_ms":3000,"ms_since_kick":12.0,"boot_cause":2,"prev_reset":"WATCHDOG: say "hi" \\ ok",'
           '"reason":"x "y"","tasks":[]}')
    w, err = parse_wdtop(raw)
    check(w is not None and w["prev_reset"] == 'WATCHDOG: say "hi" \\ ok' and w["reason"] == 'x "y"',
          "unescaped prev_reset/reason repair (%s)" % err)
    raw_old = raw.replace(',"reason":"x "y""', '')
    w, err = parse_wdtop(raw_old)
    check(w is not None and w["prev_reset"] == 'WATCHDOG: say "hi" \\ ok', "old format without reason (%s)" % err)
    stale = '{"t":5.000,"supervisor":"STALE","mode":"?","escalated":0,"kicks":0,"withheld":0,"hw_armed":1,"hw_timeout_ms":3000,"ms_since_kick":2500.0,"boot_cause":1,"prev_reset":"","tasks":[]}'
    w, _ = parse_wdtop(stale)
    check(w is not None and w["supervisor"] == "STALE", "supervisor STALE line")
    ev = parse_console("[honestwd     12.345] DETECT ctrl: ctrl made no progress (progress age 312 ms, deadline 300 ms)")
    check(ev["kind"] == "DETECT" and ev["task"] == "ctrl" and ev["tt"] == 12.345, "DETECT parse")
    check(parse_console("[wdtd      3.513] /dev/wdt0 ready (disarmed until an owner sends START)")["kind"] == "DRV_READY", "wdtd ready parse")
    check(parse_console("Welcome to QNX")["kind"] == "OTHER", "ordinary console line")
    with open(PAGE, encoding="utf-8") as f:
        page = f.read()
    check_badges(page, check)
    check(not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", page), "page has no external src/href (no CDN)")
    check("@import" not in page and "fonts.googleapis" not in page, "page has no external fonts")
    for f_ in fails:
        print("FAIL:", f_)
    print("selftest: %d checks failed, %d records, console kinds %s" % (len(fails), len(recs), dict(kinds)))
    return 1 if fails else 0


def check_badges(page, check):
    """The header must never say LIVE outside --live with fresh data.
    Static check on the whole page, plus (if node is installed) the real
    statusBadges() function executed over every mode/state combination."""
    script = page[page.index("<script>"):page.index("</script>")]
    for m in re.finditer(r'"LIVE"', script):
        ctx = script[max(0, m.start() - 16):m.start()]
        allowed = re.search(r"[!=]==\s*$", ctx) or "(!stale && supOk) ?" in script[max(0, m.start() - 40):m.start()]
        check(allowed, "literal \"LIVE\" only in comparisons or the live branch (at ...%s)" % ctx.strip())
    m = re.search(r"/\*BADGES-BEGIN\*/(.*?)/\*BADGES-END\*/", script, re.S)
    check(m is not None, "statusBadges() block present")
    node = shutil.which("node") or shutil.which("nodejs")
    if not (m and node):
        print("selftest: node not found; badge logic checked statically only")
        return
    js = m.group(1) + r"""
let bad = [];
for (const mode of ["live", "replay", "fixture"]) for (const stale of [false, true]) for (const sup of [false, true])
  for (const silence of [null, 0.1, 3.2]) for (const ended of [false, true]) {
    const b = statusBadges(mode, stale, silence, sup, ended, "run-x");
    const live = b.some(x => /\bLIVE\b/.test(x.text));
    if (mode !== "live" && live) bad.push(mode + " stale=" + stale + ": " + JSON.stringify(b));
    if (mode === "live" && live !== (!stale && sup)) bad.push("live stale=" + stale + " sup=" + sup + ": " + JSON.stringify(b));
    if (mode !== "live" && !/REPLAY/.test(b[0].text)) bad.push(mode + ": first badge not REPLAY");
  }
console.log(JSON.stringify(bad));
"""
    try:
        out = subprocess.run([node, "-e", js], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                             universal_newlines=True)
        bad = json.loads(out.stdout.strip() or "null")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        check(False, "node badge check ran (%s)" % e)
        return
    check(bad == [], "badge never LIVE in replay/fixture; LIVE in live only when fresh (%s)" % bad)


# ------------------------------------------------------------------- main --
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--live", action="store_true")
    g.add_argument("--replay", metavar="RUN_DIR")
    g.add_argument("--fixture", action="store_true")
    g.add_argument("--selftest", action="store_true")
    ap.add_argument("--vm", default=os.path.expanduser("~/qnxvm/honest-watchdog"))
    ap.add_argument("--run-id")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--qmp", metavar="SOCK", help="live: QEMU QMP socket, e.g. <vm>/output/qmp.sock (optional)")
    ap.add_argument("--film", action="store_true", help="film scale: larger type, fewer details")
    ap.add_argument("--wdtop-cmd", help="dev/test only: shell command replacing `tssh.sh /data/hw/wdtop -j`")
    a = ap.parse_args()

    if a.selftest:
        return selftest()
    if a.speed <= 0:
        ap.error("--speed must be > 0")
    stop = threading.Event()

    if a.live:
        run_id = a.run_id or dt.datetime.now(dt.timezone.utc).strftime("live-%Y%m%dT%H%M%SZ")
        run_dir = os.path.join(REPO, "evidence", "runs", run_id)
        qemu_out = os.path.join(a.vm, "output", "qemu.out")
        cmd = ["/bin/sh", "-c", a.wdtop_cmd] if a.wdtop_cmd else [TSSH, "/data/hw/wdtop", "-j"]
        meta = {"mode": "live", "run_id": run_id, "source": SOURCE_LABEL, "speed": 1.0,
                "started_utc": utc_iso(), "vm": a.vm, "console": qemu_out, "wdtop_cmd": cmd,
                "clock": "host time.monotonic() at line receipt + UTC ISO"}
        meta["qmp"] = a.qmp
        meta["film"] = a.film
        hub = Hub(meta, time.monotonic)
        rec = Recorder(run_dir, meta)
        hub.sink = rec.write
        print("hwdash: recording to %s" % run_dir, flush=True)
        try:
            workers = [lambda: wdtop_link(hub, stop, cmd), lambda: console_tail(hub, stop, qemu_out)]
            if a.qmp:
                workers.append(lambda: qmp_link(hub, stop, a.qmp))
            serve(hub, a.port, stop, workers)
        finally:
            rec.close()
        return 0

    if a.fixture:
        recs = load_stream(FIXTURE)
        meta = {"mode": "fixture", "run_id": "SYNTHETIC-fixture", "source": SOURCE_LABEL + " (SYNTHETIC: not target data)",
                "speed": a.speed, "synthetic": True}
        loop = True
    else:
        run_dir = os.path.abspath(a.replay)
        path = os.path.join(run_dir, "stream.jsonl") if os.path.isdir(run_dir) else run_dir
        recs = load_stream(path)
        run_id = os.path.basename(os.path.dirname(path) if path.endswith("stream.jsonl") else path)
        try:
            with open(os.path.join(os.path.dirname(path), "meta.json"), encoding="utf-8") as f:
                run_id = json.load(f).get("run_id", run_id)
        except (OSError, ValueError):
            pass
        meta = {"mode": "replay", "run_id": run_id, "source": SOURCE_LABEL, "speed": a.speed,
                "records": len(recs), "synthetic": any(r.get("synthetic") for r in recs)}
        loop = False
    t0 = recs[0]["mono"] if recs else 0.0
    meta["t0"] = t0
    meta["film"] = a.film           # page shows replay times as +s from the first record
    clock = ReplayClock(t0, a.speed)
    hub = Hub(meta, clock)
    serve(hub, a.port, stop, [lambda: replay(hub, stop, recs, clock, a.speed, loop)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
