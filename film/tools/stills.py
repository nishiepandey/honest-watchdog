#!/usr/bin/env python3
"""Export gallery stills (1920x1080 PNG) from real CDP capture frames at named events (no retouching; downscale only)."""
import json, os, sys
from PIL import Image
FILM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
def frame_at(cap, event, off):
    b = os.path.join(FILM, "captures", cap, "browser")
    fr = [json.loads(l) for l in open(os.path.join(b, "frames.jsonl"))]
    t = json.load(open(os.path.join(b, "events.json")))[event] + off
    t0 = fr[0]["host_wall_ms"]
    f = max([x for x in fr if (x["host_wall_ms"] - t0) / 1000.0 <= t] or fr[:1], key=lambda x: x["host_wall_ms"])
    return Image.open(os.path.join(b, f["file"])).convert("RGB").resize((1920, 1080), Image.LANCZOS)
SHOTS = [("01-naive-watchdog-still-fed-ctrl-stalled", "CAP-02", "fault_hang_naive", 25.0),
         ("02-honest-hang-detected-restarted-healthy", "CAP-03", "fault_hang_honest", 3.0),
         ("03-crashloop-escalated-kicks-withheld", "CAP-04", "withhold", 1.2),
         ("04-hardware-watchdog-fired-qemu-event", "CAP-04", "qemu_reset", 0.6),
         ("05-new-boot-previous-reset-watchdog-last-words", "CAP-04", "boot_cause", 1.2),
         ("06-spin-loop-preempted-and-restarted", "CAP-07S", "fault_spin", 1.5)]
if __name__ == "__main__":
    out = os.path.join(FILM, "out", "gallery")
    for name, cap, ev, off in SHOTS:
        frame_at(cap, ev, off).save(os.path.join(out, name + ".png")); print(name)
