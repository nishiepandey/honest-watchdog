#!/usr/bin/env python3
"""Render Amazon Polly SSML from film/narration/lines.json (Honest Watchdog).

    python3 film/tools/make_ssml.py [--voice ruth|matthew|all] [--opening A|B|both] [--facts film/facts.json]
    python3 film/tools/make_ssml.py --audition      # scene-1 audition SSML (opening + S1) for every voice

- Writes film/narration/ssml/<voice_key>/<line_id>.ssml and voice.json (VoiceId/Engine/Region/rate).
- Only tags the Polly generative engine supports (speak, s, break, sub, prosody rate on whole text).
- {SLOT} markers are filled from --facts ({"SLOT": {"value": ..., "source": "evidence/..."}});
  a fact without a "source" is refused. Unfilled slots stay; polly.sh refuses those lines.
- Generic SSML rendering: one file per line and voice, with prosody and breaks from lines.json.
"""
import argparse, json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
FILM = os.path.dirname(HERE)
REGION = "us-east-1"
# Generative voices, us-east-1, neither is "Stephen" (directive). Both audition on scene 1.
VOICES = {
    "ruth":    {"VoiceId": "Ruth",    "Engine": "generative", "LanguageCode": "en-US", "rate": "95%"},
    "matthew": {"VoiceId": "Matthew", "Engine": "generative", "LanguageCode": "en-US", "rate": "95%"},
}
SUBS = [
    (r"\bQNX 8\.0\b", '<sub alias="Q N X eight">QNX 8.0</sub>'),
    (r"\bQNX\b(?![^<]*</sub>)", '<sub alias="Q N X">QNX</sub>'),
    (r"\bQEMU\b", '<sub alias="Q E M U">QEMU</sub>'),
    (r"\b2013\b", '<sub alias="twenty thirteen">2013</sub>'),
    (r"\bcriticised\b", "criticized"),          # en-US voice, same word
]
SLOT = re.compile(r"\{([A-Z0-9_]+)\}")

def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def to_ssml(text, rate):
    t = esc(text)
    for pat, rep in SUBS:
        t = re.sub(pat, rep, t)
    t = t.replace(": ", ': <break time="300ms"/>')
    sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", t) if x.strip()]
    body = '<break time="250ms"/>'.join(f"<s>{s}</s>" for s in sentences)
    return f'<speak><prosody rate="{rate}">{body}</prosody></speak>\n'

def load_facts(path):
    if not path:
        return {}
    out = {}
    for k, v in json.load(open(path)).items():
        if not isinstance(v, dict) or not v.get("source"):
            raise SystemExit(f"fact {k} has no evidence 'source'; refusing (never type numbers by hand)")
        out[k] = str(v["value"])
    return out

def fill(text, facts):
    return SLOT.sub(lambda m: facts.get(m.group(1), m.group(0)), text)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="all")
    ap.add_argument("--opening", choices=["A", "B", "both"])
    ap.add_argument("--facts")
    ap.add_argument("--audition", action="store_true")
    a = ap.parse_args()
    doc = json.load(open(os.path.join(FILM, "narration", "lines.json")))
    facts = load_facts(a.facts)
    opening = a.opening or doc["opening_in_use"]
    keys = list(VOICES) if a.voice == "all" else [a.voice]
    if a.audition:   # scene 1 = both cold opens + the lesson (S1), as one take per voice
        ids = ["OA1", "OA2", "OB1", "OB2", "L1", "L2", "L3"]
        text = " ".join(l["text"] for i in ids for l in doc["lines"] if l["id"] == i)
        os.makedirs(os.path.join(FILM, "narration", "audition"), exist_ok=True)
        for k in keys:
            with open(os.path.join(FILM, "narration", "audition", f"scene1_{k}.ssml"), "w") as f:
                f.write(to_ssml(text, VOICES[k]["rate"]))
        print("audition SSML:", ", ".join(keys)); return
    unfilled, n = set(), 0
    for k in keys:
        v = VOICES[k]; out = os.path.join(FILM, "narration", "ssml", k); os.makedirs(out, exist_ok=True)
        for ln in doc["lines"]:
            if "opening" in ln and opening != "both" and ln["opening"] != opening:
                continue
            text = fill(ln["text"], facts)
            unfilled.update(SLOT.findall(text))
            open(os.path.join(out, ln["id"] + ".ssml"), "w").write(to_ssml(text, v["rate"])); n += 1
        json.dump(dict(v, Region=REGION), open(os.path.join(out, "voice.json"), "w"), indent=1)
    print(f"wrote {n} SSML files ({', '.join(keys)}; opening {opening})")
    if unfilled:
        print("UNFILLED SLOTS (polly.sh will skip these lines):", ", ".join(sorted(unfilled)))

if __name__ == "__main__":
    main()
