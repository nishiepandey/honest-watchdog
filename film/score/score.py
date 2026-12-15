#!/usr/bin/env python3
"""Honest Watchdog: original procedural score (numpy only; no samples, no third-party audio).

    OMP_NUM_THREADS=1 nice -n 10 python3 film/score/score.py [--cues film/score/cues.json]

Every sound is synthesised here from sine partials and filtered noise, so it is original and
cleared. Generic synthesis helpers (Stem, fft_filter, reverb, pad_note, felt, glass, thump) build the
stems; the cue plan below follows the real events of the recorded runs.

Musical idea (restrained, leaves room for the narrator):
  - "the timer": a soft wooden tick at 60 bpm. In NAIVE mode it keeps ticking, indifferent,
    while the controller is hung (the lie). In HONEST mode it falls silent at the fault and
    returns only when progress returns (H4).
  - A minor pad (A minor colour, C-E-A / F-A-C) under the lesson and the naive take; a rising
    felt-piano figure on recovery; a close-interval tension tone into the crash-loop.
  - THE DROP: at `escalate` every stem is gated to digital silence for the hardware timeout,
    then one low "reset" thump on `qemu_reset`, then a single glass tone while the machine boots,
    and a warm open chord on `boot_cause` (the honest reboot).
  - QNX section: steady warm pad + slow felt arpeggio; result: open fifth; end card: resolving
    A major chord rings out.
Stems (stereo 48 kHz 16-bit): mus_pad, mus_timer, mus_felt, mus_tension, sfx_reset, glass;
plus score.wav (the mix, one global scale so stems sum exactly to it) and render.json.
"""
import argparse, json, os, wave
import numpy as np

SR = 48000
HERE = os.path.dirname(os.path.abspath(__file__))
rng = np.random.RandomState(20261215)

def midi(mm): return 440.0 * 2 ** ((mm - 69) / 12.0)
NOTE = {n: i for i, n in enumerate("C C# D D# E F F# G G# A A# B".split())}
def m(name):
    name = name.replace("Bb", "A#").replace("Eb", "D#")
    return 12 * (int(name[-1]) + 1) + NOTE[name[:-1]]

class Stem:
    def __init__(self, t1):
        self.n = int(round(t1 * SR)); self.buf = np.zeros((2, self.n), dtype=np.float32)
    def add(self, sig, t, pan=0.0, gain=1.0):
        i = int(round(t * SR)); a, b = max(0, i), min(self.n, i + len(sig))
        if b <= a: return
        s = sig[a - i:b - i] * gain
        self.buf[0, a:b] += (s * np.sqrt((1 - pan) / 2)).astype(np.float32)
        self.buf[1, a:b] += (s * np.sqrt((1 + pan) / 2)).astype(np.float32)
    def gate(self, t_from, t_to, fade=0.012):
        a = int(round(t_from * SR)); b = int(round(t_to * SR)); f = int(fade * SR)
        self.buf[:, max(0, a):min(self.n, b)] = 0
        lo = max(0, a - f)
        if a > lo: self.buf[:, lo:a] *= np.linspace(1, 0, a - lo, dtype=np.float32)
    def fade_out(self, t, d):
        a = int(t * SR); b = min(self.n, int((t + d) * SR))
        self.buf[:, a:b] *= np.linspace(1, 0, b - a, dtype=np.float32); self.buf[:, b:] = 0

def tvec(d): return np.arange(int(d * SR)) / SR
def env_asr(n, att, rel, total):
    return np.minimum(np.minimum(1.0, n / max(att, 1e-4)), np.clip((total - n) / max(rel, 1e-4), 0, 1))

def fft_filter(x, lo=None, hi=None, tilt=0.0):
    n = len(x); F = 1 << (n - 1).bit_length()
    X = np.fft.rfft(x, F); f = np.fft.rfftfreq(F, 1 / SR); f[0] = 1e-3; g = np.ones_like(f)
    if lo: g *= 1 / (1 + (lo / f) ** 4)
    if hi: g *= 1 / (1 + (f / hi) ** 4)
    if tilt: g *= (np.maximum(f, 100) / 100) ** (tilt / 6.02)
    return np.fft.irfft(X * g, F)[:n]

