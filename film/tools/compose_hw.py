#!/usr/bin/env python3
"""Assemble the Honest Watchdog film from film/edit_hw.json.

    python3 film/tools/compose_hw.py --check [--final]
    python3 film/tools/compose_hw.py --rehearsal --lock          # 960x540, stand-ins, REHEARSAL watermark
    python3 film/tools/compose_hw.py --final --lock [--facts film/facts.json] [--timings film/narration/timings.json]
    python3 film/tools/compose_hw.py --print-events              # film time of every take event (for cues/anchors)

Inputs: plates (film/plates), diagrams (film/diagrams), charts (film/charts), captures
(film/captures/CAP-xx/*.mp4 plus events.json {"event": source_seconds}), Polly narration
(film/narration/out/<voice>/*.mp3 + manifest.json), score (film/score/score.wav).
Captions: make_srt.py logic (always written as .srt; burned in unless --no-burn).

Honesty rules enforced here:
- REAL CAPTURE shots are never retimed (no setpts/speed); motion is crop/scale only.
- --final refuses: missing sources, stand-ins, unfilled {SLOT}s (lines and labels), VO overlaps,
  runtime > 170 s. --rehearsal draws every stand-in/placeholder with an explicit label and burns
  "REHEARSAL — SYNTHETIC" on every frame.
- Host policy: every ffmpeg runs as `taskset -c 0 nice -n 10 ffmpeg -threads 1`; before each
  encode we wait while x86_pkg_temp >= 83 C (resume < 75 C); --lock takes ops/lock.py for the run.
Motion (motion_filter/_eased) gives eased pans and zooms; the audio chain ducks music under the narration.
"""
import argparse, json, os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_srt
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
P = lambda *a: os.path.join(ROOT, *a)
SLOT = re.compile(r"\{([A-Z0-9_]+)\}")
NICE = ["taskset", "-c", "0", "nice", "-n", "10"]
FF = NICE + ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-filter_threads", "1", "-filter_complex_threads", "1"]
FONT = "/usr/share/fonts/truetype/lato/Lato-Bold.ttf"
FONT_R = "/usr/share/fonts/truetype/lato/Lato-Regular.ttf"
MAX_RUNTIME = 170.0

# ------------------------------------------------------------------ host policy
def pkg_temp():
    hi = 0
    for z in os.listdir("/sys/class/thermal"):
        try:
            if open("/sys/class/thermal/%s/type" % z).read().strip() == "x86_pkg_temp":
                hi = max(hi, int(open("/sys/class/thermal/%s/temp" % z).read()) // 1000)
        except OSError:
            pass
    return hi

def thermal_gate():
    t = pkg_temp()
    if t < 83:
        return
    print("THERMAL: x86_pkg_temp %d C >= 83 C, pausing until < 75 C" % t, flush=True)
    while pkg_temp() >= 75:
        time.sleep(10)

def run(cmd, dry=False):
    print(("DRY " if dry else "RUN ") + " ".join(c if re.match(r"^[\w./:=,+-]+$", c) else repr(c) for c in cmd)[:400], flush=True)
    if not dry:
        thermal_gate()
        subprocess.run(cmd, check=True, env=dict(os.environ, OMP_NUM_THREADS="1"))

class Lock:
    """ops/lock.py for the whole render (one heavy job at a time on this machine)."""
    def __init__(self, on):
        self.on, self.prev = on, None
    def __enter__(self):
        if not self.on:
            return self
        self.pid = str(os.getpid())
        st = subprocess.run(["python3", P("ops/lock.py"), "status"], capture_output=True, text=True).stdout
        if st.startswith("HELD"):
            self.prev = json.loads(st.split(" ", 1)[1])
        r = subprocess.run(["python3", P("ops/lock.py"), "acquire", "film", self.pid], capture_output=True, text=True)
        print(r.stdout.strip())
        if r.returncode:
            sys.exit("lock busy: another heavy job owns the slot; not rendering")
        return self
    def __exit__(self, *a):
        if not self.on:
            return
        if self.prev and str(self.prev["pid"]) == self.pid:     # restore the previous owner's name
            subprocess.run(["python3", P("ops/lock.py"), "acquire", self.prev["owner"], self.pid])
        else:
            subprocess.run(["python3", P("ops/lock.py"), "release", "film", self.pid])

# ------------------------------------------------------------------ project
def load(a):
    proj = json.load(open(P(a.edit)))
    op = a.opening or proj["opening"]
    shots = [dict(proj["openings"][op])] + proj["shots"]
    facts = {k: str(v["value"]) for k, v in json.load(open(a.facts)).items()} if a.facts else {}
    timings = json.load(open(a.timings)) if a.timings else None
    lines = make_srt.placed(op, proj["voice"], timings, facts)
    return proj, op, shots, lines, facts

def fill(t, facts):
    return SLOT.sub(lambda m: facts.get(m.group(1), m.group(0)), t)

def resolve_in(s, src):
    v = s.get("in", 0.0)
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"event:(\w+)([+-][\d.]+)?$", v)
    ev = os.path.join(os.path.dirname(src), "events.json")
    if not m or not os.path.exists(ev):
        raise SystemExit("%s: cannot resolve in-point %r (need %s)" % (s["id"], v, ev))
    return json.load(open(ev))[m.group(1)] + float(m.group(2) or 0)

