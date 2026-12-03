#!/usr/bin/env python3
"""Start a fresh benchmark namespace, preserving previous data and deployments."""
import concurrent.futures,json,secrets
from common import LOCAL,inventory,ssh,upload,ROOT
from setup import secret_file
nodes=inventory()['nodes']
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
 list(pool.map(lambda h:ssh(h,'sudo systemctl stop bench-rivet-runner bench-rivet-engine bench-workerd bench-gateway',timeout=180),nodes))
old=(LOCAL/'object-prefix').read_text().strip();new='sweep-'+secrets.token_hex(6)
(LOCAL/'object-prefix').write_text(new)
def update(h):
 d=LOCAL/'deploy'/h['name']
 previous=json.loads((d/'engine.json').read_text())['object_storage']['primary']['azure']['prefix']
 for name in ['engine.json','operator.json','workerd.env','bench-workerd.service','bench-gateway.service']:
  p=d/name;secret_file(p,p.read_text().replace(previous,new));upload(h,p,'/opt/slow-writes-bench/'+name)
 ssh(h,f'mkdir -p /var/lib/rivet/bench-{new}/rivet /var/lib/rivet/bench-{new}/workerd; sudo cp /opt/slow-writes-bench/bench-workerd.service /opt/slow-writes-bench/bench-gateway.service /etc/systemd/system/; sudo systemctl daemon-reload')
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(update,nodes))
print('Fresh isolated namespace prepared. Run scripts/bootstrap.py next.')
