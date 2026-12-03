#!/usr/bin/env python3
"""Run the churn workload: Rivet and the workerd cluster one at a time on the same machines, Cloudflare from the load generators alone."""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
import math
import shlex
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from common import ROOT, LOCAL, inventory, ssh, upload, download_gzip
from placement import manifest, validate

REMOTE = '/opt/slow-writes-bench'
INFRA = inventory()

def parallel(hosts, fn):
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        return list(pool.map(fn, hosts))

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')

def control(host, route='status', data=None):
    command = 'curl -fsS --max-time 10 '
    if data is not None: command += '-H "Content-Type: application/json" -d ' + shlex.quote(json.dumps(data)) + ' '
    return json.loads(ssh(host, command + 'http://127.0.0.1:9500/' + route).stdout)

def status(): return parallel(INFRA['loadgens'], control)

def valid(states, count):
    if states and 'ready_slots' in states[0]:
        return sum(s['ready_slots'] for s in states)==count and sum(s['connected']+s['opening']+s.get('retrying',0) for s in states)==count and all(s['errors']==0 and s['connect_errors']==0 for s in states)
    return sum(s['connected'] for s in states) == count and all(s['errors'] == 0 and s['connect_errors'] == 0 for s in states)

def start(platform, name, scenario, config):
    def service(host):
        stop = 'bench-workerd bench-gateway' if platform == 'rivet' else 'bench-rivet-runner bench-rivet-engine'
        start = 'bench-rivet-engine bench-rivet-runner' if platform == 'rivet' else 'bench-gateway bench-workerd'
        ssh(host, f'sudo systemctl stop {stop}; sudo systemctl start {start}', timeout=180)
        if platform == 'workerd':
            # Each instance answers GET /ready on its cluster address once it serves.
            ssh(host, f"for i in $(seq 1 60); do curl -fsS --max-time 2 http://{host['private_ip']}:7000/ready >/dev/null && exit 0; sleep 2; done; exit 1", timeout=180)
        if platform == 'rivet':
            # Read only the runtime knobs from the live process, never its credentials.
            program="import json,pathlib,subprocess; pid=subprocess.check_output(['systemctl','show','bench-rivet-engine','-p','MainPID','--value'],text=True).strip(); values=dict(v.split('=',1) for v in pathlib.Path('/proc/'+pid+'/environ').read_text().split('\\0') if '=' in v); print(json.dumps({k:values.get(k) for k in ['TOKIO_WORKER_THREADS','TOKIO_WORKER_THREADS_SUBTRACT']}))"
            runtime=json.loads(ssh(host,'python3 -c '+shlex.quote(program)).stdout)
            expected=config.get('rivet_tokio_worker_threads')
            assert runtime=={'TOKIO_WORKER_THREADS':str(expected) if expected is not None else None,'TOKIO_WORKER_THREADS_SUBTRACT':None}, 'Runtime differs from workload; run scripts/configure-runtime.py first'
    def sampler(host):
        upload(host,ROOT/'scripts/sample-host.py',REMOTE+'/sample-host.py')
        ssh(host,f'sudo systemctl stop bench-sampler 2>/dev/null || true; sudo systemctl reset-failed bench-sampler 2>/dev/null || true; sudo systemd-run --unit=bench-sampler --uid={INFRA.get("admin_user", "rivet")} python3 {REMOTE}/sample-host.py {REMOTE}/results/{name}/{platform}/host.ndjson')
    if platform == 'cloudflare':
        endpoints = json.loads((LOCAL/'cloudflare.json').read_text())['url']
        parallel(INFRA['loadgens'],sampler)
    else:
        parallel(INFRA['nodes'], service)
        parallel(INFRA['nodes']+INFRA['loadgens'],sampler)  # load generators too, to confirm client CPU stays low
        endpoints = ','.join(f"http://{h['private_ip']}:{6420 if platform == 'rivet' else 8080}" for h in INFRA['nodes'])
    def driver(item):
        shard, host = item
        driver_file = 'churn.mjs' if scenario == 'churn' else 'main.mjs'
        upload(host,ROOT/'driver'/driver_file,REMOTE+'/driver/'+driver_file)
        args = f'{REMOTE}/node/bin/node {REMOTE}/driver/{driver_file} --platform {platform} --endpoints {endpoints} --run {name} --shard {shard} --shards {len(INFRA["loadgens"])} --out {REMOTE}/results/{name}/{platform} --host 0.0.0.0 --port 9500' + (' --observe 1' if OBSERVE else '')
        ssh(host, f'sudo systemctl stop bench-driver 2>/dev/null || true; sudo systemctl reset-failed bench-driver 2>/dev/null || true; sudo systemd-run --unit=bench-driver --uid={INFRA.get("admin_user", "rivet")} --property=LimitNOFILE=1048576 --property=WorkingDirectory={REMOTE} --property=EnvironmentFile={REMOTE}/driver.env {args}')
    parallel(list(enumerate(INFRA['loadgens'])), driver)
    deadline = time.monotonic() + 90
    while True:
        try:
            status(); return
        except Exception:
            if time.monotonic() > deadline: raise
            time.sleep(3)