def check(proj, shots, lines, facts, final):
    errs, warns = [], []
    for a, b in zip(shots, shots[1:]):
        if abs(a["tl_out"] - b["tl_in"]) > 1e-6:
            errs.append("timeline gap/overlap between %s and %s" % (a["id"], b["id"]))
    runtime = shots[-1]["tl_out"]
    if runtime > MAX_RUNTIME:
        errs.append("runtime %.1f s > hard cap %.0f s" % (runtime, MAX_RUNTIME))
    elif not 140 <= runtime <= 165:
        warns.append("runtime %.1f s outside the 2:20-2:45 window" % runtime)
    for a, b in zip(lines, lines[1:]):
        if a["t"] + a["dur"] + 0.25 > b["t"]:
            (errs if final else warns).append("VO overlap/tight: %s ends %.2f, %s starts %.2f" % (a["id"], a["t"] + a["dur"], b["id"], b["t"]))
    if lines and lines[-1]["t"] + lines[-1]["dur"] > runtime - 1.0:
        errs.append("last line runs into the end")
    for s in shots:
        src = P(s["source"])
        if not os.path.exists(src):
            (errs if final else warns).append("%s: source missing %s" % (s["id"], s["source"]))
        if final and SLOT.search(fill(s.get("label", ""), facts)):
            errs.append("%s: unfilled slot in label" % s["id"])
    for l in lines:
        if l["placeholder"]:
            (errs if final else warns).append("%s: unfilled slot (measured line)" % l["id"])
        elif l["vo"] is None:
            (errs if final else warns).append("%s: no narration clip yet" % l["id"])
    return errs, warns, runtime

# ------------------------------------------------------------------ picture
def _eased(keys, idx, tv):
    expr = "%.4f" % keys[-1][idx]
    for (ta, *va), (tb, *vb) in reversed(list(zip(keys, keys[1:]))):
        a, b = va[idx - 1], vb[idx - 1]
        seg = "(%.4f+(%.4f)*((1-cos(PI*min(max((TV-%.4f)/%.4f,0),1)))/2))" % (a, b - a, ta, max(tb - ta, 1e-3))
        expr = "if(lt(TV,%.4f),%s,%s)" % (tb, seg, expr)
    return ("if(lt(TV,%.4f),%.4f,%s)" % (keys[0][0], keys[0][idx], expr)).replace("TV", tv)

def motion_filter(m, dur, W, H, fps):
    if not m:
        return "scale=%d:%d:flags=lanczos" % (W, H)
    keys = m.get("keys") or [[0.0] + list(m["from"]), [dur] + list(m["to"])]
    tv = "(in/%d)" % fps
    z, cx, cy = _eased(keys, 3, tv), _eased(keys, 1, tv), _eased(keys, 2, tv)
    return ("zoompan=z='%s':x='max(0,min(iw-iw/zoom,iw*%s-iw/zoom/2))':y='max(0,min(ih-ih/zoom,ih*%s-ih/zoom/2))'"
            ":d=1:s=%dx%d:fps=%d" % (z, cx, cy, W, H, fps))

