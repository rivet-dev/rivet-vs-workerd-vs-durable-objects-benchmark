// Container copy of driver/churn.mjs: same actor cycle (60 s life, one 64-byte write every 10 s +/-20%,
// replace on retire), self-staged from env, summarising one hold and posting it to the loadgen Worker.
import http from 'node:http';
import { monitorEventLoopDelay } from 'node:perf_hooks';
import WebSocket from 'ws';

const E = process.env;
const TARGET_URL = E.TARGET_URL, RUN = E.RUN, SHARD = Number(E.SHARD), SHARDS = Number(E.SHARDS), TARGET = Number(E.TARGET), LEVEL = Number(E.LEVEL);
const RAMP = Number(E.RAMP_MS || 30000), SETTLE = Number(E.SETTLE_MS || 30000), HOLD = Number(E.HOLD_MS || 120000);
const START_AT = Number(E.START_AT || 0), lifetime = 60000, SEED = 20261106;
const pause = ms => new Promise(r => setTimeout(r, Math.ceil(Math.max(0, ms))));
function random(seed) { let x = seed >>> 0; return () => { x = (Math.imul(x, 1664525) + 1013904223) >>> 0; return x / 4294967296; }; }
let connected = 0, opening = 0, stopping = false, connectAttempts = 0, connectFailed = 0, dropped = 0, errors = 0, retries = 0;
let holdStart = Infinity, holdEnd = Infinity;
const inHold = t => t >= holdStart && t < holdEnd;
const H = { acked: 0, le1: 0, le2: 0, le5: 0, failed: 0, failedReasons: {}, connectFailed: 0, dropped: 0, lat: [], connected: [], connectAttempts0: 0 };
const loop = monitorEventLoopDelay({ resolution: 10 }); loop.enable();
function endpoint(key) { const u = new URL(TARGET_URL); u.protocol = 'wss:'; u.pathname = '/' + encodeURIComponent(key); u.search = new URLSearchParams({ token: E.BENCH_TOKEN || '' }); return u.toString(); }
async function cycle(slot, generation) {
  const key = `${RUN}-${SHARD}-${slot.index}-${generation}`;
  const rng = random(SEED + SHARD * 100000 + slot.index * 7919 + generation);
  connectAttempts++; opening++;
  const socket = new WebSocket(endpoint(key), { handshakeTimeout: 30000 }); slot.socket = socket;
  let held = false, established = false, retiring = false, born = 0, closed = false, lost = false, pending = null;
  let readyResolve, readyReject, closeResolve;
  const ready = new Promise((a, b) => { readyResolve = a; readyReject = b; });
  const closure = new Promise(a => { closeResolve = a; });
  const timer0 = setTimeout(() => { readyReject(Error('connect_timeout')); socket.terminate(); }, 45000);
  socket.on('error', () => readyReject(Error('socket_error')));
  socket.on('message', raw => {
    let reply; try { reply = JSON.parse(raw.toString()); } catch { errors++; return; }
    if (reply.type === 'connected' && !held) { clearTimeout(timer0); held = true; established = true; connected++; opening--; born = performance.now(); readyResolve(); }
    else if (reply.type === 'write_result' && pending?.seq === reply.seq) {
      const p = pending; pending = null; clearTimeout(p.timer); const ms = performance.now() - p.start;
      if (inHold(Date.now())) { H.acked++; if (ms <= 1000) H.le1++; if (ms <= 2000) H.le2++; if (ms <= 5000) H.le5++; H.lat.push(ms); }
      p.resolve();
    } else if (reply.type === 'error') { errors++; if (pending) { fail('application_error'); clearTimeout(pending.timer); pending.reject(Error('application_error')); pending = null; } }
  });
  const fail = reason => { if (!stopping && inHold(Date.now())) { H.failed++; H.failedReasons[reason] = (H.failedReasons[reason] || 0) + 1; } };
  socket.on('close', code => {
    clearTimeout(timer0); closed = true;
    if (!established && code === 1012 && !stopping) { readyReject(Object.assign(Error('retry'), { retryable: true })); closeResolve(); return; }
    if (held) { held = false; connected--; }
    if (!stopping && !retiring && established) { lost = true; dropped++; if (inHold(Date.now())) H.dropped++; }
    if (pending) { fail('closed'); clearTimeout(pending.timer); pending.reject(Error('closed')); pending = null; }
    readyReject(Error('closed_before_ready')); closeResolve();
  });
  try { await ready; } catch (e) { opening--; if (!e.retryable) { connectFailed++; if (inHold(Date.now())) H.connectFailed++; } socket.terminate(); throw e; }
  let due = born + rng() * 10000, seq = 0;
  try {
    try {
      while (!stopping && !closed && due < born + lifetime) {
        await Promise.race([pause(due - performance.now()), closure]);
        if (stopping || closed || performance.now() >= born + lifetime) break;
        const current = seq++;
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => { pending = null; fail('timeout'); reject(Error('write_timeout')); }, 30000);
          pending = { seq: current, start: performance.now(), timer, resolve, reject };
          socket.send(JSON.stringify({ type: 'write', seq: current, payload: `${current}:`.padEnd(64, 'x').slice(0, 64) }));
        });
        due += 10000 * (.8 + rng() * .4);
      }
    } catch (e) { if (!lost) throw e; }
    if (lost) return;
    while (!stopping && !closed && performance.now() < born + lifetime) await Promise.race([pause(born + lifetime - performance.now()), closure]);
    if (stopping || lost) return;
    if (closed) throw Error('closed_before_retirement');
    retiring = true; socket.send(JSON.stringify({ type: 'retire' }));
    let t; try { await Promise.race([closure, new Promise((_, b) => { t = setTimeout(() => b(Error('retire_timeout')), 15000); })]); } finally { clearTimeout(t); }
  } finally { if (!closed) socket.close(); }
}
// Observe mode as in the sustained sweeps: a failed object is recorded and the slot moves on to a fresh one.
async function runSlot(slot, delay) {
  await pause(delay); let failures = 0;
  for (let generation = 0; !stopping; generation++) {
    for (let attempt = 0; !stopping; attempt++) {
      try { await cycle(slot, generation); failures = 0; break; }
      catch (e) {
        if (e.retryable && attempt < 5) { retries++; await pause(100 * 2 ** attempt); continue; }
        if (!stopping) errors++;
        failures++; await pause(Math.min(5000, 100 * 2 ** (failures - 1)) * (0.5 + Math.random())); break;
      }
    }
  }
}
const slots = [];
function status() { return { run: RUN, shard: SHARD, level: LEVEL, target: TARGET, connected, opening, connect_attempts: connectAttempts, connect_failed: connectFailed, dropped, errors, retries, hold: [holdStart, holdEnd], now: Date.now() }; }
http.createServer((req, res) => { res.setHeader('content-type', 'application/json'); res.end(JSON.stringify(status())); }).listen(8080, '0.0.0.0');
const t0 = Math.max(Date.now(), START_AT);
await pause(t0 - Date.now());
const lateMs = Date.now() - START_AT;
// Ramp: new slots spread over RAMP ms (Nathan asked for 30 s), then SETTLE, then the hold.
for (let i = 0; i < TARGET; i++) { const s = { index: i, socket: null }; slots.push(s); runSlot(s, ((i * SHARDS + SHARD) / (TARGET * SHARDS)) * RAMP); }
holdStart = t0 + RAMP + SETTLE; holdEnd = holdStart + HOLD;
await pause(holdStart - Date.now());
H.connectAttempts0 = connectAttempts; loop.reset();
const sampler = setInterval(() => H.connected.push(connected), 1000);
await pause(holdEnd - Date.now() + 31000); // let writes sent in the hold finish or time out (30 s write timeout)
clearInterval(sampler);
const v = H.lat.sort((a, b) => a - b), q = p => v.length ? v[Math.min(v.length - 1, Math.floor(v.length * p))] : null;
const summary = { ...status(), late_start_ms: lateMs, t0, hold_ms: HOLD, ramp_ms: RAMP, settle_ms: SETTLE,
  writes_due: TARGET * HOLD / 10000, acked: H.acked, acked_le_1s: H.le1, acked_le_2s: H.le2, acked_le_5s: H.le5,
  write_failed: H.failed, write_failed_reasons: H.failedReasons, connect_failed_in_hold: H.connectFailed, dropped_in_hold: H.dropped,
  connect_attempts_in_hold: connectAttempts - H.connectAttempts0,
  connected_min: H.connected.length ? Math.min(...H.connected) : null, connected_mean: H.connected.length ? H.connected.reduce((a, b) => a + b, 0) / H.connected.length : null,
  p50_ms: q(.5), p90_ms: q(.9), p99_ms: q(.99), p999_ms: q(.999), max_ms: v.length ? v[v.length - 1] : null,
  event_loop_p99_ms: loop.percentile(99) / 1e6, event_loop_max_ms: loop.max / 1e6 };
stopping = true; for (const s of slots) s.socket?.close();
for (let i = 0; i < 5; i++) {
  try { const r = await fetch(E.REPORT_URL, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(summary) }); if (r.ok) break; } catch {}
  await pause(2000);
}
console.log(JSON.stringify(summary));
setTimeout(() => process.exit(0), 1000);