def collect(name, platform, dest):
    def fetch(item):
        shard, host = item
        for filename in ('samples.ndjson', 'events.ndjson'):
            if filename == 'events.ndjson':
                download_gzip(host, f'{REMOTE}/results/{name}/{platform}/{filename}', dest/f'shard-{shard}-{filename}.gz')
                continue
            result = ssh(host, f'cat {REMOTE}/results/{name}/{platform}/{filename}', timeout=180)
            (dest / f'shard-{shard}-{filename}').write_text(result.stdout)
    parallel(list(enumerate(INFRA['loadgens'])), fetch)
    def fetch_lg(host):
        r=ssh(host,f'cat {REMOTE}/results/{name}/{platform}/host.ndjson 2>/dev/null || true',timeout=120,check=False)
        (dest/(host['name']+'-host.ndjson')).write_text(r.stdout)
    parallel(INFRA['loadgens'],fetch_lg)
    if platform == 'cloudflare': return
    prefix=(LOCAL/'object-prefix').read_text().strip()
    def fetch_host(host):
        result=ssh(host,f'cat {REMOTE}/results/{name}/{platform}/host.ndjson',timeout=120)
        (dest / (host['name']+'-host.ndjson')).write_text(result.stdout)
        if platform == 'workerd':
            # The gateway's own per-minute call counts: the source of workerd's storage cost (scripts/cost.py).
            result=ssh(host,f'cat /var/lib/rivet/bench-{prefix}/gateway-counts.ndjson 2>/dev/null || true',timeout=120)
            (dest / (host['name']+'-gateway.ndjson')).write_text(result.stdout)
            # Supervisor restarts (Restart=always): count and the journal lines with timestamps.
            r=ssh(host,"systemctl show -p NRestarts -p Restart -p RestartUSec bench-workerd bench-gateway; journalctl -u bench-workerd -u bench-gateway -o short-iso --no-pager | grep -E 'Scheduled restart|Main process exited|Started|Stopped|Failed' || true",timeout=120,check=False)
            (dest / (host['name']+'-restarts.txt')).write_text(r.stdout)
            # workerd's own --verbose log, kept per node for cause analysis.
            try:download_gzip(host,'/var/log/slow-writes-bench/workerd.log',dest/(host['name']+'-workerd.log.gz'))
            except Exception as e:print('workerd log fetch failed',host['name'],e,flush=True)
    parallel(INFRA['nodes'],fetch_host)

def stop():
    parallel(INFRA['loadgens'], lambda h: ssh(h,'sudo systemctl stop bench-driver',check=False))
    parallel(INFRA['nodes']+INFRA['loadgens'],lambda h:ssh(h,'sudo systemctl stop bench-sampler',check=False))