def noise(d, lo=None, hi=None, tilt=0.0): return fft_filter(rng.standard_normal(int(d * SR)), lo, hi, tilt)

IR = None
def reverb(stem, wet):
    global IR
    if IR is None:
        n = tvec(2.8); ir = rng.standard_normal(len(n)) * np.exp(-n * 2.2)
        ir = fft_filter(ir, lo=120, hi=5000, tilt=-1.5); ir[: int(0.015 * SR)] = 0
        IR = ir / np.sqrt((ir ** 2).sum())
    for c in range(2):
        x = stem.buf[c].astype(np.float64); F = 1 << (len(x) + len(IR) - 1).bit_length()
        y = np.fft.irfft(np.fft.rfft(x, F) * np.fft.rfft(IR, F), F)[: len(x)]
        stem.buf[c] = (x + wet * y).astype(np.float32)

def pad_note(mm, d, att=2.5, rel=3.0):
    n = tvec(d + rel); out = np.zeros(len(n)); f0 = midi(mm)
    lfo = 1 + 0.2 * np.sin(2 * np.pi * 0.09 * n + rng.uniform(0, 6))
    for det in (-0.06, 0.0, 0.07):
        f = f0 * 2 ** (det / 12)
        for k in range(1, 6):
            out += (1.0 / k ** 2.3) * (lfo if k > 2 else 1) * np.sin(2 * np.pi * f * k * n + rng.uniform(0, 6))
    return out * env_asr(n, att, rel, d + rel) / 3.0

def pad(stem, notes, t, d, gain=0.05):
    for i, nm in enumerate(notes):
        stem.add(pad_note(m(nm), d), t, pan=(-0.3 + 0.6 * i / max(1, len(notes) - 1)) * 0.6, gain=gain)

def felt(mm, d=3.5, vel=1.0):
    n = tvec(d); f0 = midi(mm); B = 0.00035; out = np.zeros(len(n))
    for k in range(1, 10):
        fk = f0 * k * np.sqrt(1 + B * k * k)
        if fk > 9000: break
        out += (1.0 / k ** 1.6) * np.exp(-n * (0.9 + 0.55 * k * (0.6 + 0.4 * vel))) * np.sin(2 * np.pi * fk * n)
    ham = fft_filter(rng.standard_normal(int(0.03 * SR)), lo=200, hi=1800) * np.exp(-tvec(0.03) * 120)
    out[: len(ham)] += 0.08 * ham
    return out * np.minimum(1, n / 0.006) * vel

def glass(mm, d, att=0.9):
    n = tvec(d); f = midi(mm)
    return (np.sin(2 * np.pi * f * n) + 0.18 * np.sin(2 * np.pi * 2.756 * f * n) * np.exp(-n * 1.5)) * env_asr(n, att, min(1.8, d / 2), d)

def thump(d=0.9, f_hi=70, f_lo=36):
    n = tvec(d); f = f_lo + (f_hi - f_lo) * np.exp(-n * 18)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-n * 4.5) * np.minimum(1, n / 0.003)

def wood_tick(vel=1.0):
    """Soft wooden 'timer' tick: two damped modes + a breath of filtered noise."""
    d = 0.12; n = tvec(d)
    s = 0.7 * np.sin(2 * np.pi * 880 * n) * np.exp(-n * 70) + 0.4 * np.sin(2 * np.pi * 1320 * n) * np.exp(-n * 95)
    s += 0.25 * noise(d, lo=1500, hi=5000) * np.exp(-n * 160)
    return s * np.minimum(1, n / 0.0015) * vel

