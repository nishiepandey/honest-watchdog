#!/usr/bin/env python3
"""Captions (SRT) for Honest Watchdog from film/narration/lines.json + measured timings.

    python3 film/tools/make_srt.py [--opening A|B] [--voice ruth] [--timings film/narration/timings.json]
                                   [--facts film/facts.json] [--out film/out/honest-watchdog.en.srt]

Start of each line: timings.json {"<id>": start_s} if given (measured scene timings from the
final edit), else lines.json "at". Duration: the real Polly clip length from
film/narration/out/<voice>/manifest.json; if a clip does not exist yet (unfilled {SLOT} line),
an estimate of words/2.4 s is used and the cue is marked. Cues: <= 2 lines of <= 42 chars;
long lines are split at sentence/comma boundaries, time shared by character count.
"""
import argparse, json, os, re

FILM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SLOT = re.compile(r"\{([A-Z0-9_]+)\}")
WPS_EST = 2.4

def wrap(text, width=42):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width: lines.append(cur); cur = w
        else: cur = (cur + " " + w).strip()
    if cur: lines.append(cur)
    return lines

def chunks(text, width=42):
    """Split into caption-sized pieces (each wraps to <= 2 lines)."""
    if len(wrap(text, width)) <= 2: return [text]
    parts = [p for p in re.split(r"(?<=[.!?:,])\s+", text) if p]
    out, cur = [], ""
    for p in parts:
        cand = (cur + " " + p).strip()
        if cur and len(wrap(cand, width)) > 2: out.append(cur); cur = p
        else: cur = cand
    if cur: out.append(cur)
    final = []
    for c in out:                      # a single clause still too long: hard split by words
        w = wrap(c, width)
        final += [" ".join(w[i:i + 2]) for i in range(0, len(w), 2)]
    return final

def ts(t):
    ms = int(round(t * 1000)); return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)

def placed(opening=None, voice="ruth", timings=None, facts=None):
    doc = json.load(open(os.path.join(FILM, "narration", "lines.json")))
    opening = opening or doc["opening_in_use"]
    man_p = os.path.join(FILM, "narration", "out", voice, "manifest.json")
    man = {e["id"]: e for e in json.load(open(man_p))} if os.path.exists(man_p) else {}
    timings = timings or {}; facts = facts or {}
    out = []
    alts = doc.get("alternates_in_use", [])          # e.g. ["Q5p"] replaces Q5
    replaced = {l["alt_of"] for l in doc["lines"] if l.get("alt_of") and l["id"] in alts}
    for l in doc["lines"]:
        if "opening" in l and l["opening"] != opening: continue
        if (l.get("alt_of") and l["id"] not in alts) or l["id"] in replaced: continue
        text = SLOT.sub(lambda m: facts.get(m.group(1), m.group(0)), l["text"])
        vo = os.path.join(FILM, "narration", "out", voice, l["id"] + ".mp3")
        has = l["id"] in man and os.path.exists(vo) and not SLOT.search(text)
        dur = man[l["id"]]["duration_s"] if has else len(text.split()) / WPS_EST
        out.append({"id": l["id"], "t": float(timings.get(l["id"], l["at"])), "dur": dur, "text": text,
                    "vo": vo if has else None, "placeholder": bool(SLOT.search(text))})
    return sorted(out, key=lambda x: x["t"])

def write_srt(lines, path, placeholder_text="[measured line pending]"):
    n, buf = 0, []
    for l in lines:
        text = placeholder_text if l["placeholder"] else l["text"]
        pieces = chunks(text); total = sum(len(p) for p in pieces); t = l["t"]
        for p in pieces:
            d = l["dur"] * len(p) / total
            n += 1; buf.append("%d\n%s --> %s\n%s\n" % (n, ts(t), ts(t + d - 0.04), "\n".join(wrap(p))))
            t += d
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    open(path, "w").write("\n".join(buf))
    return n

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--opening"); ap.add_argument("--voice", default="ruth")
    ap.add_argument("--timings"); ap.add_argument("--facts")
    ap.add_argument("--out", default=os.path.join(FILM, "out", "honest-watchdog.en.srt"))
    a = ap.parse_args()
    tim = json.load(open(a.timings)) if a.timings else None
    facts = {k: str(v["value"]) for k, v in json.load(open(a.facts)).items()} if a.facts else None
    n = write_srt(placed(a.opening, a.voice, tim, facts), a.out)
    print("wrote %d cues -> %s" % (n, a.out))

if __name__ == "__main__":
    main()