def run(platform, name, smoke=False, scenario="held", workload=None, levels=None):
    dest = ROOT / ('.local/smoke' if smoke else 'results') / name / platform
    if (dest/'run.json').exists():
        raise RuntimeError(f'Run already exists: {dest}; choose a new --name')
    dest.mkdir(parents=True, exist_ok=True)
    config_path = ROOT/(workload or 'workload-sustained-6nodes.json')
    config = json.loads(config_path.read_text())
    if levels is not None:
        assert levels==sorted(set(levels)) and all(n in config['levels'] for n in levels), 'Select ordered levels from the workload'
        config['levels']=levels
    expected={'write_interval_ms':10000,'write_jitter_fraction':0.2,'payload_bytes':64,'rows_per_actor':16}
    assert all(config[k]==v for k,v in expected.items()), 'Workload metadata must match the two fixtures and shared driver'
    assert (platform=='cloudflare')==(config['nodes']==0), 'Only the Cloudflare workload runs without platform nodes'
    assert len(INFRA['nodes'])==config['nodes'], 'Inventory must match the workload node count'
    assert all(n % len(INFRA['loadgens']) == 0 for n in config['levels']), 'Levels must divide evenly across load generators'
    metadata = {'platform': platform, 'run': name, 'workload': config, 'node_count':len(INFRA['nodes']), 'loadgen_count':len(INFRA['loadgens']), 'stages': [], 'started_ms': round(time.time()*1000), 'complete': False}
    metadata['node_sizes']=dict(Counter(h['size'] for h in INFRA['nodes']))
    metadata['loadgen_sizes']=dict(Counter(h['size'] for h in INFRA['loadgens']))
    if not smoke:
        sources=['rivet/app/index.ts','rivet/engine/overrides.json','durable-object/app/index.js','durable-object/app/wrangler.json','gateway/s3-to-azure.mjs','driver/churn.mjs','versions.json','versions.sha256.json','pnpm-lock.yaml','pricing.json','pricing-cloudflare.json']
        if str(config_path.relative_to(ROOT)) not in sources:sources.append(str(config_path.relative_to(ROOT)))
        hashes={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in sources}
        manifest_path=dest.parent/'source-sha256.json'
        if manifest_path.exists():assert json.loads(manifest_path.read_text())==hashes,'Benchmark source changed between platforms'
        save(manifest_path,hashes)
        for source in sources:
            target=dest.parent/'source'/source;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((ROOT/source).read_bytes())
    if OBSERVE:metadata['mode']='observe'
    save(dest/'run.json', metadata)
    start(platform, name, scenario, config)
    try:
        for level in ([8] if smoke else config['levels']):
            parallel(INFRA['loadgens'], lambda h: control(h,'stage',{'target':level//len(INFRA['loadgens']), 'level':level}))
            deadline = time.monotonic() + 180
            while True:
                states = status()
                if valid(states, level): break
                if any(s['errors'] or s['connect_errors'] for s in states) or time.monotonic() > deadline:
                    if OBSERVE:
                        if time.monotonic() > deadline:print(f'{platform} {level}: OBSERVE: population not ready after ramp deadline; continuing',flush=True);break
                    else:raise RuntimeError(f'{platform} {level}: population not ready: {states}')
                time.sleep(3)
            print(f'{platform}: {level} actors connected; settling', flush=True)
            if platform == 'rivet':
                placement=manifest(); validate(placement, node_count=len(INFRA['nodes']), tablet_count=config['rivet_tablets']); save(dest/f'placement-{level}.json',placement)
            until = time.time() + (10 if smoke else config['settle_seconds'])
            measure_start = until if smoke else math.ceil(until/60)*60
            while time.time() < measure_start:
                time.sleep(min(5, max(0,measure_start-time.time())))
                st=status()
                if OBSERVE:observed.append({'phase':'settle','level':level,'t_ms':round(time.time()*1000),'states':st})
                else:assert valid(st,level), 'population changed during settling'
            before = status()
            stage = {'actors':level,'node_count':len(INFRA['nodes']),'start_ms':round(measure_start*1000),'before':before}
            duration = (130 if scenario == 'churn' else 30) if smoke else config['measure_seconds']
            end = measure_start+duration
            print(f'{platform}: measuring {level} actors for {duration}s',flush=True)
            while time.time() < end:
                time.sleep(min(10,max(0,end-time.time())))
                states=status()
                if OBSERVE:observed.append({'phase':'hold','level':level,'t_ms':round(time.time()*1000),'states':states})
                else:assert valid(states,level), f'population/errors changed: {states}'
            stage.update({'end_ms':round(end*1000),'after':status()})
            stage['counter_delta_writes'] = sum(s['writes'] for s in stage['after'])-sum(s['writes'] for s in before)
            # Live agents the platform disconnected were replaced at once; a hold allows at most 1% of its lifetimes.
            stage['dropped'] = sum(s.get('dropped',0) for s in stage['after'])-sum(s.get('dropped',0) for s in before)
            if not OBSERVE:
                assert stage['dropped'] <= 0.01*level*5, f'{platform} {level}: {stage["dropped"]} dropped agents during the hold'
                assert stage['counter_delta_writes'] > 0, 'no acknowledged SQLite writes'
            metadata['stages'].append(stage); save(dest/'run.json',metadata)
            if not smoke and level == config['levels'][-1]:
                stop()
            collect(name,platform,dest)
            print(f'{platform}: completed {level} actors, {stage["counter_delta_writes"]} writes',flush=True)
        if smoke and scenario == 'churn':
            subprocess.run([sys.executable,str(ROOT/'scripts/probe-retained.py'),name,platform],check=True)
        metadata.update({'complete':True,'finished_ms':round(time.time()*1000)})
    finally:
        if OBSERVE:save(dest/'observe-status.json',observed)
        stop(); collect(name,platform,dest); save(dest/'run.json',metadata)
    return dest

OBSERVE=False;observed=[]
if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--platform', choices=['rivet','workerd','cloudflare','both'],default='both',help='both = Rivet then workerd on the platform nodes; cloudflare runs with a node-less inventory (BENCH_INVENTORY)')
    parser.add_argument('--name',default=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--scenario',choices=['churn'],default='churn')
    parser.add_argument('--workload',help='Workload JSON, including levels and node count')
    parser.add_argument('--levels',type=int,nargs='+',help='Run only these levels from the workload')
    parser.add_argument('--observe',action='store_true',help='Sustained observe mode: never abort on client errors, population checks or deadlines; ramp, settle and hold the full window and record everything')
    args=parser.parse_args()
    OBSERVE=args.observe
    for platform in (['rivet','workerd'] if args.platform=='both' else [args.platform]):
        print(run(platform,args.name,args.smoke,args.scenario,args.workload,args.levels),flush=True)