def tension(notes, d):
    n = tvec(d); out = np.zeros(len(n))
    for nm in notes:
        f = midi(m(nm)); vib = 0.002 * np.sin(2 * np.pi * 4.2 * n + rng.uniform(0, 6)) * np.minimum(1, n / 3)
        ph = 2 * np.pi * np.cumsum(f * (1 + vib)) / SR
        out += np.sin(ph) + 0.1 * np.sin(2 * ph)
    return out * np.clip(n / d, 0, 1) ** 2.0 / len(notes)

def compose(c):
    E = {k: v["t"] for k, v in c["events"].items()}; end = c["end"]
    st = {k: Stem(end) for k in ("mus_pad", "mus_timer", "mus_felt", "mus_tension", "sfx_reset", "glass")}
    pad_, tim, fel, ten, rst, gl = (st[k] for k in ("mus_pad", "mus_timer", "mus_felt", "mus_tension", "sfx_reset", "glass"))
    # --- cold open: the timer alone, very quiet; a low A underneath from 4 s
    for k in range(int(E["title"])):
        tim.add(wood_tick(0.55 + 0.1 * (k % 2)), 0.6 + k, pan=0.15, gain=0.16)
    pad(pad_, ["A2"], 4.0, E["title"] - 4.0, gain=0.05)
    # --- title: one felt chord
    for i, nm in enumerate(["A3", "E4", "C5"]):
        fel.add(felt(m(nm), 4.5, 0.6), E["title"] + 0.04 * i, pan=-0.2 + 0.2 * i, gain=0.20)
    # --- lesson: Am -> F pad, sparse
    mid = (E["lesson"] + E["naive_start"]) / 2
    pad(pad_, ["A2", "E3", "C4"], E["lesson"], mid - E["lesson"], gain=0.04)
    pad(pad_, ["F2", "C3", "A3"], mid, E["naive_start"] - mid, gain=0.04)
    # --- naive take: the timer ticks on, indifferent, through the hang; a high minor second creeps in
    t = E["naive_start"]
    while t < E["honest_start"] - 0.8:
        tim.add(wood_tick(0.6), t, pan=0.15, gain=0.15); t += 1.0
    pad(pad_, ["A2", "E3"], E["naive_start"], E["honest_start"] - E["naive_start"], gain=0.04)
    ten.add(tension(["E5", "F5"], E["honest_start"] - E["fault_hang_naive"] - 1.0), E["fault_hang_naive"], gain=0.028)
    # --- honest take: ticks follow progress; at the fault they stop; recovery figure on healthy
    t = E["honest_start"] + 0.5
    while t < E["fault_hang_honest"]:
        tim.add(wood_tick(0.6), t, pan=-0.1, gain=0.14); t += 1.0
    pad(pad_, ["C3", "G3", "E4"], E["honest_start"], E["fault_hang_honest"] - E["honest_start"], gain=0.035)
    for i, nm in enumerate(["A3", "C4", "E4", "A4"]):         # rising recovery figure
        fel.add(felt(m(nm), 3.0, 0.7), E["healthy_honest"] + 0.32 * i, pan=-0.3 + 0.2 * i, gain=0.17)
    t = E["healthy_honest"] + 1.6
    while t < E["esc_start"] - 0.5:
        tim.add(wood_tick(0.6), t, pan=-0.1, gain=0.14); t += 1.0
    pad(pad_, ["F2", "C3", "A3", "E4"], E["healthy_honest"] + 0.5, E["esc_start"] - E["healthy_honest"], gain=0.035)
    # --- escalation: tension builds, ticks quicken, then THE DROP at escalate
    ten.add(tension(["A4", "Bb4", "E5"], E["escalate"] - E["esc_start"]), E["esc_start"], gain=0.05)
    t, step = E["esc_start"] + 0.5, 0.9
    while t < E["escalate"]:
        tim.add(wood_tick(0.7), t, pan=0.1, gain=0.15); t += step; step = max(0.45, step * 0.93)
    pad(pad_, ["A1", "A2"], E["esc_start"], E["escalate"] - E["esc_start"] + 0.5, gain=0.05)
    rst.add(thump(1.6, 64, 30), E["qemu_reset"], gain=0.9)                      # the hardware acts
    gl.add(glass(m("E6"), E["boot_cause"] - E["qemu_reset"] - 0.6, att=1.5), E["qemu_reset"] + 0.6, gain=0.035)
    for i, nm in enumerate(["A2", "E3", "C#4", "E4"]):                          # the honest reboot
        fel.add(felt(m(nm), 5.0, 0.55), E["boot_cause"] + 0.05 * i, pan=-0.2 + 0.13 * i, gain=0.17)
    pad(pad_, ["A2", "E3", "C#4"], E["boot_cause"], E["qnx"] - E["boot_cause"], gain=0.03)
    # --- QNX section: warm pad, slow felt arpeggio
    prog = [["F2", "C3", "A3"], ["C3", "G3", "E4"], ["A2", "E3", "C4"], ["G2", "D3", "B3"]]
    seg = (E["result"] - E["qnx"]) / len(prog)
    for j, ch in enumerate(prog):
        pad(pad_, ch, E["qnx"] + j * seg, seg + 0.5, gain=0.04)
        for i, nm in enumerate(ch[1:] + [ch[1][:-1] + str(int(ch[1][-1]) + 1)]):
            fel.add(felt(m(nm), 3.0, 0.45), E["qnx"] + j * seg + 1.0 + 1.6 * i, pan=-0.25 + 0.25 * i, gain=0.11)
    # --- result + limitation: open fifth, thin
    pad(pad_, ["A2", "E3"], E["result"], E["endcard"] - E["result"], gain=0.035)
    # --- end card: resolving A major, rings out
    for i, nm in enumerate(["A2", "E3", "A3", "C#4", "E4"]):
        fel.add(felt(m(nm), 7.0, 0.6), E["endcard"] + 0.06 * i, pan=-0.3 + 0.15 * i, gain=0.16)
    pad(pad_, ["A2", "E3", "C#4"], E["endcard"], end - E["endcard"] - 3.0, gain=0.04)
    for s in (pad_, fel, gl): reverb(s, 0.35)
    reverb(tim, 0.12); reverb(ten, 0.3)
    # THE DROP: digital silence from escalate until the reset thump
    for k in ("mus_pad", "mus_timer", "mus_felt", "mus_tension", "glass"):
        st[k].gate(E["escalate"], E["qemu_reset"])
    st["glass"].gate(0, E["qemu_reset"] + 0.6)
    for s in st.values(): s.fade_out(end - 2.5, 2.5)
    return st

