#!/usr/bin/env python3
"""Monthly storage cost of each measured hold, from the requests each platform made.

- Rivet: Azure Monitor's per-API Blob transaction counts (scripts/collect.py), priced at S3 rates.
- workerd cluster: the S3 gateway's own per-minute call counts on every node (`*-gateway.ndjson`),
  priced at S3 rates. Calls the gateway answered with a 5xx are not counted.
- Cloudflare Durable Objects: SQLite rows read and written (scripts/collect-cloudflare.py) at Workers
  Paid list price, with no free allowance. `full_bill_monthly_usd` adds requests, duration and Worker CPU.

S3 rates (pricing.json): GET/HEAD $0.0004 per 1,000; PUT/LIST/COPY $0.005 per 1,000; DELETE free.
Each hold's per-minute cost is projected to a 730-hour month.

Usage: scripts/cost.py RUN_ID              (reads results/RUN_ID-*/{rivet,workerd,cloudflare}/,
                                            writes results/RUN_ID-cost.json)
       scripts/cost.py --dirs DIR [DIR...] (price specific run directories; prints only)"""
import argparse, collections, datetime, glob, json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRICES = json.loads((ROOT / 'pricing.json').read_text())
CF = json.loads((ROOT / 'pricing-cloudflare.json').read_text())
MONTH_MINUTES = PRICES['hours_per_month'] * 60
GET, PUT = PRICES['get_head_per_1000'] / 1000, PRICES['put_list_per_1000'] / 1000

# Azure Blob APIs, as Azure Monitor names them, mapped to the S3 request class they correspond to.
AZURE_READ = {'GetBlob', 'GetBlobProperties', 'GetBlobMetadata', 'GetBlockList', 'GetContainerProperties', 'GetContainerMetadata', 'GetBlobServiceProperties'}
AZURE_WRITE = {'PutBlob', 'PutBlock', 'PutBlockList', 'ListBlobs', 'SetBlobProperties', 'SetBlobMetadata', 'CreateContainer', 'AcquireBlobLease', 'RenewBlobLease', 'ReleaseBlobLease'}
AZURE_FREE = {'DeleteBlob', 'BatchDeleteBlob', 'BatchRequest', 'DeleteContainer'}


def s3_rate(op):
    """S3 request class for an S3 API name the gateway received."""
    if op.startswith(('Get', 'Head')): return GET
    if op.startswith(('Put', 'List', 'Copy', 'Create', 'Upload', 'Complete')): return PUT
    if op.startswith(('Delete', 'Abort')): return 0.0
    raise KeyError(f'Unclassified S3 API: {op}; add an explicit rate mapping')


def ms(text): return round(datetime.datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp() * 1000)


def azure_series(path):
    out = collections.defaultdict(dict)
    for s in json.loads(path.read_text())['metrics'][0]['timeseries']:
        name = next((m['value'] for m in s.get('metadatavalues', []) if m['name']['value'].lower() == 'apiname'), 'total')
        for d in s['data']: out[ms(d['timeStamp'])][name] = int(d.get('total') or 0)
    return out


def rivet_minute(counters, totals, stamp):
    units = counters.get(stamp, {})
    total = totals.get(stamp, {}).get('total')
    assert total, f'Missing Azure telemetry for minute {stamp}'
    assert sum(units.values()) == total, f'Azure per-API counts do not reconcile at {stamp}'
    unknown = set(units) - AZURE_READ - AZURE_WRITE - AZURE_FREE
    assert not unknown, f'Unclassified Azure APIs: {unknown}'
    usd = sum(v * (GET if k in AZURE_READ else PUT if k in AZURE_WRITE else 0) for k, v in units.items())
    return usd, units


def gateway_minutes(dest):
    out = collections.defaultdict(collections.Counter)
    files = sorted(dest.glob('*-gateway.ndjson'))
    assert files, f'No gateway counts in {dest}'
    for f in files:
        for line in f.open():
            if not line.strip(): continue
            m = json.loads(line)
            for key, n in m['calls'].items():
                op, _blob, status = (key.split('|') + ['', ''])[:3]
                if status.startswith('5'): continue
                out[m['minute_ms']][op] += n
    return out


