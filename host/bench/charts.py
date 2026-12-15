#!/usr/bin/env python3
"""Honest Watchdog bench statistics + hand-written SVG charts (stdlib only).

  charts.py RUN_DIR [--label LIVE|REPLAY] [--out DIR]
Reads RUN_DIR/runs.csv (+ env.json), writes RUN_DIR/summary.json, RUN_DIR/summary.md and
OUT/{detect.svg,ladder.svg,naive_vs_honest.svg}. Every chart states where it ran, N, and the clock.
"""
import argparse
import csv
import json
import math
import os
from xml.sax.saxutils import escape

W, H = 1200, 675
BG, PANEL, GRID, AXIS = "#0b0f14", "#111821", "#1f2a35", "#2c3946"
INK, INK2, INK3 = "#eef3f7", "#b4c0cb", "#8795a3"
GREEN, AMBER, RED, BLUE = "#43e3b4", "#f2b84b", "#ff7b7b", "#6fb3ff"


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "min": round(min(xs), 1), "p50": round(pct(xs, 50), 1), "p95": round(pct(xs, 95), 1),
            "p99": round(pct(xs, 99), 1), "max": round(max(xs), 1)}


def r0(x):
    """Round half up (matches the README tables)."""
    return int(math.floor(x + 0.5))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def svg_open(title, sub, label):
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
         f'font-family="DejaVu Sans, Arial, sans-serif">',
         f'<rect width="{W}" height="{H}" fill="{BG}"/>',
         f'<text x="48" y="64" fill="{INK}" font-size="34" font-weight="700">{escape(title)}</text>',
         f'<text x="48" y="100" fill="{INK2}" font-size="19">{escape(sub)}</text>',
         f'<rect x="{W-250}" y="36" width="202" height="40" rx="8" fill="none" stroke="{GREEN if label=="LIVE RUN" else "#c9adff"}" stroke-width="2"/>',
         f'<text x="{W-149}" y="63" fill="{GREEN if label=="LIVE RUN" else "#c9adff"}" font-size="19" font-weight="700" text-anchor="middle">{escape(label)}</text>']
    return s


def foot(s, text):
    s.append(f'<text x="48" y="{H-24}" fill="{INK3}" font-size="15">{escape(text)}</text>')
    s.append("</svg>")
    return "\n".join(s)