def write_wav(path, buf, scale):
    x = np.clip(buf * scale, -1, 1); inter = np.empty(2 * x.shape[1], dtype=np.int16)
    inter[0::2] = (x[0] * 32767).astype(np.int16); inter[1::2] = (x[1] * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(inter.tobytes())

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--cues", default=os.path.join(HERE, "cues.json"))
    a = ap.parse_args(); c = json.load(open(a.cues))
    st = compose(c); mix = sum(s.buf for s in st.values())
    scale = 0.5 / max(1e-6, float(np.abs(mix).max()))
    os.makedirs(os.path.join(HERE, "stems"), exist_ok=True)
    for k, s in st.items(): write_wav(os.path.join(HERE, "stems", k + ".wav"), s.buf, scale)
    write_wav(os.path.join(HERE, "score.wav"), mix, scale)
    json.dump({"cues": os.path.relpath(a.cues, HERE), "scale": scale, "seed": 20261215, "end_s": c["end"],
               "drop": [c["events"]["escalate"]["t"], c["events"]["qemu_reset"]["t"]],
               "provisional_events": sorted(k for k, v in c["events"].items() if v.get("provisional")),
               "stems": sorted(st)}, open(os.path.join(HERE, "render.json"), "w"), indent=1)
    print("score.wav %.1f s, %d stems" % (c["end"], len(st)))

if __name__ == "__main__":
    main()
