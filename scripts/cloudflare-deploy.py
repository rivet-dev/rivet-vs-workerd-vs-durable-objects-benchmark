#!/usr/bin/env python3
"""Deploy the shared Durable Object app to Cloudflare under a random Worker name.

Needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID (Workers Scripts edit,
Account Analytics read). The workers.dev URL is public, so the deployment
refuses requests without a random shared token, stored as a Worker secret.
"""
import json,os,secrets,subprocess,urllib.request
from common import ROOT,LOCAL
from setup import secret_file

WRANGLER='wrangler@4.169.1'
state_path=LOCAL/'cloudflare.json'
state=json.loads(state_path.read_text()) if state_path.exists() else {'name':'scb-'+secrets.token_hex(4),'token':secrets.token_hex(24)}
account=os.environ['CLOUDFLARE_ACCOUNT_ID']
config=json.loads((ROOT/'durable-object/app/wrangler.json').read_text())
config.update({'name':state['name'],'main':str(ROOT/'durable-object/app/index.js'),'workers_dev':True,'account_id':account})
deploy_dir=LOCAL/'cloudflare';deploy_dir.mkdir(exist_ok=True)
(deploy_dir/'wrangler.json').write_text(json.dumps(config,indent=2)+'\n')
run=lambda *args,**kw:subprocess.run(['npx','--yes',WRANGLER,*args,'--config',str(deploy_dir/'wrangler.json')],cwd=deploy_dir,check=True,text=True,**kw)
run('deploy')
run('secret','put','BENCH_TOKEN',input=state['token'],capture_output=True)

def api(path):
    request=urllib.request.Request(f'https://api.cloudflare.com/client/v4/accounts/{account}{path}',headers={'Authorization':'Bearer '+os.environ['CLOUDFLARE_API_TOKEN']})
    return json.load(urllib.request.urlopen(request,timeout=30))
subdomain=api('/workers/subdomain')['result']['subdomain']
namespaces=api('/workers/durable_objects/namespaces?per_page=1000')['result']
namespace=next(n for n in namespaces if n.get('script')==state['name'] and n.get('class')=='LoadActor')
state.update({'url':f"https://{state['name']}.{subdomain}.workers.dev",'namespace_id':namespace['id'],'script':state['name']})
secret_file(state_path,json.dumps(state,indent=2)+'\n')
print('Cloudflare deployment ready; URL and token saved in .local/cloudflare.json')
