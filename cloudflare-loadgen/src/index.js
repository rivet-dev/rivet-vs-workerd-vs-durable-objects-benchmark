import { Container, getContainer } from '@cloudflare/containers';

export class LoadGen extends Container {
  defaultPort = 8080;
  sleepAfter = '20m';
  enableInternet = true;
  async saveReport(r) { await this.ctx.storage.put('report', r); }
  async getReport() { return (await this.ctx.storage.get('report')) ?? null; }
}

const json = (v, s = 200) => new Response(JSON.stringify(v), { status: s, headers: { 'content-type': 'application/json' } });

export default {
  async fetch(req, env) {
    const u = new URL(req.url);
    if (u.searchParams.get('token') !== env.LG_TOKEN) return json({ error: 'forbidden' }, 403);
    const shards = JSON.parse(u.searchParams.get('shards') || '[]'); // [{id, level, shard, shards, run}]
    if (u.pathname === '/start') {
      const cfg = await req.json();
      const out = await Promise.all(cfg.shards.map(async s => {
        const c = getContainer(env.LOADGEN, s.id);
        try {
          await c.start({ enableInternet: true, envVars: {
            TARGET_URL: env.TARGET_URL, BENCH_TOKEN: env.BENCH_TOKEN, RUN: s.run, SHARD: String(s.shard), SHARDS: String(s.shards),
            TARGET: String(s.target), LEVEL: String(s.level), RAMP_MS: String(cfg.ramp_ms), SETTLE_MS: String(cfg.settle_ms),
            HOLD_MS: String(cfg.hold_ms), START_AT: String(cfg.start_at),
            REPORT_URL: `${u.origin}/report?token=${env.LG_TOKEN}&id=${encodeURIComponent(s.id)}` } });
          return { id: s.id, ok: true };
        } catch (e) { return { id: s.id, ok: false, error: String(e) }; }
      }));
      return json(out);
    }
    if (u.pathname === '/report') { await getContainer(env.LOADGEN, u.searchParams.get('id')).saveReport(await req.json()); return json({ ok: true }); }
    if (u.pathname === '/status') {
      return json(await Promise.all(shards.map(async id => {
        const c = getContainer(env.LOADGEN, id);
        const report = await c.getReport();
        let live = null; try { const r = await c.containerFetch('http://c/status', {}, 8080); live = await r.json(); } catch (e) { live = { error: String(e).slice(0, 120) }; }
        return { id, live, report };
      })));
    }
    if (u.pathname === '/stop') { await Promise.all(shards.map(id => getContainer(env.LOADGEN, id).stop().catch(() => {}))); return json({ ok: true }); }
    return json({ error: 'not found' }, 404);
  },
};
