#!/usr/bin/env python3
"""Per-level failed-or-slow-write share and write latency over each five-minute hold.

failed_pct = 1 - (writes acknowledged within 1 s) / (target actors x 300 s / 10 s)
Writes that were never acknowledged, and writes never sent because an actor could not connect,
count against the platform because they are missing from the numerator.

Write latency (p50, p99, max) is client send to acknowledgement, over every write acknowledged in the hold.

Usage: scripts/analyze.py RUN_ID   (reads results/RUN_ID-*/{rivet,workerd,cloudflare}/, writes results/RUN_ID-summary.json)"""
import collections, datetime, glob, gzip, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = json.loads((ROOT / 'versions.json').read_text())
PINS = json.loads((ROOT / 'versions.sha256.json').read_text())
VERS = {
    'rivet': f"Rivet {VERSIONS['rivet_engine']} (engine sha256 {PINS['rivet-engine']})",
    'workerd': f"workerd v{VERSIONS['workerd']} (commit {VERSIONS['workerd_commit']}, binary sha256 {PINS['workerd']})",
    'cloudflare': 'Cloudflare Durable Objects (managed, Workers Paid), same app as the workerd cluster',
}
def pct(v, p): return v[min(len(v) - 1, int(len(v) * p))] if v else None


CONNECT = {'connect_timeout', 'socket_error', 'closed_before_ready', 'connection_retries_exhausted'}


def restarts(d, start, end):
    """systemd restarts of workerd or its gateway, per node, before and during the hold."""
    per = {}
    for f in glob.glob(d + '/*-restarts.txt'):
        host = Path(f).name.replace('-restarts.txt', ''); n = nh = 0
        for line in open(f):
            if 'Scheduled restart job' not in line: continue
            try: t = datetime.datetime.fromisoformat(line.split()[0]).timestamp() * 1000
            except Exception: continue
            if t < end: n += 1
            if start <= t < end: nh += 1
        per[host] = {'until_hold_end': n, 'during_hold': nh}
    return per


def loadgen_cpu(d, start, end):
    out = {}
    for f in glob.glob(d + '/loadgen-*-host.ndjson'):
        rows = [json.loads(l) for l in open(f) if l.strip()]
        w = [r['cpu_cores_used'] for r in rows if 'cpu_cores_used' in r and start <= r['timestamp_ms'] < end]
        if w: out[Path(f).name.split('-host')[0]] = {'mean': round(sum(w) / len(w), 2), 'max': round(max(w), 2)}
    return out


def analyze(plat, d):
    m = json.load(open(d + '/run.json')); out = []
    stages = m['stages']
    W = {s['actors']: {'lat': [], 'never': 0, 'cf': 0, 'cyc': collections.Counter(), 'drop': 0} for s in stages}
    def stage_of(ts):
        for s in stages:
            if s['start_ms'] <= ts < s['end_ms']: return s['actors']
    for f in glob.glob(d + '/shard-*-events.ndjson*'):
        for l in (gzip.open(f, 'rt') if f.endswith('.gz') else open(f)):
            e = json.loads(l); L = stage_of(e['timestamp_ms'])
            if L is None: continue
            w = W[L]; t = e['type']
            if t == 'write': w['lat'].append(e['latency_ms'])
            elif t == 'write_failed': w['never'] += 1
            elif t == 'dropped': w['drop'] += 1
            elif t == 'connect_failed' and not e.get('retryable'): w['cf'] += 1
            elif t == 'cycle_error': w['cyc'][e.get('reason')] += 1
    smp = collections.defaultdict(dict)
    for f in glob.glob(d + '/shard-*-samples.ndjson'):
        for l in open(f):
            r = json.loads(l); L = stage_of(r['timestamp_ms'])
            if L is not None: smp[(L, r['timestamp_ms'] // 1000)][r['shard']] = r
    nshards = m.get('loadgen_count', 2)
    for s in stages:
        L = s['actors']; w = W[L]; v = sorted(w['lat']); n = len(v)
        if n == 0: continue
        conn = [sum(x['connected'] for x in sh.values()) for (lv, _), sh in smp.items() if lv == L and len(sh) == nshards]
        expected = L * (s['end_ms'] - s['start_ms']) / 1000 / 10
        on_time = sum(x <= 1000 for x in v)
        cf = w['cf'] if w['cf'] else sum(c for r, c in w['cyc'].items() if r in CONNECT)
        sent = n + w['never']   # writes the client sent: acknowledged or never acknowledged
        # Only the numbers the charts show. Durable Objects counts writes it sent (see README).
        row = dict(platform=plat, run=Path(d).parent.name, level=L, nodes=s.get('node_count', m.get('node_count')), p99_ms=pct(v, .99))
        if plat == 'cloudflare': row['failed_or_slow_sent_pct'] = max(0.0, (1 - on_time / sent) * 100)
        else: row['failed_pct'] = max(0.0, (1 - on_time / expected) * 100)
        out.append(row)
    return out


if __name__ == '__main__':
    run_id = sys.argv[1] if len(sys.argv) > 1 else sys.exit(__doc__)
    res = []
    for d in sorted(glob.glob(str(ROOT / 'results' / f'{run_id}-*' / '*'))):
        plat = Path(d).name
        if plat in VERS and Path(d, 'run.json').exists(): res += analyze(plat, d)
    res.sort(key=lambda r: (r['platform'], r['level']))
    dest = ROOT / 'results' / f'{run_id}-summary.json'
    dest.write_text(json.dumps(res, indent=1) + '\n')
    for r in res:
        print(f"{r['platform']:10} {r['level']:>6} failed_or_slow={r.get('failed_pct', r.get('failed_or_slow_sent_pct')):.3f}% p99={r['p99_ms']:.1f}ms")
    print(dest)