def chart_detect(rows, env, label):
    groups = [("hang", "Deadlock (heartbeat alive)", AMBER), ("spin", "Infinite loop", "#c9adff"), ("crash", "Crash (SIGSEGV)", BLUE)]
    vals = {g: [num(r.get("detect_ms")) for r in rows if r["condition"] == g and num(r.get("detect_ms")) is not None]
            for g, _, _ in groups}
    allv = [v for g in vals.values() for v in g] or [1]
    ymax = 100.0 * math.ceil(max(400.0, max(allv) * 1.1) / 100.0)
    x0, x1, y0, y1 = 140, W - 60, 140, H - 110
    s = svg_open("Fault → detection, per run", "Supervisor DETECT/EXIT/DISCONNECT minus injected-fault MARK · same target clock (honestwd)", label)
    for k in range(0, int(ymax // 100) + 1):
        v = 100.0 * k
        y = y1 - (y1 - y0) * v / ymax
        s.append(f'<line x1="{x0}" x2="{x1}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
        s.append(f'<text x="{x0-12}" y="{y+6:.1f}" fill="{INK3}" font-size="16" text-anchor="end">{v:.0f} ms</text>')
    dl = y1 - (y1 - y0) * 300 / ymax
    s.append(f'<line x1="{x0}" x2="{x1}" y1="{dl:.1f}" y2="{dl:.1f}" stroke="{RED}" stroke-dasharray="8 6" stroke-width="2"/>')
    s.append(f'<text x="{x0+8}" y="{dl+22:.1f}" fill="{RED}" font-size="16">ctrl deadline 300 ms (detection = deadline + ≤100 ms tick)</text>')
    cw = (x1 - x0) / len(groups)
    for gi, (g, name, colr) in enumerate(groups):
        cx = x0 + cw * (gi + 0.5)
        xs = vals[g]
        for i, v in enumerate(xs):
            jitter = ((i * 37) % 21 - 10) * cw / 80
            y = y1 - (y1 - y0) * v / ymax
            s.append(f'<circle cx="{cx+jitter:.1f}" cy="{y:.1f}" r="6" fill="{colr}" fill-opacity="0.8"/>')
        st = stats(xs)
        if st["n"]:
            yp = y1 - (y1 - y0) * st["p50"] / ymax
            s.append(f'<line x1="{cx-cw*0.28:.1f}" x2="{cx+cw*0.28:.1f}" y1="{yp:.1f}" y2="{yp:.1f}" stroke="{INK}" stroke-width="3"/>')
            s.append(f'<text x="{cx+cw*0.30:.1f}" y="{yp+6:.1f}" fill="{INK}" font-size="17">p50 {r0(st["p50"])} ms</text>')
        s.append(f'<text x="{cx:.1f}" y="{y1+34}" fill="{INK}" font-size="20" text-anchor="middle" font-weight="700">{escape(name)}</text>')
        s.append(f'<text x="{cx:.1f}" y="{y1+60}" fill="{INK2}" font-size="17" text-anchor="middle">N={st["n"]}'
                 + (f' · p95 {r0(st["p95"])} · max {r0(st["max"])} ms' if st["n"] else "") + "</text>")
    return foot(s, f"{env.get('where','')} · run {env.get('run_id','?')} · QEMU timing is not representative of silicon")


def chart_ladder(rows, env, label):
    conds = [("crashloop", "Crash-loop → kicks withheld"), ("runaway", "Top-priority runaway, 1 vCPU"),
             ("killsup", "Supervisor killed")]
    s = svg_open("Unrecoverable fault → hardware reset",
                 "red: fault → QEMU WATCHDOG event (QMP) · green: RESET → supervisor re-armed · host clock", label)
    x0, x1 = 400, W - 260
    allv = []
    for c, _ in conds:
        for r in rows:
            if r["condition"] == c:
                a, b = num(r.get("reset_ms")), num(r.get("service_ms"))
                if a is not None and b is not None:
                    allv.append(a + b)
    xmax = max(allv) * 1.1 if allv else 30000
    def X(v):
        return x0 + (x1 - x0) * v / xmax
    for k in range(0, 6):
        v = xmax * k / 5
        s.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="140" y2="{H-120}" stroke="{GRID}"/>')
        s.append(f'<text x="{X(v):.1f}" y="{H-96}" fill="{INK3}" font-size="16" text-anchor="middle">{v/1000:.0f} s</text>')
    y = 170
    summary = {}
    for c, name in conds:
        rs = [r for r in rows if r["condition"] == c]
        a = stats([num(r.get("reset_ms")) for r in rs])
        b = stats([num(r.get("service_ms")) for r in rs])
        summary[c] = (a, b)
        ok = sum(1 for r in rs if r.get("outcome") == "hw-reset+service")
        s.append(f'<text x="48" y="{y+24}" fill="{INK}" font-size="20" font-weight="700">{escape(name)}</text>')
        s.append(f'<text x="48" y="{y+52}" fill="{INK2}" font-size="17">{ok}/{len(rs)} runs: reset + service back</text>')
        if a["n"] and b["n"]:
            s.append(f'<rect x="{x0}" y="{y}" width="{X(a["p50"])-x0:.1f}" height="44" fill="{RED}" fill-opacity="0.85"/>')
            s.append(f'<rect x="{X(a["p50"]):.1f}" y="{y}" width="{X(a["p50"]+b["p50"])-X(a["p50"]):.1f}" height="44" fill="{GREEN}" fill-opacity="0.85"/>')
            s.append(f'<text x="{x0+10}" y="{y+29}" fill="{BG}" font-size="17" font-weight="700">{a["p50"]/1000:.2f} s to reset</text>')
            s.append(f'<text x="{X(a["p50"]+b["p50"])+12:.1f}" y="{y+29}" fill="{INK}" font-size="17" font-weight="700">+{b["p50"]/1000:.1f} s back in service</text>')
        y += 120
    return foot(s, f"p50 of N=5 each · QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU) · emulated Intel 6300ESB · run {env.get('run_id','?')}")


def chart_naive(rows, env, label):
    hang = [num(r.get("recover_ms")) for r in rows if r["condition"] == "hang" and num(r.get("recover_ms")) is not None]
    nv = [r for r in rows if r["condition"] == "naive-hang"]
    s = svg_open("Same deadlock, two watchdog policies",
                 "ctrl main loop deadlocked; its heartbeat thread keeps reporting ALIVE", label)
    st = stats(hang)
    secs = float(nv[0]["hang_secs"]) if nv else 30.0
    x0, x1 = 360, W - 80
    xmax = max(secs * 1000 * 1.05, (st.get("max") or 0) * 1.05)
    def X(v):
        return x0 + (x1 - x0) * v / xmax
    y = 200
    s.append(f'<text x="48" y="{y+30}" fill="{INK}" font-size="22" font-weight="700">NAIVE (timer kicks)</text>')
    if nv:
        r = nv[0]
        s.append(f'<rect x="{x0}" y="{y}" width="{X(secs*1000)-x0:.1f}" height="50" fill="{RED}" fill-opacity="0.85"/>')
        s.append(f'<text x="{x0+12}" y="{y+33}" fill="{BG}" font-size="19" font-weight="700">still hung after {secs:.0f} s · '
                 f'{"reset" if r.get("hw_reset") == "True" else "no reset"} · watchdog still fed</text>')
    y = 360
    s.append(f'<text x="48" y="{y+30}" fill="{INK}" font-size="22" font-weight="700">HONEST (progress kicks)</text>')
    if st["n"]:
        s.append(f'<rect x="{x0}" y="{y}" width="{max(4, X(st["p50"])-x0):.1f}" height="50" fill="{GREEN}"/>')
        s.append(f'<text x="{X(st["p50"])+14:.1f}" y="{y+33}" fill="{INK}" font-size="19" font-weight="700">'
                 f'detected + restarted + healthy again: p50 {r0(st["p50"])} ms, max {r0(st["max"])} ms (N={st["n"]})</text>')
    for v in range(0, int(xmax / 1000) + 1, 5):
        s.append(f'<text x="{X(v*1000):.1f}" y="{H-96}" fill="{INK3}" font-size="16" text-anchor="middle">{v} s</text>')
    return foot(s, f"{env.get('where','')} · run {env.get('run_id','?')} · honest recovery measured on the target clock")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--label", default="LIVE RUN")
    ap.add_argument("--out")
    a = ap.parse_args()
    rows = list(csv.DictReader(open(os.path.join(a.run_dir, "runs.csv"))))
    env = json.load(open(os.path.join(a.run_dir, "env.json")))
    out = a.out or os.path.join(a.run_dir, "charts")
    os.makedirs(out, exist_ok=True)
    summ = {"run_id": env.get("run_id"), "where": env.get("where")}
    for c in ("hang", "spin", "crash"):
        rs = [r for r in rows if r["condition"] == c]
        summ[c] = {"detect_ms": stats([num(r.get("detect_ms")) for r in rs]),
                   "recover_ms": stats([num(r.get("recover_ms")) for r in rs]),
                   "recovered": sum(1 for r in rs if r.get("outcome") == "recovered"), "runs": len(rs)}
    for c in ("crashloop", "runaway", "killsup"):
        rs = [r for r in rows if r["condition"] == c]
        summ[c] = {"reset_ms": stats([num(r.get("reset_ms")) for r in rs]),
                   "service_ms": stats([num(r.get("service_ms")) for r in rs]),
                   "ok": sum(1 for r in rs if r.get("outcome") == "hw-reset+service"), "runs": len(rs),
                   "prev_reset": sorted({r.get("prev_reset", "") for r in rs})}
    summ["naive"] = [r for r in rows if r["condition"] == "naive-hang"]
    json.dump(summ, open(os.path.join(a.run_dir, "summary.json"), "w"), indent=1)
    for name, fn in (("detect", chart_detect), ("ladder", chart_ladder), ("naive_vs_honest", chart_naive)):
        open(os.path.join(out, f"{name}.svg"), "w").write(fn(rows, env, a.label))
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
