#!/usr/bin/env python3
"""Record host CPU and memory without adding a dependency to either application."""
import json,os,sys,time
from pathlib import Path
out=Path(sys.argv[1]);out.parent.mkdir(parents=True,exist_ok=True)
previous=None
with out.open('a',buffering=1) as stream:
 while True:
  ticks=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:]))
  total=sum(ticks[:8]);idle=ticks[3]+ticks[4]
  mem={line.split(':')[0]:int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines()}
  sample={'timestamp_ms':round(time.time()*1000),'cpu_count':os.cpu_count(),'memory_total_bytes':mem['MemTotal'],'memory_used_bytes':mem['MemTotal']-mem['MemAvailable']}
  if previous:
   dt=total-previous[0];sample['cpu_cores_used']=(1-(idle-previous[1])/dt)*os.cpu_count() if dt else 0
  stream.write(json.dumps(sample)+'\n');previous=(total,idle);time.sleep(5)
