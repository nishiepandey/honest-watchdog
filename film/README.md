# Film: how it was made

`honest-watchdog-final.mp4` — 2:40.5, 1920×1080, 30 fps, captions burned in (English SRT alongside). Every capture shot is a **LIVE** recording of QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU) with QEMU's emulated Intel 6300ESB, made on 2026-12-15 between 14:51 and 15:02 UTC.

The dashboard is `host/dash/hwdash.py --live --qmp <vm>/output/qmp.sock` at `?scale=film`, recorded with headless Chromium + `film/tools/cdp_record.mjs`; each recorded frame is shown for its true host-clock duration. Fault and event times per take are in `film/captures/<CAP>/`.

## Shots

| Shot | Film time | Source | Status | Run id |
|---|---|---|---|---|
| SH01A cold open | 0:00–0:10 | NAIVE hang, fault +25 s | LIVE | `film-CAP-02-20261215T145959Z` |
| SH07 naive | 0:34.8–0:58 | the same take, continuous | LIVE | `film-CAP-02-20261215T145959Z` |
| SH09 honest hang | 0:59.5–1:22 | `hwfault hang ctrl` → DETECT 0.3 s → RESTART → HEALTHY | LIVE | `film-CAP-03-20261215T145146Z` |
| SH11 escalation | 1:23.5–1:45 | `hwfault crashloop ctrl` → 3 restarts → ESCALATE (fault +1.3 s) → KICKS WITHHELD → QMP WATCHDOG FIRED (+2.8 s) → new boot, `Previous reset: WATCHDOG: ctrl: 3 restarts in 60s, still dying` (+1.8 s); continuous, no cut | LIVE | `film-CAP-04-20261215T145635Z` |
| SH12a runaway | 1:49.5–1:54 | `hwfault runaway` (highest FIFO priority a thread may take) → STALE → reset | LIVE | `film-CAP-05-20261215T145529Z` |
| SH12b killsup | 1:45–1:49.5 | `hwfault killsup` → reset | LIVE | `film-CAP-06-20261215T145250Z` |
| SH14b spin | 2:12.5–2:17.5 | `hwfault spin ctrl` → DETECT → RESTART → HEALTHY | LIVE | `film-CAP-07S-20261215T145347Z` |
| SH16 identity | 2:25–2:34 | `uname -a`, `pci-tool` line 8086/25ab "6300ESB Watchdog Timer", `wdtop -1` over ssh; recorded with script(1) and re-typeset with timing preserved; wdtop's one clear-screen code (7 bytes) is rendered as blank lines so the uname/PCI lines stay visible, and the label says so; the on-screen note cites evidence/target/first-run/README.md §3 | LIVE (terminal) | `film/captures/CAP-08/t.log` |
| SH15 chart | 2:17.5–2:25 | `evidence/bench/bench-20261215T143716Z/charts/detect.svg`, rendered as-is | measured (LIVE bench) | `bench-20261215T143716Z` |
| SH14 diagram | 1:55.5–2:12.5 | `docs/diagrams/architecture.svg` | diagram | — |
| SH02–SH06, SH08, SH10, SH13, SH17 | — | title, lesson, chapter and end plates (`tools/plates_hw.py`) | original graphic | — |

## Numbers
- The one spoken number ("Across 20 injected hangs, the supervisor caught the stall in a median of 318 milliseconds") comes from `evidence/bench/bench-20261215T143716Z` (`summary.json`, hang.detect_ms p50 317.5 ms, rounded half up). That bench used a 3 s crash-loop window; the film's takes use the product default of 60 s.
- On-screen numbers inside captures (e.g. "kicks stopped → WATCHDOG event: 2.77 s") are the dashboard's live computation for that take.

## Narration and music
- Amazon Polly, voice Ruth, generative engine, us-east-1, mp3 24 kHz; text in `film/narration/lines.json`, SSML and per-line manifest in `film/narration/ssml/ruth/` and `film/narration/out/ruth/manifest.json`.
- Original score generated in code (`film/score/score.py`, numpy synthesis, no samples, seed 20261215); cues from the real events (`film/score/cues.json`). Silence from the escalation until the QEMU reset.

## Rebuild
`python3 film/tools/compose_hw.py --final --facts film/facts.json` (needs the recorded captures under `film/captures/*/browser/`, which are not in git).
