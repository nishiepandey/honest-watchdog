# hwdash — Honest Watchdog host dashboard

One Python 3 file (stdlib only, tested on 3.8) plus one static page (`static/index.html`, no CDNs, no external fonts). It serves http://127.0.0.1:8765 (localhost only) with Server-Sent Events at `/events` and a JSON snapshot at `/api/state`.

## Modes

```sh
# LIVE: QNX 8.0 on QEMU x86_64 (1 vCPU, emulated Intel 6300ESB) must be running
python3 host/dash/hwdash.py --live [--vm ~/qnxvm/honest-watchdog] [--run-id ID] [--port 8765] \
    [--qmp ~/qnxvm/honest-watchdog/output/qmp.sock] [--film]

# REPLAY a recorded run at its recorded timing (page shows "REPLAY · <run_id>", never LIVE)
python3 host/dash/hwdash.py --replay evidence/runs/<run_id> [--speed 1.0]

# SYNTHETIC fixture, only for layout work and film rehearsal (loops; page shows a
# large "SYNTHETIC FIXTURE — not target data" banner)
python3 host/dash/hwdash.py --fixture

# Self-test: parses the fixture and sample lines, checks the page has no external refs
python3 host/dash/hwdash.py --selftest     # exit 0 = pass
```

Film scale (larger type, fewer details, 4 events): add `--film`, or open `http://127.0.0.1:8765/?scale=film`. Below 800 px width (phones) the panels stack.

Stop with Ctrl-C (or SIGTERM); live mode also kills its ssh link.

## What live mode does

- Runs `tools/qnx/tssh.sh /data/hw/wdtop -j` and restarts it with backoff (1, 2, 4, 8 s) whenever it exits or the target is unreachable. If no line arrives for 5 s the ssh is killed and restarted (after a guest reset, an ssh through QEMU user-mode NAT can otherwise hang).
- Tails `<vm>/output/qemu.out` (the serial console, which grows across watchdog resets) from its current end; handles the file not existing yet, truncation and replacement. Polls at 10 Hz.
- Stamps every received line with host `time.monotonic()` and UTC ISO time and appends it to `evidence/runs/<run_id>/stream.jsonl` (`{"mono","utc","src":"wdtop|console|host","line","seq"}`); console lines also go to `evidence/runs/<run_id>/console.log`; `meta.json` records the command and paths. `src:"host"` records are the dashboard's own link events (ssh errors, restarts). Default run id: `live-YYYYmmddTHHMMSSZ` (UTC).
- `--qmp SOCK` (optional): connects to QEMU's QMP socket, sends `qmp_capabilities` and records every QEMU event (WATCHDOG, RESET, ...) with host time into `stream.jsonl` (src `qmp`) and `qmp.jsonl` (same shape as `host/bench/bench.py`). QMP takes one client at a time, so do not run it together with the bench; if the connection is refused hwdash notes it once and keeps retrying every 5 s.
- `--wdtop-cmd 'sh command'` replaces the ssh command; for dev testing only.

Replay reads `stream.jsonl` (and merges a `qmp.jsonl` next to it if the stream has no QEMU events, e.g. a bench run); the same parser and derivation run again, so boot detection and measurements are recomputed, not stored.

## What the page shows, and the honesty rules it follows

- Header: product, mode badge HONEST (green) / NAIVE (red), LIVE / STALE / REPLAY badge, run id, host clock (UTC; in replay the recorded UTC). Source line: "QNX 8.0 · QEMU x86_64 · 1 vCPU · emulated Intel 6300ESB".
- Task cards: state label, progress (must advance), heartbeat labelled "heartbeat (not trusted)", progress age against deadline (bar with a deadline mark; deadlines come from the console SPAWN lines, else the autostart.sh values 300/500/1000 ms), pid, restarts.
- If no wdtop line arrives for > 600 ms (stream clock = host clock in live), the cards and hardware panel are greyed and "TARGET SILENT n.n s — STALE (no data)" counts up; values are labelled "last known". If wdtop answers but the supervisor does not, the cards say SUPERVISOR NOT ANSWERING instead of showing tasks.
- Hardware panel: chip (only once the target's console names it), ARMED, timeout, "last kick N ms ago" as a bar draining toward reset, kicks sent / withheld, chip boot-cause flag, escalation, previous-reset text.
- Verdict line under the header, in words: `WATCHDOG FED — all 3 tasks proved progress`; NAIVE with a sick task: `WATCHDOG STILL FED — ctrl has made no progress for N s` (its badge reads `STALLED — ignored by timer kicks`); HONEST after escalation or when kicks stop: `KICKS WITHHELD — hardware reset in ≤ X ms`.
- The header never says LIVE outside `--live` with fresh data; replay and fixture show `data: FRESH (as recorded)` / `(synthetic)`. `--selftest` checks this (runs the page's badge function under node if installed, plus a static check).
- QEMU WATCHDOG event: banner `HARDWARE WATCHDOG FIRED — machine reset` with `kicks stopped → WATCHDOG event` (host clock), then RESET, then the new-boot banner with `QEMU RESET → supervisor ARMED`. During the gap the overlay reads `REBOOTING — no data` (blue) once QEMU confirmed the reset, or `KICKS STOPPED — reset expected` (amber) after WITHHOLD / owner gone; the red `TARGET SILENT` box is kept for silence with no known cause.
- New boot (autostart line, wdtd "ready", honestwd "BOOT", or wdtop's target clock going backwards; one boot per 15 s): banner (8 s) "MACHINE RESET — new boot detected" with "Previous reset: …" and, when present in the stream, host-clock "kicks withheld → new boot" and "target silent before boot" durations.
- Event log: last 8 classified console events (+ host link events), newest first, each with a text label and a colour. SPAWN/REGISTER and ordinary QNX boot messages are recorded but not listed.
- "DASHBOARD LINK LOST" appears if the page stops hearing from hwdash for 1.5 s.

## Fixture

`fixtures/SYNTHETIC-stream.jsonl` is generated by `fixtures/make_SYNTHETIC_fixture.py`. Every record is invented (`"synthetic": true`, `utc` = `SYNTHETIC+…`): it is not target data, not a measurement, and must never be cited as evidence.

## Known limits

- Chip and per-task deadlines come from wdtop's `hw_backend` / `deadline_ms` when present; otherwise from console lines (or the autostart defaults, labelled as such). The escalation `reason` is shown in the hardware panel when `escalated` is 1.
- Older wdtop builds printed `prev_reset`/`reason` without JSON escaping; hwdash repairs those fields only as a fallback when a line is not valid JSON.
