#!/usr/bin/env python3
"""Turn one recorded capture into film-ready video plus events.json (Honest Watchdog).

    python3 film/tools/build_take.py film/captures/CAP-03 --run evidence/runs/<run_id> [--split]

Inputs in the CAP dir:
  browser/            cdp_record.mjs output (frame_*.jpg, frames.jsonl with host_wall_ms)
  console.log + console.tim   (optional, --split) script(1) recording of `tail -F qemu.out`,
                      started at host wall ms written in console.start_ms
Outputs:
  dash.mp4            CFR 30 fps video of the dashboard, every frame shown for its true duration
  split.mp4           (--split) dashboard left 62 % + re-typeset console right 38 %, synced on host wall clock
  events.json         {event: seconds from the first browser frame}, from the run's stream.jsonl
                      (host receive time of each console line). compose_hw.py resolves "event:<name>±s" with it.
Never retimes anything: one input frame = its recorded duration. This is an encode: hold ops/lock.py.
"""
import argparse, datetime as dt, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
FF = ["taskset", "-c", "0", "nice", "-n", "10", "ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-filter_threads", "1"]
ENC = ["-threads", "1", "-c:v", "libx264", "-x264-params", "threads=1", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p"]

# console line (honestwd log, QNX boot) -> film event name. First match after the previous event wins.
PATTERNS = [
    ("fault_hang", r"MARK FAULT hang ctrl"),
    ("detect", r"DETECT ctrl"),
    ("restart", r"RESTART ctrl"),
    ("healthy", r"HEALTHY ctrl"),
    ("fault_crashloop", r"MARK FAULT crashloop ctrl"),
    ("escalate", r"ESCALATE "),
    ("withhold", r"WITHHOLD kicks"),
    ("fault_runaway", r"MARK FAULT runaway"),
    ("fault_spin", r"MARK FAULT spin ctrl"),
    ("fault_killsup", r"MARK FAULT killsup"),
    ("boot_banner", r"honestwd: boot "),
    ("boot_cause", r"BOOT previous reset: WATCHDOG"),
]

def utc_ms(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000.0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cap"); ap.add_argument("--run", required=True); ap.add_argument("--split", action="store_true")
    ap.add_argument("--fps", type=int, default=30); ap.add_argument("--no-encode", action="store_true", help="write frames.ffconcat + events.json only (compose_hw reads the ffconcat directly)"); ap.add_argument("--mode-suffix", default="",
                    help="appended to event names, e.g. _naive or _honest (matches edit_hw.json anchors)")
    a = ap.parse_args()
    bdir = os.path.join(a.cap, "browser")
    frames = [json.loads(l) for l in open(os.path.join(bdir, "frames.jsonl"))]
    lst = os.path.join(bdir, "frames.ffconcat")
    with open(lst, "w") as f:
        f.write("ffconcat version 1.0\n")
        for x, y in zip(frames, frames[1:]):
            f.write("file '%s'\nduration %.4f\n" % (x["file"], (y["host_wall_ms"] - x["host_wall_ms"]) / 1000.0))
        f.write("file '%s'\nduration %.4f\n" % (frames[-1]["file"], 1.0 / a.fps))
    dash = os.path.join(a.cap, "dash.mp4")
    if not a.no_encode: subprocess.run(FF + ["-f", "concat", "-safe", "0", "-i", lst, "-vf", "fps=%d" % a.fps] + ENC + [dash], check=True)
    t0 = frames[0]["host_wall_ms"]
    # events from the dashboard's own recording (host receive time of each console line)
    ev, k = {}, 0
    for ln in open(os.path.join(a.run, "stream.jsonl")):
        r = json.loads(ln)
        if r.get("src") == "qmp" and "qemu_reset" not in ev and re.search(r"WATCHDOG|RESET", json.dumps(r)):
            ev["qemu_reset"] = round((utc_ms(r["utc"]) - t0) / 1000.0, 3)   # hwdash --qmp: QEMU's own event
            continue
        if r.get("src") != "console":
            continue
        for name, pat in PATTERNS:
            if name + a.mode_suffix not in ev and re.search(pat, r.get("line", "")):
                ev[name + a.mode_suffix] = round((utc_ms(r["utc"]) - t0) / 1000.0, 3)
    # the reset itself: QEMU's QMP WATCHDOG/RESET event if bench recorded it, else the first boot banner
    qmp = os.path.join(a.run, "qmp.jsonl")
    if os.path.exists(qmp):
        for ln in open(qmp):
            r = json.loads(ln)
            if r.get("event") in ("WATCHDOG", "RESET") and "qemu_reset" not in ev and r.get("host_utc"):
                ev["qemu_reset"] = round((utc_ms(r["host_utc"]) - t0) / 1000.0, 3)
    if "qemu_reset" not in ev and "withhold" in ev:
        # fallback: first console line after WITHHOLD that the old supervisor did not print (new boot output)
        for ln in open(os.path.join(a.run, "stream.jsonl")):
            r = json.loads(ln)
            t = (utc_ms(r["utc"]) - t0) / 1000.0 if r.get("src") == "console" else None
            if t is not None and t > ev["withhold"] and not r.get("line", "").startswith("[honestwd"):
                ev["qemu_reset"] = round(t, 3); ev["_qemu_reset_from"] = "first new-boot console line (no QMP)"; break
    json.dump({"_doc":"seconds from the first browser frame (host wall clock); source %s" % os.path.relpath(a.run),
               **dict(sorted(ev.items(), key=lambda x: x[1]))}, open(os.path.join(a.cap, "events.json"), "w"), indent=1)
    json.dump({k: v for k, v in ev.items() if isinstance(v, (int, float))}, open(os.path.join(bdir, "events.json"), "w"), indent=1)
    print("events:", ev)
    if a.split:
        clog, ctim = os.path.join(a.cap, "console.log"), os.path.join(a.cap, "console.tim")
        cvid = os.path.join(a.cap, "console.mkv")
        subprocess.run([sys.executable, os.path.join(HERE, "term_render.py"), "--log", clog, "--timing", ctim, "--out", cvid,
                        "--size", "730x1080", "--font-px", "20",
                        "--label", "QEMU serial console · QNX 8.0 · recorded with script(1), re-typeset, timing preserved"], check=True)
        off = (float(open(os.path.join(a.cap, "console.start_ms")).read()) - t0) / 1000.0
        fc = ("[0:v]scale=1190:1080:force_original_aspect_ratio=decrease,pad=1190:1080:(ow-iw)/2:(oh-ih)/2[l];"
              "[1:v]%sscale=730:1080[r];[l][r]hstack[v]" % (("tpad=start_duration=%.4f:start_mode=clone," % off) if off > 0 else ""))
        pre = ["-ss", "%.4f" % -off] if off < 0 else []
        subprocess.run(FF + ["-i", dash] + pre + ["-i", cvid, "-filter_complex", fc, "-map", "[v]", "-shortest"] + ENC +
                       [os.path.join(a.cap, "split.mp4")], check=True)
        print("console offset vs browser %+.3f s" % off)

if __name__ == "__main__":
    main()
