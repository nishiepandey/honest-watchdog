#!/usr/bin/env python3
"""ORIGINAL GRAPHIC plates for Honest Watchdog: title, chapter cards, lesson diagrams,
court-case card, end card, YouTube + Devpost thumbnails. PIL only; no logos, no stock imagery,
no imitation of product UI (product UI appears only in REAL CAPTURE shots).

    python3 film/tools/plates_hw.py [--repo-url URL] [--run-id ID] [--out film/plates]

Generic text helpers (centred and letter-spaced text) draw every plate. Fonts: Lato (OFL), Ubuntu Mono (UFL).
Slots left as {REPO_URL} / {RUN_ID} are drawn literally until supplied (never guessed).
"""
import argparse, os
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__)); FILM = os.path.dirname(HERE)
LATO = "/usr/share/fonts/truetype/lato/Lato-%s.ttf"
MONO = "/usr/share/fonts/truetype/ubuntu/UbuntuMono-%s.ttf"
def F(px, w="Regular"): return ImageFont.truetype(LATO % w, px)
def M(px, b=False): return ImageFont.truetype(MONO % ("B" if b else "R"), px)
BG = (9, 12, 18); FG = (226, 231, 238); DIM = (128, 138, 152); FAINT = (52, 60, 72)
GREEN = (72, 214, 140); AMBER = (240, 180, 70); RED = (232, 72, 64)

def canvas(w=1920, h=1080): img = Image.new("RGB", (w, h), BG); return img, ImageDraw.Draw(img)

def spaced(d, cx, y, text, font, fill, spacing=0.14):
    ws = [d.textlength(c, font=font) for c in text]; total = sum(ws) + spacing * font.size * (len(text) - 1)
    x = cx - total / 2
    for c, w in zip(text, ws):
        d.text((x, y), c, font=font, fill=fill); x += w + spacing * font.size
    return total

def ctext(d, cx, y, text, font, fill): d.text((cx - d.textlength(text, font=font) / 2, y), text, font=font, fill=fill)

def kick_rail(d, x0, x1, y, n, stop_at=None, color=GREEN, h=34, gap_color=FAINT):
    """A row of kick marks; after stop_at they stop (a faint dotted rail continues)."""
    d.line([(x0, y), (x1, y)], fill=FAINT, width=2)
    for i in range(n):
        x = x0 + (x1 - x0) * (i + 0.5) / n
        if stop_at is not None and i >= stop_at:
            d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=gap_color); continue
        d.line([(x, y - h / 2), (x, y + h / 2)], fill=color, width=5)

def title(out):
    img, d = canvas()
    spaced(d, 960, 380, "HONEST WATCHDOG", F(124, "Black"), FG, 0.10)
    kick_rail(d, 420, 1500, 590, 24)
    ctext(d, 960, 650, "Only real progress feeds the dog.", F(46, "Light"), FG)
    ctext(d, 960, 960, "QNX 8.0 · QEMU x86_64", F(30), DIM)
    img.save(out)

def chapter(out, num, head, sub, color):
    img, d = canvas()
    ctext(d, 960, 360, num, F(40, "Bold"), color)
    spaced(d, 960, 430, head, F(104, "Black"), FG, 0.08)
    ctext(d, 960, 590, sub, F(44, "Light"), DIM)
    d.line([(860, 690), (1060, 690)], fill=color, width=4)
    img.save(out)

def lesson_watchdog(out):
    """L1: a hardware timer counts down; a kick refills it; empty = reset."""
    img, d = canvas()
    ctext(d, 960, 150, "A hardware watchdog", F(64, "Bold"), FG)
    x0, x1, y0, y1 = 360, 1560, 430, 530
    d.rounded_rectangle([x0, y0, x1, y1], 18, outline=FAINT, width=4)
    d.rounded_rectangle([x0 + 8, y0 + 8, x0 + 8 + (x1 - x0 - 16) * 0.62, y1 - 8], 12, fill=(40, 120, 84))
    ctext(d, 960, y1 + 30, "timer counts down", F(36), DIM)
    d.text((x0, y0 - 80), "software kicks  →  timer refills", font=F(40), fill=GREEN)
    d.text((x1 - d.textlength("empty  →  RESET", font=F(40, "Bold")), y0 - 80), "empty  →  RESET", font=F(40, "Bold"), fill=RED)
    ctext(d, 960, 760, "It resets the computer unless software keeps kicking it.", F(40, "Light"), FG)
    img.save(out)

