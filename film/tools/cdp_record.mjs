#!/usr/bin/env node
// Record a headless Chromium page via the DevTools screencast (no deps; Node >= 22).
// Frames are pixel-exact renders of the real page; we never alter them here.
//
//   node film/tools/cdp_record.mjs --port 9222 --out film/captures/CAP-01/browser \
//        [--url URL] [--width 1920 --height 1080 --scale 1.5] [--quality 92] [--seconds 120] [--close-browser]
//
// Launch Chromium with --force-device-scale-factor=<scale> as well: in testing (Chromium 159,
// 2026-12-14) the Emulation override alone produced 1920x1080 frames; with the launch flag the
// frames are 2880x1620. Measured rate on the capture host (idle): ~29 fps at 1.5x, ~59 fps at 1.0x.
//
// Writes frame_NNNNNN.jpg, frames.jsonl ({i,file,cdp_ts,host_wall_ms}) and meta.json.
// Stop with Ctrl-C or --seconds. Assembly to CFR video is done later by compose.py
// (ffconcat with per-frame durations), under the heavy-job lock.
import fs from 'node:fs';
import path from 'node:path';

const args = Object.fromEntries(process.argv.slice(2).reduce((a, v, i, arr) =>
  (v.startsWith('--') ? [...a, [v.slice(2), arr[i + 1] && !arr[i + 1].startsWith('--') ? arr[i + 1] : true]] : a), []));
const port = +(args.port || 9222), out = args.out, W = +(args.width || 1920), H = +(args.height || 1080);
const scale = +(args.scale || 1.5), quality = +(args.quality || 92), seconds = +(args.seconds || 0);
if (!out) { console.error('--out required'); process.exit(2); }
fs.mkdirSync(out, { recursive: true });

const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = targets.find(t => t.type === 'page');
if (!page) { console.error('no page target'); process.exit(3); }

const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
const send = (method, params = {}) => new Promise((res, rej) => {
  const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params }));
});
const frames = fs.createWriteStream(path.join(out, 'frames.jsonl'));
let n = 0, firstWall = null, lastWall = null, maxGap = 0;

ws.onmessage = async (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    const p = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? p.rej(new Error(JSON.stringify(msg.error))) : p.res(msg.result);
    return;
  }
  if (msg.method === 'Page.screencastFrame') {
    const { data, metadata, sessionId } = msg.params;
    const wall = Date.now();
    ws.send(JSON.stringify({ id: ++id, method: 'Page.screencastFrameAck', params: { sessionId } }));
    n += 1;
    const file = `frame_${String(n).padStart(6, '0')}.jpg`;
    fs.writeFileSync(path.join(out, file), Buffer.from(data, 'base64'));
    if (lastWall !== null) maxGap = Math.max(maxGap, wall - lastWall);
    firstWall ??= wall; lastWall = wall;
    frames.write(JSON.stringify({ i: n, file, cdp_ts: metadata.timestamp, host_wall_ms: wall }) + '\n');
  }
};

await new Promise(r => (ws.onopen = r));
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: scale, mobile: false });
if (args.url) { await send('Page.navigate', { url: args.url }); await new Promise(r => setTimeout(r, 1500)); }
const startWall = Date.now();
await send('Page.startScreencast', { format: 'jpeg', quality, maxWidth: Math.round(W * scale), maxHeight: Math.round(H * scale), everyNthFrame: +(args.nth || 1) });
console.error(`recording ${page.url} at ${W}x${H}@${scale}x -> ${out} (Ctrl-C to stop)`);
// --eval JS [--eval-delay ms]: run JS in the page once, after the screencast is rolling (e.g. press replay Play).
let evalWall = null;
if (args.eval) setTimeout(async () => { evalWall = Date.now(); try { await send('Runtime.evaluate', { expression: args.eval }); } catch (e) { console.error(e); } },
  +(args['eval-delay'] || 0));

let stopping = false;
const stop = async () => {
  if (stopping) return; stopping = true;
  try { await send('Page.stopScreencast'); } catch {}
  frames.end();
  const meta = {
    url: args.url || page.url, browser: version.Browser, viewport: { width: W, height: H, deviceScaleFactor: scale },
    jpeg_quality: quality, frames: n, start_wall_ms: startWall, first_frame_wall_ms: firstWall,
    last_frame_wall_ms: lastWall, max_frame_gap_ms: maxGap, eval: args.eval || null, eval_wall_ms: evalWall,
    note: 'Screencast frames are emitted on repaint; a static page yields few frames. Gaps > 100 ms during motion = recorder drop-out.',
  };
  fs.writeFileSync(path.join(out, 'meta.json'), JSON.stringify(meta, null, 1));
  console.error(`stopped: ${n} frames, max gap ${maxGap} ms`);
  if (args['close-browser']) {
    const bws = new WebSocket(version.webSocketDebuggerUrl);
    bws.onopen = () => { bws.send(JSON.stringify({ id: 1, method: 'Browser.close' })); setTimeout(() => process.exit(0), 800); };
    return;
  }
  ws.close(); process.exit(0);
};
process.on('SIGINT', stop); process.on('SIGTERM', stop);
if (seconds > 0) setTimeout(stop, seconds * 1000);
