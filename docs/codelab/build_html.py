#!/usr/bin/env python3
"""Render docs/codelab/index.md into one self-contained HTML page (GitHub Pages ready).

Standard library only. It understands the subset of Markdown the codelab uses:
  # title, ## step + "Duration: m:ss", ### sub-heading, paragraphs, - and 1. lists
  (with indented continuation lines and indented code fences), ``` fences, pipe
  tables, > quotes, "> aside positive|negative" boxes, `code`, **bold**, [text](url).

Honesty rule: every <!-- TO-VERIFY ... --> marker is rendered as a visible
"Expected, not yet verified" label, never hidden. --strict fails while any remain.

Usage: python3 docs/codelab/build_html.py [-i index.md] [-o index.html] [--strict]
"""
import argparse
import html
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERIFY_RE = re.compile(r"<!--\s*TO-VERIFY([^>]*?)-->")
OTHER_COMMENT_RE = re.compile(r"<!--.*?-->")


def inline(text):
    """Escape and apply inline markup. Code spans are set aside first, so bold or
    links may wrap them and nothing inside them is interpreted."""
    codes = []

    def keep_code(m):
        codes.append(m.group(1))
        return "\x00C%d\x00" % (len(codes) - 1)

    s = _inline_plain(re.sub(r"`([^`]+)`", keep_code, text))
    return re.sub(r"\x00C(\d+)\x00", lambda m: "<code>" + html.escape(codes[int(m.group(1))]) + "</code>", s)


def _inline_plain(s):
    verify = []

    def keep_verify(m):
        verify.append(m.group(1).strip(" :"))
        return "\x00V%d\x00" % (len(verify) - 1)

    s = VERIFY_RE.sub(keep_verify, s)
    s = OTHER_COMMENT_RE.sub("", s)
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])", r"<em>\1</em>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
               lambda m: '<a href="%s">%s</a>' % (html.escape(m.group(2)), m.group(1)), s)

    def put_verify(m):
        note = verify[int(m.group(1))]
        title = (' title="%s"' % html.escape(note)) if note else ""
        return '<span class="verify"%s>Expected, not yet verified%s</span>' % (
            title, (": " + html.escape(note)) if note else "")

    return re.sub(r"\x00V(\d+)\x00", put_verify, s)


def slug(text, used):
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "step"
    s, n = base, 2
    while s in used:
        s, n = "%s-%d" % (base, n), n + 1
    used.add(s)
    return s


