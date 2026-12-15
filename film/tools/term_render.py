#!/usr/bin/env python3
"""Re-typeset a script(1) terminal recording as video, with the original byte timing preserved.

    python3 film/tools/term_render.py --log term.log --timing term.tim --out term.mkv \
        --label "terminal · QNX 8.0 target (QEMU) · recorded with script(1), re-typeset, timing preserved"

Honesty rules built in:
- Bytes are rendered verbatim, at their recorded times. There is no speed option and no idle
  compression. Trimming happens only in the edit, as a documented cut.
- Every frame carries the label header saying where the session ran and how it was recorded.
- Supports text, CR, LF, BS, tab and the CSI subset (clear screen/line, cursor home/position).
  SGR colours are ignored. Use line-oriented commands, not curses UIs.

Encoding uses nice -n 10 ffmpeg with -threads 2, filter_threads 1. This is an encode: hold the ops/lock.py slot for long outputs.
"""
import argparse, codecs, json, os, re, subprocess
from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BG, FG, HDR_BG, HDR_FG = (13, 17, 23), (216, 222, 233), (28, 33, 41), (150, 160, 175)

def read_timing(path):
    out = []
    for ln in open(path):
        p = ln.split()
        if not p:
            continue
        if p[0] in ("O", "I", "S", "H"):          # util-linux "advanced" multi-stream format
            if p[0] == "O":
                out.append((float(p[1]), int(p[2])))
        else:                                    # classic "delay nbytes"
            out.append((float(p[0]), int(p[1])))
    return out

class Screen:
    def __init__(self, cols, rows):
        self.c, self.r = cols, rows
        self.lines = [[" "] * cols for _ in range(rows)]
        self.x = self.y = 0
        self.dec = codecs.getincrementaldecoder("utf-8")("replace")
        self.esc = ""

    def _nl(self):
        self.y += 1
        if self.y >= self.r:
            self.lines.pop(0); self.lines.append([" "] * self.c); self.y = self.r - 1

    def feed(self, b):
        for ch in self.dec.decode(b):
            if self.esc:
                self.esc += ch
                if self.esc == "\x1b[" or (self.esc.startswith("\x1b[") and not re.match(r"[@-~]", ch)):
                    continue
                if not self.esc.startswith("\x1b["):      # two-char escape: ignore
                    self.esc = ""; continue
                self._csi(self.esc[2:-1], ch); self.esc = ""; continue
            if ch == "\x1b": self.esc = ch
            elif ch == "\r": self.x = 0
            elif ch == "\n": self._nl()
            elif ch == "\b": self.x = max(0, self.x - 1)
            elif ch == "\t": self.x = min(self.c - 1, (self.x // 8 + 1) * 8)
            elif ch >= " ":
                if self.x >= self.c:
                    self.x = 0; self._nl()
                self.lines[self.y][self.x] = ch; self.x += 1

    def _csi(self, params, final):
        nums = [int(n) if n.isdigit() else 0 for n in params.lstrip("?").split(";")] if params else []
        if final == "J" and (nums[:1] in ([2], [3])):
            self.lines = [[" "] * self.c for _ in range(self.r)]
        elif final == "J":
            for yy in range(self.y + 1, self.r): self.lines[yy] = [" "] * self.c
            self.lines[self.y][self.x:] = [" "] * (self.c - self.x)
        elif final == "K":
            self.lines[self.y][self.x:] = [" "] * (self.c - self.x)
        elif final in "Hf":
            self.y = min(self.r - 1, max(0, (nums[0] if nums else 1) - 1))
            self.x = min(self.c - 1, max(0, (nums[1] if len(nums) > 1 else 1) - 1))

    def text(self):
        return ["".join(l).rstrip() for l in self.lines]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True); ap.add_argument("--timing", required=True)
    ap.add_argument("--out", required=True); ap.add_argument("--label", required=True)
    ap.add_argument("--size", default="1920x1080"); ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--font-px", type=int, default=30); ap.add_argument("--tail", type=float, default=1.0)
    a = ap.parse_args()
    W, H = map(int, a.size.split("x"))
    font = ImageFont.truetype(FONT, a.font_px); hfont = ImageFont.truetype(FONT, int(a.font_px * 0.62))
    cw = int(round(font.getlength("M"))) if hasattr(font, "getlength") else font.getsize("M")[0]; lh = int(a.font_px * 1.32); top = int(a.font_px * 1.9); pad = int(a.font_px * 1.2)
    cols, rows = (W - 2 * pad) // cw, (H - top - pad) // lh

    data = open(a.log, "rb").read()
    if data.startswith(b"Script started"):
        data = data[data.index(b"\n") + 1:]
    chunks, pos, t = [], 0, 0.0
    for d, n in read_timing(a.timing):
        t += d; chunks.append((t, data[pos:pos + n])); pos += n
    total = (chunks[-1][0] if chunks else 0) + a.tail

    ff = subprocess.Popen(["taskset", "-c", "0", "nice", "-n", "10", "ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-filter_threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(a.fps), "-i", "-", "-threads", "1", "-c:v", "libx264", "-x264-params", "threads=1",
                           "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", a.out], stdin=subprocess.PIPE)
    scr, ci, last_txt, frame = Screen(cols, rows), 0, None, None
    nframes = int(total * a.fps) + 1
    for fi in range(nframes):
        tf = fi / a.fps
        while ci < len(chunks) and chunks[ci][0] <= tf:
            scr.feed(chunks[ci][1]); ci += 1
        txt = scr.text()
        if txt != last_txt:
            img = Image.new("RGB", (W, H), BG); dr = ImageDraw.Draw(img)
            dr.rectangle([0, 0, W, top - int(a.font_px * 0.5)], fill=HDR_BG)
            dr.text((pad, int(a.font_px * 0.35)), a.label, font=hfont, fill=HDR_FG)
            for i, line in enumerate(txt):
                if line:
                    dr.text((pad, top + i * lh), line, font=font, fill=FG)
            frame, last_txt = img.tobytes(), txt
        ff.stdin.write(frame)
    ff.stdin.close(); ff.wait()
    json.dump({"log": a.log, "timing": a.timing, "label": a.label, "fps": a.fps, "duration_s": nframes / a.fps,
               "bytes": pos, "grid": [cols, rows]}, open(os.path.splitext(a.out)[0] + ".json", "w"), indent=1)
    print(f"{a.out}: {nframes} frames, {cols}x{rows} grid, {pos} bytes")

if __name__ == "__main__":
    main()
