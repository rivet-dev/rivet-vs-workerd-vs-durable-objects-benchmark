#!/usr/bin/env python3
"""Export Cloudflare's per-minute billable usage for a measured Cloudflare run.

Reads Cloudflare's GraphQL Analytics API, the usage data behind the account's
Workers and Durable Objects bill: Durable Object requests, duration (GB-s at
128 MB per object), SQLite rows read and written and stored bytes, plus the
fronting Worker's requests and CPU time. Needs CLOUDFLARE_API_TOKEN and
CLOUDFLARE_ACCOUNT_ID with Account Analytics read.
"""
import argparse,datetime,json,os,time,urllib.request
from common import ROOT,LOCAL
from measurements import completed_levels

QUERY='''query($a:String!,$s:Time!,$e:Time!,$ns:String!,$sc:String!){viewer{accounts(filter:{accountTag:$a}){
 objects:durableObjectsPeriodicGroups(limit:10000,filter:{namespaceId:$ns,datetimeMinute_geq:$s,datetimeMinute_lt:$e}){
  sum{activeTime duration cpuTime rowsRead rowsWritten inboundWebsocketMsgCount outboundWebsocketMsgCount storageDeletes exceededCpuErrors exceededMemoryErrors fatalInternalErrors}
  max{activeWebsocketConnections memoryUsageBytes} dimensions{datetimeMinute}}
 invocations:durableObjectsInvocationsAdaptiveGroups(limit:10000,filter:{scriptName:$sc,datetimeMinute_geq:$s,datetimeMinute_lt:$e}){
  sum{requests errors wallTime} dimensions{datetimeMinute}}
 worker:workersInvocationsAdaptive(limit:10000,filter:{scriptName:$sc,datetime_geq:$s,datetime_lt:$e}){
  sum{requests errors cpuTimeUs} dimensions{datetimeMinute}}
 storage:durableObjectsSqlStorageGroups(limit:10000,filter:{namespaceId:$ns,datetimeMinute_geq:$s,datetimeMinute_lt:$e}){
  max{storedBytes} dimensions{datetimeMinute}}
}}}'''

def iso(ms):return datetime.datetime.fromtimestamp(ms/1000,datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def fetch(start,end,state):
    body=json.dumps({'query':QUERY,'variables':{'a':os.environ['CLOUDFLARE_ACCOUNT_ID'],'s':iso(start),'e':iso(end),'ns':state['namespace_id'],'sc':state['script']}}).encode()
    request=urllib.request.Request('https://api.cloudflare.com/client/v4/graphql',data=body,headers={'Authorization':'Bearer '+os.environ['CLOUDFLARE_API_TOKEN'],'Content-Type':'application/json'})
    data=json.load(urllib.request.urlopen(request,timeout=60))
    assert not data.get('errors'),data['errors']
    account=data['data']['viewer']['accounts'][0]
    for name,rows in account.items():assert len(rows)<10000,f'{name}: too many rows; split the window'
    return account

def main():
    p=argparse.ArgumentParser();p.add_argument('run');p.add_argument('--wait',action='store_true',help='Wait for every measured minute to reach the analytics API');a=p.parse_args()
    state=json.loads((LOCAL/'cloudflare.json').read_text())
    dest=ROOT/'results'/a.run/'cloudflare';meta=json.loads((dest/'run.json').read_text());completed_levels(meta)
    start=meta['started_ms']//60000*60000;end=((meta.get('finished_ms') or meta['stages'][-1]['end_ms'])+59999)//60000*60000  # an interrupted run ends at its last hold
    measured={m for s in meta['stages'] for m in range(s['start_ms'],s['end_ms'],60000)}
    deadline=time.time()+(1800 if a.wait else 0)
    while True:
        usage=fetch(start,end,state)
        present={round(datetime.datetime.fromisoformat(r['dimensions']['datetimeMinute'].replace('Z','+00:00')).timestamp()*1000) for r in usage['objects']}
        missing=sorted(measured-present)
        if not missing or time.time()>deadline:break
        time.sleep(60)
    assert not missing,f'Analytics missing measured minutes: {[iso(m) for m in missing[:5]]}'
    # Keep only the run's own namespace and Worker; no account or zone identifiers.
    (dest/'cloudflare-usage.json').write_text(json.dumps({'window':[iso(start),iso(end)],'source':'Cloudflare GraphQL Analytics API',**usage},indent=2)+'\n')
    print('cloudflare usage exported',flush=True)

if __name__=='__main__':main()