def parse_blocks(lines):
    """Turn a list of lines into HTML block elements."""
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped == "---":
            i += 1
            continue
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            indent = len(line) - len(line.lstrip())
            body, i = [], i + 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i][indent:] if lines[i][:indent].strip() == "" else lines[i])
                i += 1
            i += 1
            if lang == "cards":
                cards = []
                for row in body:
                    if not row.strip():
                        continue
                    parts = [x.strip() for x in row.split("|")] + ["", ""]
                    cards.append('<div class="card"><div class="cv">%s</div><div class="cl">%s</div><div class="cs">%s</div></div>' % (
                        inline(parts[0]), inline(parts[1]), inline(parts[2])))
                out.append('<div class="cards">%s</div>' % "".join(cards))
                continue
            cls = (' class="lang-%s"' % html.escape(lang)) if lang else ""
            out.append("<pre><code%s>%s</code></pre>" % (cls, html.escape("\n".join(body))))
            continue
        im = re.match(r"^!\[([^\]]*)\]\(([^)\s]+)\)$", stripped)
        if im:
            out.append('<figure><img src="%s" alt="%s" loading="lazy"><figcaption>%s</figcaption></figure>' % (
                html.escape(im.group(2)), html.escape(im.group(1)), inline(im.group(1))))
            i += 1
            continue
        am = re.match(r"^aside (positive|negative)$", stripped)
        if am:
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
            chunk = []
            while i < len(lines) and lines[i].strip():
                chunk.append(lines[i])
                i += 1
            out.append('<aside class="%s"><span class="aside-label">%s</span>%s</aside>' % (
                am.group(1), "Tip" if am.group(1) == "positive" else "Watch out", "\n".join(parse_blocks(chunk))))
            continue
        if stripped.startswith("### "):
            out.append("<h3>%s</h3>" % inline(stripped[4:]))
            i += 1
            continue
        if stripped.startswith(">"):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            first = quote[0].strip() if quote else ""
            m = re.match(r"aside (positive|negative)$", first)
            if m:
                out.append('<aside class="%s">%s</aside>' % (m.group(1), "\n".join(parse_blocks(quote[1:]))))
            else:
                out.append("<blockquote>%s</blockquote>" % "\n".join(parse_blocks(quote)))
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            def cells(row):
                return [c.strip() for c in row.strip().strip("|").split("|")]
            head = cells(line)
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            t = ["<table><thead><tr>"] + ["<th>%s</th>" % inline(c) for c in head] + ["</tr></thead><tbody>"]
            for r in rows:
                t.append("<tr>" + "".join("<td>%s</td>" % inline(c) for c in r) + "</tr>")
            t.append("</tbody></table>")
            out.append("".join(t))
            continue
        lm = re.match(r"^(\s*)([-*]|\d+\.)\s+", line)
        if lm:
            ordered = lm.group(2)[0].isdigit()
            base = len(lm.group(1))
            items = []
            while i < len(lines):
                cur = lines[i]
                m2 = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", cur)
                if m2 and len(m2.group(1)) == base and (m2.group(2)[0].isdigit()) == ordered:
                    items.append([m2.group(3)])
                    i += 1
                    continue
                if cur.strip() == "":
                    # a blank line ends the list unless the next line is indented under it
                    if i + 1 < len(lines) and lines[i + 1].startswith(" " * (base + 2)) and lines[i + 1].strip():
                        items[-1].append("")
                        i += 1
                        continue
                    nxt = re.match(r"^(\s*)([-*]|\d+\.)\s+", lines[i + 1]) if i + 1 < len(lines) else None
                    if nxt and len(nxt.group(1)) == base and nxt.group(2)[0].isdigit() == ordered:
                        i += 1
                        continue
                    break
                if cur.startswith(" " * (base + 1)) and items:
                    items[-1].append(cur[base + 2:] if cur[:base + 2].strip() == "" else cur.strip())
                    i += 1
                    continue
                break
            tag = "ol" if ordered else "ul"
            parts = []
            for it in items:
                if len(it) == 1:
                    parts.append("<li>%s</li>" % inline(it[0]))
                else:
                    first_para = [it[0]]
                    k = 1
                    while k < len(it) and it[k].strip() and not re.match(r"^\s*(```|[-*]\s|\d+\.\s)", it[k]):
                        first_para.append(it[k].strip())
                        k += 1
                    rest = parse_blocks(it[k:])
                    parts.append("<li>%s%s</li>" % (inline(" ".join(first_para)), "".join(rest)))
            out.append("<%s>%s</%s>" % (tag, "".join(parts), tag))
            continue
        para = []
        while i < len(lines):
            s = lines[i].strip()
            if not s or s.startswith(("```", ">", "### ", "|", "---")) or re.match(r"^([-*]|\d+\.)\s+", s):
                break
            para.append(s)
            i += 1
        ptxt = inline(" ".join(para))
        if ptxt.startswith("<strong>OBSERVED</strong>"):
            out.append('<p class="obs"><span class="badge ok">Observed on target</span>%s</p>' % ptxt[len("<strong>OBSERVED</strong>"):])
        else:
            out.append("<p>%s</p>" % ptxt)
    return out