def esc_dt(t):
    return t.replace("\\", "").replace(":", r"\:").replace("'", "").replace(",", r"\,").replace("%", r"\%")

def placeholder_png(s, path):
    img = Image.new("RGB", (1920, 1080), (26, 28, 34)); d = ImageDraw.Draw(img)
    for x in range(-1080, 1920, 60):
        d.line([(x, 1080), (x + 1080, 0)], fill=(32, 35, 42), width=14)
    f1, f2, f3 = ImageFont.truetype(FONT, 64), ImageFont.truetype(FONT_R, 34), ImageFont.truetype(FONT_R, 30)
    d.text((120, 200), "%s · %s · PENDING" % (s["id"], s["type"]), font=f1, fill=(255, 210, 90))
    words, line, y = s.get("desc", "").split(), "", 330
    for w in words:
        if d.textlength(line + " " + w, font=f2) > 1680:
            d.text((120, y), line, font=f2, fill=(220, 224, 232)); y += 48; line = w
        else:
            line = (line + " " + w).strip()
    d.text((120, y), line, font=f2, fill=(220, 224, 232))
    d.text((120, 900), "final source: " + s["source"], font=f3, fill=(150, 158, 170))
    img.save(path)

def shot_clip(s, bdir, W, H, fps, rehearsal, facts, dry):
    dur = s["tl_out"] - s["tl_in"]
    out = os.path.join(bdir, "clip_%s.mp4" % s["id"])
    redo = os.environ.get("FILM_RERENDER")      # e.g. "SH16": reuse every other existing clip (sources unchanged)
    if redo and s["id"] not in redo.split(",") and os.path.exists(out):
        print("REUSE", out); return out
    src, note = P(s["source"]), None
    if not os.path.exists(src):
        if not rehearsal:
            raise SystemExit("%s: missing %s" % (s["id"], s["source"]))
        if s.get("rehearsal_source") and os.path.exists(P(s["rehearsal_source"])):
            src = P(s["rehearsal_source"])
            note = "STAND-IN for %s (SYNTHETIC fixture screenshot) — real take pending" % s["id"]
        else:
            src = os.path.join(bdir, "ph_%s.png" % s["id"]); placeholder_png(s, src)
    still = src.lower().endswith((".png", ".jpg"))
    nw, nh = (2880, 1620) if src.endswith(".ffconcat") else (1920, 1080)   # CDP frames at 1.5x: keep native for push-ins
    if still:
        inp = ["-loop", "1", "-framerate", str(fps), "-t", "%.4f" % dur, "-i", src]
    elif src.endswith(".ffconcat"):
        inp = ["-f", "concat", "-safe", "0", "-ss", "%.4f" % resolve_in(s, src), "-t", "%.4f" % dur, "-i", src]
    else:
        inp = ["-ss", "%.4f" % resolve_in(s, src), "-t", "%.4f" % dur, "-i", src]
    vf = ["fps=%d" % fps, "scale=%d:%d:force_original_aspect_ratio=decrease" % (nw, nh), "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black" % (nw, nh),
          "setsar=1", motion_filter(s.get("motion"), dur, W, H, fps)]
    fs = max(11, H // 54)
    if s.get("label"):
        vf.append("drawtext=fontfile=%s:text='%s':fontsize=%d:fontcolor=white@0.9:box=1:boxcolor=black@0.6:boxborderw=%d:x=w-tw-%d:y=%d"
                  % (FONT_R, esc_dt(fill(s["label"], facts)), fs, H // 120, W // 64, H // 12))
    for ov in s.get("overlays", []):   # honest on-screen notes drawn over (never into) the frames
        y = {"low": "h*0.70", "low2": "h*0.70+%d" % (H // 16), "mid": "h*0.375", "mid2": "h*0.375+%d" % (H // 16), "top": "h*0.12"}[ov.get("pos", "low")]
        vf.append("drawtext=fontfile=%s:text='%s':fontsize=%d:fontcolor=0xFFE08A:box=1:boxcolor=black@0.78:boxborderw=%d:x=(w-tw)/2:y=%s:enable='between(t,%.3f,%.3f)'"
                  % (FONT, esc_dt(fill(ov["text"], facts)), H // 30, H // 110, y, ov["t0"], ov["t1"]))
    if note:
        vf.append("drawtext=fontfile=%s:text='%s':fontsize=%d:fontcolor=0xFFD25A:box=1:boxcolor=black@0.75:boxborderw=%d:x=(w-tw)/2:y=h*0.58"
                  % (FONT, esc_dt(note), H // 30, H // 90))
    if s.get("fade_in"):
        vf.append("fade=t=in:d=%.3f" % s["fade_in"])
    if s.get("fade_out"):
        vf.append("fade=t=out:st=%.3f:d=%.3f" % (dur - s["fade_out"], s["fade_out"]))
    out = os.path.join(bdir, "clip_%s.mp4" % s["id"])
    enc = ["-preset", "ultrafast", "-crf", "28"] if rehearsal else ["-preset", "veryfast", "-crf", "16"]
    run(FF + inp + ["-vf", ",".join(vf), "-an", "-threads", "1", "-c:v", "libx264", "-x264-params", "threads=1"] + enc +
        ["-pix_fmt", "yuv420p", "-r", str(fps), "-frames:v", str(int(round(dur * fps))), out], dry)
    return out

# ------------------------------------------------------------------ sound
def render_audio(proj, lines, bdir, runtime, final, dry):
    a = proj["audio"]; inputs, fc = [], []
    vo = [l for l in lines if l["vo"]]
    for i, l in enumerate(vo):
        inputs += ["-i", l["vo"]]; ms = int(round(l["t"] * 1000))
        fc.append("[%d:a]aresample=48000,aformat=channel_layouts=stereo,adelay=%d|%d,apad[n%d]" % (i, ms, ms, i))
    k = len(vo); score = P(proj["score"]); has_score = os.path.exists(score)
    if has_score:
        inputs += ["-i", score]
        fc.append("[%d:a]aresample=48000,volume=%.1fdB,apad[mus]" % (k, a["music_gain_db"]))
    if k:
        fc.append("".join("[n%d]" % i for i in range(k)) + "amix=inputs=%d:normalize=0,volume=%.1fdB,asplit=2[vo][key]" % (k, a["vo_gain_db"]))
    if k and has_score:
        d = a["duck"]
        fc.append("[mus][key]sidechaincompress=threshold=%s:ratio=%s:attack=%s:release=%s[md]" % (d["threshold"], d["ratio"], d["attack"], d["release"]))
        fc.append("[vo][md]amix=inputs=2:normalize=0,atrim=0:%.3f[pre]" % runtime)
    elif k:
        fc.append("[vo]atrim=0:%.3f[pre]" % runtime)
    elif has_score:
        fc.append("[mus]atrim=0:%.3f[pre]" % runtime)
    else:
        return None
    pre = os.path.join(bdir, "mix_pre.wav")
    run(FF + inputs + ["-filter_complex", ";".join(fc), "-map", "[pre]", "-ar", "48000", pre], dry)
    tgt = "I=%s:TP=%s:LRA=%s" % (a["lufs"], a["tp"], a["lra"])
    out = os.path.join(bdir, "mix.wav")
    if dry or not final:     # rehearsal: single-pass loudnorm
        run(FF + ["-i", pre, "-af", "loudnorm=" + tgt, "-ar", "48000", out], dry)
        return out
    r = subprocess.run(NICE + ["ffmpeg", "-nostdin", "-hide_banner", "-threads", "1", "-i", pre, "-af", "loudnorm=%s:print_format=json" % tgt, "-f", "null", "-"],
                       capture_output=True, text=True)
    me = json.loads(r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}") + 1])
    run(FF + ["-i", pre, "-af", "loudnorm=%s:measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true"
              % (tgt, me["input_i"], me["input_tp"], me["input_lra"], me["input_thresh"], me["target_offset"]), "-ar", "48000", out])
    return out

# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--edit", default="film/edit_hw.json")
    ap.add_argument("--opening", choices=["A", "B"])
    ap.add_argument("--facts"); ap.add_argument("--timings")
    ap.add_argument("--check", action="store_true"); ap.add_argument("--final", action="store_true")
    ap.add_argument("--rehearsal", action="store_true"); ap.add_argument("--lock", action="store_true")
    ap.add_argument("--no-burn", action="store_true"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--print-events", action="store_true")
    a = ap.parse_args()
    proj, op, shots, lines, facts = load(a)
    if a.print_events:
        for s in shots:
            src = P(s["source"]); ev = os.path.join(os.path.dirname(src), "events.json")
            if s["type"] == "REAL CAPTURE" and os.path.exists(ev) and os.path.exists(src):
                t_in = resolve_in(s, src)
                evs = {k: v for k, v in json.load(open(ev)).items() if isinstance(v, (int, float))}
                for name, t in sorted(evs.items(), key=lambda x: x[1]):
                    ft = s["tl_in"] + t - t_in
                    if s["tl_in"] <= ft <= s["tl_out"]:
                        print("%-22s film %.2f  (%s)" % (name, ft, s["id"]))
        return
    errs, warns, runtime = check(proj, shots, lines, facts, a.final)
    for w in warns: print("WARN ", w)
    for e in errs: print("ERROR", e)
    words = sum(len(re.findall(r"[\w'{}-]+", l["text"])) for l in lines)
    print("opening %s · runtime %.1f s · %d narration lines · %d words" % (op, runtime, len(lines), words))
    if a.check:
        sys.exit(1 if errs else 0)
    if errs and not a.rehearsal:
        sys.exit("refusing to render: fix errors (or use --rehearsal)")
    rehearsal = a.rehearsal or not a.final
    W, H = (960, 540) if rehearsal else tuple(proj["size"]); fps = proj["fps"]
    bdir = P("film/out/build", "rehearsal" if rehearsal else "final"); os.makedirs(bdir, exist_ok=True)
    srt = P("film/out", "honest-watchdog%s.en.srt" % ("-REHEARSAL" if rehearsal else ""))
    make_srt.write_srt(lines, srt)
    with Lock(a.lock and not a.dry_run):
        t0 = time.time()
        clips = [shot_clip(s, bdir, W, H, fps, rehearsal, facts, a.dry_run) for s in shots]
        lst = os.path.join(bdir, "clips.txt")
        open(lst, "w").write("".join("file '%s'\n" % c for c in clips))
        pic = os.path.join(bdir, "picture.mp4")
        run(FF + ["-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", pic], a.dry_run)
        mix = render_audio(proj, lines, bdir, runtime, not rehearsal, a.dry_run)
        vf = []
        if proj["captions"]["burn"] and not a.no_burn:
            style = proj["captions"]["style"]
            if rehearsal:
                style = style.replace("FontSize=17", "FontSize=17")
            vf.append("subtitles=%s:force_style='%s'" % (srt, style))
        DT = "drawtext=fontfile=%s:" % FONT
        for l in lines:
            if l["placeholder"]:
                vf.append("%stext='%s':fontsize=%d:fontcolor=0xFFD25A:box=1:boxcolor=black@0.75:boxborderw=%d:x=(w-tw)/2:y=h*0.70:enable='between(t,%.3f,%.3f)'"
                          % (DT, esc_dt("[measured line %s: %s]" % (l["id"], l["text"])), H // 34, H // 90, l["t"], l["t"] + l["dur"]))
        if rehearsal:
            vf.append("%stext='REHEARSAL — SYNTHETIC · not for release':fontsize=%d:fontcolor=white:box=1:boxcolor=0xC0102A@0.85:boxborderw=%d:x=(w-tw)/2:y=%d"
                      % (DT, H // 30, H // 90, H // 90))
        out = P("film/out", "rehearsal-960x540-SYNTHETIC.mp4") if rehearsal else P(proj["output"])
        cmd = FF + ["-i", pic] + (["-i", mix] if mix else []) + (["-vf", ",".join(vf)] if vf else []) + ["-map", "0:v"] + \
              (["-map", "1:a", "-c:a", "aac", "-b:a", "192k"] if mix else []) + \
              ["-threads", "1", "-c:v", "libx264", "-x264-params", "threads=1", "-preset", "veryfast" if rehearsal else proj.get("final_preset", "medium"),
               "-crf", "26" if rehearsal else "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", "%.3f" % runtime, out]
        run(cmd, a.dry_run)
        print("output: %s | captions: %s | %.0f s wall" % (out, srt, time.time() - t0))

if __name__ == "__main__":
    main()