def lesson_timer(out):
    """L2: the kick comes from a timer thread, not from the work."""
    img, d = canvas()
    ctext(d, 960, 130, "The common pattern: kick on a timer", F(60, "Bold"), FG)
    def box(x, y, w, h, label, sub, col):
        d.rounded_rectangle([x, y, x + w, y + h], 20, outline=col, width=5)
        ctext(d, x + w / 2, y + 34, label, F(44, "Bold"), col); ctext(d, x + w / 2, y + 100, sub, F(32), DIM)
    box(220, 330, 560, 170, "kicker thread", "wakes every 100 ms", GREEN)
    box(220, 600, 560, 170, "main loop", "the real work", RED)
    d.text((500 - d.textlength("STUCK", font=F(36, "Black")) / 2, 790), "STUCK", font=F(36, "Black"), fill=RED)
    box(1180, 450, 520, 190, "watchdog", "keeps getting kicked", GREEN)
    kick_rail(d, 800, 1160, 415, 9, h=26)
    d.polygon([(1160, 400), (1180, 415), (1160, 430)], fill=GREEN)
    d.line([(800, 685), (1160, 560)], fill=FAINT, width=3)
    ctext(d, 980, 650, "no link", F(30), DIM)
    ctext(d, 960, 900, "A kick proves only that the kicker still runs.", F(42, "Light"), FG)
    img.save(out)

def court_card(out):
    img, d = canvas()
    ctext(d, 960, 300, "2013 · a US court case over a car's throttle software", F(50, "Bold"), FG)
    ctext(d, 960, 420, "Expert testimony criticised its watchdog design.", F(58, "Light"), AMBER)
    ctext(d, 960, 600, "Source: Bookout v. Toyota Motor Corp., District Court of Oklahoma County (2013),", F(26), DIM)
    ctext(d, 960, 638, "trial testimony of embedded-software expert Michael Barr.", F(26), DIM)
    img.save(out)

def end_card(out, repo, run_id):
    img, d = canvas()
    spaced(d, 960, 300, "HONEST WATCHDOG", F(100, "Black"), FG, 0.10)
    ctext(d, 960, 440, "Only real progress feeds the dog.", F(46, "Light"), GREEN)
    if repo: ctext(d, 960, 560, repo, M(40, True) if repo.startswith("http") else F(36), FG)
    ctext(d, 960, 700, "QNX 8.0 · QEMU x86_64 (KVM, 1 vCPU) · emulated Intel 6300ESB watchdog", F(30), DIM)
    ctext(d, 960, 745, "Captures: %s · the supervised controller is a demo process; faults injected on purpose" % run_id, F(26), DIM)
    ctext(d, 960, 785, "Narration: Amazon Polly (Ruth, generative) · Original score, generated in code", F(26), DIM)
    img.save(out)

def thumb(out, w, h):
    img, d = canvas(w, h); s = w / 1280
    y = int(70 * s) + (int(70 * s) if h / w > 0.6 else 0)
    ctext(d, w / 2, y, "heartbeat says", F(int(44 * s), "Light"), DIM)
    t = "ALIVE"; f = F(int(150 * s), "Black"); tw = d.textlength(t, font=f); yy = y + int(55 * s)
    d.text((w / 2 - tw / 2, yy), t, font=f, fill=AMBER)
    d.line([(w / 2 - tw / 2 - 20 * s, yy + 105 * s), (w / 2 + tw / 2 + 20 * s, yy + 105 * s)], fill=RED, width=int(14 * s))
    ctext(d, w / 2, yy + int(225 * s), "only progress feeds the dog", F(int(52 * s), "Bold"), GREEN)
    kick_rail(d, w * 0.2, w * 0.8, yy + int(330 * s), 18, stop_at=12, h=int(30 * s))
    bot = h - int(150 * s) if h / w > 0.6 else h - int(140 * s)
    ctext(d, w / 2, bot, "HONEST WATCHDOG", F(int(64 * s), "Black"), FG)
    ctext(d, w / 2, bot + int(78 * s), "QNX 8.0 · QEMU x86_64", F(int(30 * s)), DIM)
    img.save(out)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-url", default="{REPO_URL}"); ap.add_argument("--run-id", default="{RUN_ID}")
    ap.add_argument("--out", default=os.path.join(FILM, "plates"))
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); o = lambda n: os.path.join(a.out, n)
    title(o("title.png"))
    chapter(o("ch1_naive.png"), "1", "NAIVE", "kicks on a timer", AMBER)
    chapter(o("ch2_honest.png"), "2", "HONEST", "kicks only on proven progress", GREEN)
    chapter(o("ch3_escalation.png"), "3", "ESCALATION", "when a restart is not enough", RED)
    chapter(o("ch4_qnx.png"), "4", "HOW QNX DOES IT", "user-space driver · pulses · disconnect pulse · priorities", FG)
    lesson_watchdog(o("lesson1_watchdog.png")); lesson_timer(o("lesson2_timer.png")); court_card(o("lesson3_court.png"))
    end_card(o("endcard.png"), a.repo_url, a.run_id)
    out_dir = os.path.join(FILM, "out"); os.makedirs(out_dir, exist_ok=True)
    thumb(os.path.join(out_dir, "thumbnail_youtube_1280x720_DRAFT.png"), 1280, 720)
    thumb(os.path.join(out_dir, "thumbnail_devpost_1500x1000_DRAFT.png"), 1500, 1000)
    print("plates ->", a.out, "| thumbnails ->", out_dir)

if __name__ == "__main__":
    main()