def parse_duration(s):
    m = re.match(r"(\d+):(\d\d)$", s)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def build(md_text):
    lines = md_text.splitlines()
    title = "Codelab"
    preamble, steps, cur = [], [], None
    for line in lines:
        if line.startswith("# ") and title == "Codelab":
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "duration": "", "lines": []}
            steps.append(cur)
            continue
        if cur is not None and not cur["lines"] and not cur["duration"] and line.startswith("Duration:"):
            cur["duration"] = line.split(":", 1)[1].strip()
            continue
        (cur["lines"] if cur is not None else preamble).append(line)

    used = set()
    nav, body = [], []
    total = 0
    for n, st in enumerate(steps, 1):
        st["id"] = slug(st["title"], used)
        total += parse_duration(st["duration"])
    for n, st in enumerate(steps, 1):
        dur = ('<span class="dur">%s</span>' % html.escape(st["duration"])) if st["duration"] else ""
        nav.append('<li><a href="#%s" data-step="%d"><span class="num">%d</span><span class="t">%s</span>%s</a></li>' % (
            st["id"], n - 1, n, inline(st["title"]), dur))
        prev_link = ('<a class="btn ghost" href="#%s">&larr; Back</a>' % steps[n - 2]["id"]) if n > 1 else "<span></span>"
        next_link = ('<a class="btn" href="#%s">Next: %s &rarr;</a>' % (steps[n]["id"], inline(steps[n]["title"]))) if n < len(steps) else '<a class="btn" href="https://github.com/nishiepandey/honest-watchdog">Done &mdash; open the repository &rarr;</a>'
        body.append(
            '<section class="step" id="%s"><div class="kicker">Step %d of %d</div><h2>%s</h2>%s%s'
            '<div class="stepnav">%s%s</div></section>' % (
                st["id"], n, len(steps), inline(st["title"]),
                ('<p class="duration">&#9201; %s</p>' % html.escape(st["duration"])) if st["duration"] else "",
                "\n".join(parse_blocks(st["lines"])), prev_link, next_link))

    # Markers quoted inside `code spans` are mentions, not markers.
    n_verify = len(VERIFY_RE.findall(re.sub(r"`[^`\n]*`", "", md_text)))
    banner = ""
    if n_verify:
        banner = ('<div class="pending">Every block marked <strong>Observed on target</strong> is real output from '
                  'QNX 8.0 on QEMU. %d expected-output block(s) are marked <strong>Expected, not yet verified</strong>.</div>' % n_verify)
    mins = ("%d h %02d min" % (total // 3600, (total % 3600) // 60)) if total >= 3600 else "%d min" % (total // 60)
    page = TEMPLATE.format(
        title=html.escape(title), total=mins, nsteps=len(steps), first=steps[0]["id"] if steps else "", nav="\n".join(nav), banner=banner,
        preamble="\n".join(parse_blocks(preamble)), body="\n".join(body))
    return page, n_verify


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="Codelab: write a QNX 8.0 hardware-watchdog driver and a supervisor that kicks it only for real progress, on QEMU.">
<style>
:root {{ --fg:#1b1f24; --muted:#5b6672; --bg:#ffffff; --soft:#f5f7fa; --line:#dde3ea; --accent:#0f9d6b; --accent2:#0b7a53;
        --ink:#0b1016; --code:#0f1620; --codefg:#e6edf3; --ok:#e7f6ee; --okb:#13865a; --warn:#fff6e0; --warnb:#a86200; --bad:#fdecea; --badb:#c0392b; }}
* {{ box-sizing:border-box; }}
html {{ scroll-behavior:smooth; }}
body {{ margin:0; font:17px/1.65 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; color:var(--fg); background:var(--bg); }}
.hero {{ background:radial-gradient(1200px 400px at 80% -10%,#1f3b2f 0,transparent 60%),linear-gradient(180deg,#0b1016,#111a24); color:#eef3f7; padding:44px 36px 34px; }}
.hero .eyebrow {{ color:#7ee0b4; font-weight:700; letter-spacing:.12em; text-transform:uppercase; font-size:.78rem; }}
.hero h1 {{ margin:.35em 0 .2em; font-size:2.1rem; line-height:1.2; max-width:900px; }}
.hero .tag {{ color:#b8c4cf; font-size:1.1rem; margin:0 0 18px; }}
.chips {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:22px; }}
.chip {{ border:1px solid #2d3a47; background:#141e29; color:#cfd8e1; border-radius:999px; padding:3px 12px; font-size:.85rem; }}
.actions {{ display:flex; gap:10px; flex-wrap:wrap; }}
.btn {{ display:inline-block; background:var(--accent); color:#fff !important; text-decoration:none; font-weight:600; padding:9px 16px; border-radius:8px; font-size:.95rem; }}
.btn:hover {{ background:var(--accent2); }}
.btn.ghost {{ background:transparent; color:var(--fg) !important; border:1px solid var(--line); }}
.hero .btn.ghost {{ color:#e6edf3 !important; border-color:#3a4855; }}
.progress {{ position:sticky; top:0; z-index:5; height:4px; background:#e9eef3; }}
.progress span {{ display:block; height:100%; width:0; background:var(--accent); transition:width .25s; }}
.wrap {{ display:flex; align-items:flex-start; }}
nav {{ position:sticky; top:4px; width:310px; flex:none; max-height:calc(100vh - 4px); overflow:auto; background:var(--soft);
       border-right:1px solid var(--line); padding:18px 10px; }}
nav .navhead {{ display:block; width:100%; text-align:left; background:none; border:none; cursor:default; font-size:.78rem; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); padding:0 10px 8px; }}
nav ol {{ list-style:none; margin:0; padding:0; }}
nav a {{ display:flex; gap:10px; align-items:flex-start; padding:7px 10px; border-radius:8px; color:var(--fg); text-decoration:none; font-size:.9rem; line-height:1.35; }}
nav a:hover {{ background:#e8edf2; }}
nav a.active {{ background:#dff3ea; font-weight:600; }}
nav a.done .num {{ background:var(--okb); }}
nav .dur {{ margin-left:auto; color:var(--muted); font-size:.78rem; padding-left:6px; white-space:nowrap; }}
.num {{ flex:none; display:inline-block; width:1.7em; height:1.7em; line-height:1.7em; text-align:center; border-radius:50%;
        background:#8a96a3; color:#fff; font-size:.76rem; font-weight:700; }}
nav a.active .num {{ background:var(--accent); }}
main {{ flex:1; min-width:0; max-width:920px; padding:18px 44px 90px; }}
section.step {{ padding:18px 0 34px; border-bottom:1px solid var(--line); }}
.kicker {{ color:var(--accent2); font-weight:700; font-size:.8rem; letter-spacing:.08em; text-transform:uppercase; }}
h2 {{ font-size:1.65rem; margin:.2em 0 .1em; line-height:1.25; }}
h3 {{ font-size:1.15rem; margin-top:1.8em; }}
.duration {{ color:var(--muted); font-size:.88rem; margin:0 0 14px; }}
pre {{ position:relative; background:var(--code); color:var(--codefg); border-radius:10px; padding:34px 18px 16px; overflow:auto; font-size:.84rem; line-height:1.5; }}
pre .copy {{ position:absolute; top:8px; right:8px; border:1px solid #2f3b47; background:#18222d; color:#c7d2dc; border-radius:6px; font-size:.75rem; padding:2px 8px; cursor:pointer; opacity:.85; }}
pre .copy:hover {{ opacity:1; }}
code {{ font-family:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:.88em; }}
p code, li code, td code, aside code {{ background:#eef1f4; color:#1b1f24; padding:1px 5px; border-radius:4px; }}
.cards {{ display:grid; grid-template-columns:repeat(3,1fr); gap:12px; margin:18px 0 22px; }}
.card {{ border:1px solid var(--line); border-radius:12px; padding:14px 16px; background:linear-gradient(180deg,#fff,#f7faf9); }}
.card .cv {{ font-size:1.6rem; font-weight:800; color:var(--accent2); line-height:1.1; }}
.card .cl {{ font-weight:600; margin-top:4px; font-size:.92rem; }}
.card .cs {{ color:var(--muted); font-size:.8rem; margin-top:2px; }}
figure {{ margin:18px 0; }}
figure img {{ width:100%; border:1px solid var(--line); border-radius:10px; }}
figcaption {{ color:var(--muted); font-size:.85rem; margin-top:6px; }}
table {{ border-collapse:collapse; margin:14px 0; font-size:.9rem; display:block; overflow-x:auto; }}
th, td {{ border:1px solid var(--line); padding:7px 11px; text-align:left; vertical-align:top; }}
th {{ background:var(--soft); }}
blockquote {{ margin:14px 0; padding:10px 18px; border-left:4px solid var(--line); background:var(--soft); border-radius:0 8px 8px 0; }}
aside {{ margin:16px 0; padding:12px 18px; border-radius:10px; }}
aside p {{ margin:.3em 0; }}
.aside-label {{ display:block; font-weight:700; font-size:.78rem; letter-spacing:.06em; text-transform:uppercase; margin-bottom:2px; }}
aside.positive {{ background:var(--ok); border-left:4px solid var(--okb); }} aside.positive .aside-label {{ color:var(--okb); }}
aside.negative {{ background:var(--bad); border-left:4px solid var(--badb); }} aside.negative .aside-label {{ color:var(--badb); }}
.badge {{ display:inline-block; font-size:.72rem; font-weight:700; letter-spacing:.05em; text-transform:uppercase; border-radius:999px; padding:1px 9px; margin-right:8px; vertical-align:1px; }}
.badge.ok {{ background:var(--ok); color:var(--okb); border:1px solid var(--okb); }}
p.obs {{ margin-bottom:4px; }}
.verify {{ display:inline-block; background:var(--warn); color:var(--warnb); border:1px solid var(--warnb); border-radius:999px;
           padding:0 9px; font-size:.75rem; font-weight:700; }}
.pending {{ background:var(--warn); border:1px solid #e6c37a; border-radius:10px; padding:10px 16px; margin:18px 0; font-size:.92rem; }}
.stepnav {{ display:flex; justify-content:space-between; gap:12px; margin-top:26px; }}
a {{ color:#0a6e4a; }}
body.paged section.step {{ display:none; border-bottom:none; }}
body.paged section.step.current {{ display:block; }}
body.paged .preamble {{ display:none; }}
.viewall {{ display:block; margin:14px 10px 0; font-size:.82rem; color:var(--muted); background:none; border:none; cursor:pointer; text-decoration:underline; padding:0; }}
footer {{ color:var(--muted); font-size:.85rem; padding:24px 44px 40px; border-top:1px solid var(--line); }}
@media (max-width: 900px) {{ body {{ font-size:16px; }} .hero .tag {{ font-size:1rem; }} .cards {{ grid-template-columns:repeat(2,1fr); }} .wrap {{ display:block; }} nav .navhead {{ cursor:pointer; font-size:.9rem; padding:4px 10px; }} nav .navhead::after {{ content:" \\25BE"; }} nav:not(.open) ol, nav:not(.open) .viewall {{ display:none; }} nav {{ padding:10px 8px; }} nav {{ position:static; width:auto; max-height:none; border-right:none; border-bottom:1px solid var(--line); }}
  main {{ padding:10px 18px 70px; }} .hero {{ padding:30px 20px 24px; }} .hero h1 {{ font-size:1.6rem; }} }}
@media print {{ body.paged section.step {{ display:block; }} nav, .progress, .stepnav, pre .copy {{ display:none; }} }}
</style></head>
<body>
<header class="hero">
<div class="eyebrow">QNX 8.0 codelab &middot; Honest Watchdog</div>
<h1>{title}</h1>
<p class="tag">Only real progress feeds the dog. Write a hardware-watchdog driver and a supervisor that kicks it only when every critical process proves progress &mdash; then watch the hardware reset a hung machine.</p>
<div class="chips"><span class="chip">QNX SDP 8.0</span><span class="chip">QEMU x86_64 &middot; emulated Intel 6300ESB</span><span class="chip">{nsteps} steps</span><span class="chip">about {total}</span><span class="chip">C &middot; libpci &middot; resource manager &middot; pulses</span></div>
<div class="actions"><a class="btn" href="#{first}">Start the codelab &rarr;</a><a class="btn ghost" href="https://github.com/nishiepandey/honest-watchdog">Source on GitHub</a></div>
</header>
<div class="progress"><span id="bar"></span></div>
<div class="wrap">
<nav id="nav"><button class="navhead" id="navtoggle" type="button">Steps <span class="navcount">{nsteps}</span></button><ol>
{nav}
</ol><button class="viewall" id="viewall" type="button">Show all steps on one page</button></nav>
<main>
{banner}
<div class="preamble">{preamble}</div>
{body}
</main></div>
<footer>Honest Watchdog &middot; Apache-2.0 &middot; <a href="https://github.com/nishiepandey/honest-watchdog">github.com/nishiepandey/honest-watchdog</a></footer>
<script>
(function () {{
  var steps = Array.prototype.slice.call(document.querySelectorAll("section.step"));
  var links = Array.prototype.slice.call(document.querySelectorAll("nav a[data-step]"));
  var bar = document.getElementById("bar"), paged = true;
  document.querySelectorAll("pre").forEach(function (pre) {{
    var b = document.createElement("button"); b.className = "copy"; b.type = "button"; b.textContent = "Copy";
    b.addEventListener("click", function () {{
      var t = pre.querySelector("code") ? pre.querySelector("code").innerText : pre.innerText;
      (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(function () {{ b.textContent = "Copied"; setTimeout(function () {{ b.textContent = "Copy"; }}, 1200); }}, function () {{}});
    }});
    pre.appendChild(b);
  }});
  function idx() {{ var h = location.hash.slice(1); for (var i = 0; i < steps.length; i++) if (steps[i].id === h) return i; return 0; }}
  function show() {{
    var i = idx();
    steps.forEach(function (s, k) {{ s.classList.toggle("current", k === i); }});
    links.forEach(function (a, k) {{ a.classList.toggle("active", k === i); a.classList.toggle("done", k < i); }});
    bar.style.width = (steps.length ? (100 * (i + 1) / steps.length) : 0) + "%";
    if (paged && location.hash) window.scrollTo(0, document.querySelector(".progress").offsetTop);
  }}
  document.body.classList.add("paged");
  var nav = document.getElementById("nav");
  document.getElementById("navtoggle").addEventListener("click", function () {{ nav.classList.toggle("open"); }});
  links.forEach(function (a) {{ a.addEventListener("click", function () {{ nav.classList.remove("open"); }}); }});
  window.addEventListener("hashchange", show);
  document.addEventListener("keydown", function (e) {{
    if (!paged || e.target.tagName === "INPUT") return;
    var i = idx();
    if (e.key === "ArrowRight" && i < steps.length - 1) location.hash = steps[i + 1].id;
    if (e.key === "ArrowLeft" && i > 0) location.hash = steps[i - 1].id;
  }});
  document.getElementById("viewall").addEventListener("click", function () {{
    paged = !paged; document.body.classList.toggle("paged", paged);
    this.textContent = paged ? "Show all steps on one page" : "Show one step at a time";
  }});
  show();
}})();
</script>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-i", "--input", default=str(HERE / "index.md"))
    ap.add_argument("-o", "--output", default=str(HERE / "index.html"))
    ap.add_argument("--strict", action="store_true", help="fail if any TO-VERIFY marker remains")
    a = ap.parse_args()
    md = Path(a.input).read_text(encoding="utf-8")
    page, n_verify = build(md)
    Path(a.output).write_text(page, encoding="utf-8")
    print("wrote %s (%d bytes); TO-VERIFY markers remaining: %d" % (a.output, len(page), n_verify))
    if a.strict and n_verify:
        print("strict: not publishable until every TO-VERIFY block is replaced by observed output", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