def cloudflare_minutes(path):
    usage = json.loads(path.read_text()); out = collections.defaultdict(collections.Counter)
    for r in usage['objects']:
        t = ms(r['dimensions']['datetimeMinute']); s = r['sum']
        out[t]['rows_written'] += s['rowsWritten']; out[t]['rows_read'] += s['rowsRead']; out[t]['duration_gb_s'] += s['duration']
        out[t]['requests'] += s['inboundWebsocketMsgCount'] / CF['inbound_websocket_messages_per_request']
    for r in usage['invocations']: out[ms(r['dimensions']['datetimeMinute'])]['requests'] += r['sum']['requests']
    for r in usage['worker']:
        t = ms(r['dimensions']['datetimeMinute']); out[t]['worker_requests'] += r['sum']['requests']; out[t]['worker_cpu_ms'] += r['sum']['cpuTimeUs'] / 1000
    return out


def cf_rows_usd(u): return u['rows_written'] * CF['rows_written_per_million'] / 1e6 + u['rows_read'] * CF['rows_read_per_million'] / 1e6


def cf_full_usd(u):
    return (cf_rows_usd(u) + u['duration_gb_s'] * CF['duration_per_million_gb_s'] / 1e6 + u['requests'] * CF['do_requests_per_million'] / 1e6
            + u['worker_requests'] * CF['worker_requests_per_million'] / 1e6 + u['worker_cpu_ms'] * CF['worker_cpu_per_million_ms'] / 1e6)


def price(dest):
    dest = Path(dest); platform = dest.name; meta = json.loads((dest / 'run.json').read_text()); rows = []
    if platform == 'rivet': counters, totals = azure_series(dest / 'azure-transactions.json'), azure_series(dest / 'azure-transactions-total.json')
    elif platform == 'workerd': gw = gateway_minutes(dest)
    elif platform == 'cloudflare': cf = cloudflare_minutes(dest / 'cloudflare-usage.json')
    else: raise ValueError(platform)
    for stage in meta['stages']:
        stamps = range(stage['start_ms'], stage['end_ms'], 60000); usd = full = 0.0; units = collections.Counter()
        for t in stamps:
            if platform == 'rivet':
                u_usd, u = rivet_minute(counters, totals, t); usd += u_usd; full += u_usd
            elif platform == 'workerd':
                u = gw.get(t); assert u, f'No gateway counts for minute {t}'
                u_usd = sum(n * s3_rate(op) for op, n in u.items()); usd += u_usd; full += u_usd
            else:
                u = cf.get(t); assert u, f'No Cloudflare usage for minute {t}'
                usd += cf_rows_usd(u); full += cf_full_usd(u)
            units.update(u)
        n = len(stamps)
        rows.append({'platform': platform, 'run': dest.parent.name, 'level': stage['actors'], 'nodes': stage.get('node_count', meta.get('node_count')),
                     'hold': [stage['start_ms'], stage['end_ms']], 'monthly_usd': round(usd / n * MONTH_MINUTES, 2),
                     'full_bill_monthly_usd': round(full / n * MONTH_MINUTES, 2) if platform == 'cloudflare' else None,
                     'units_per_minute': {k: round(v / n, 1) for k, v in sorted(units.items())}})
    return rows


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('run_id', nargs='?'); p.add_argument('--dirs', nargs='+')
    a = p.parse_args()
    dirs = a.dirs or [d for d in sorted(glob.glob(str(ROOT / 'results' / f'{a.run_id}-*' / '*'))) if Path(d).name in ('rivet', 'workerd', 'cloudflare') and Path(d, 'run.json').exists()]
    assert dirs, 'Give RUN_ID or --dirs'
    res = sorted((r for d in dirs for r in price(d)), key=lambda r: (r['platform'], r['level']))
    res = [{k: r[k] for k in ('platform', 'run', 'level', 'nodes', 'monthly_usd')} for r in res]   # only the number the chart shows
    for r in res: print(f"{r['platform']:10} {r['level']:>6} ${r['monthly_usd']:,.0f}/month")
    if not a.dirs:
        dest = ROOT / 'results' / f'{a.run_id}-cost.json'; dest.write_text(json.dumps(res, indent=1) + '\n'); print(dest)
