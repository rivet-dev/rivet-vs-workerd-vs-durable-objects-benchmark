#!/usr/bin/env python3
"""Draw the three result charts (3200x2200 PNG): workerd cluster vs Cloudflare Durable Objects vs Rivet.
Needs Chromium on PATH.

  reliability  share of writes that failed or took longer than 1 s   (summary from scripts/analyze.py)
  latency      p99 write latency                                      (summary from scripts/analyze.py)
  cost         monthly cost of storage requests                       (cost from scripts/cost.py)

Usage: python3 report/charts.py [--summary results/summary.json] [--cost results/cost.json]
                                [--only reliability|latency|cost] [out_dir (default results/)]"""
import argparse,base64,json,math,os,shutil,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];ASSETS=ROOT/'report'/'assets';RES=ROOT/'results'
ap=argparse.ArgumentParser();ap.add_argument('--only');ap.add_argument('--summary',default=str(RES/'summary.json'));ap.add_argument('--cost',default=str(RES/'cost.json'));ap.add_argument('out',nargs='?',default=str(RES));A=ap.parse_args()
OUT=Path(A.out).resolve()
b64=lambda f,t:f'data:{t};base64,'+base64.b64encode((ASSETS/f).read_bytes()).decode()
RLOGO,CLOGO,WLOGO=b64('rivet.svg','image/svg+xml'),b64('cloudflare.svg','image/svg+xml'),b64('workerd.png','image/png')
W,H=1600,1100;PAPER,LINE,INK,SOFT,FAINT='#f9f8f7','#e7e3df','#1a1918','#44403c','#857d76';WDC='#e36a37';CFC='#9a9088'
MONO="'JetBrains Mono',monospace"
LV=[1024,2000,5000,10000,15000,20000,25000,50000];LABELED=(5000,10000,15000,20000,25000)
K=lambda a:f'{round(a/1000):g}K' if a>=1000 else str(a)

summary=json.loads(Path(A.summary).read_text());costs=json.loads(Path(A.cost).read_text()) if Path(A.cost).exists() else []
def pick(platform,field,rows=None):
    return {r['level']:r[field] for r in (summary if rows is None else rows) if r['platform']==platform and r['level'] in LV and r.get(field) is not None}
CFD=pick('cloudflare','failed_pct')

def card(name,three,title,yax,series,fmt,endsub,foot):
    """series: dicts with name, color, pts {level: value}, logo; the last two are the labelled top and bottom lines."""
    w,h,l,r,t,b=1500,770,96,(300 if three else 260),40,86;pw,ph=w-l-r,h-t-b;XM=50000
    x=lambda a:l+a/XM*pw
    if yax['kind']=='log':
        LO,HI,ZB=yax['lo'],yax['hi'],yax.get('zero_gap',0)
        def y(v):
            if v<=0 and ZB:return t+ph
            v=min(max(v,LO),HI);return t+(ph-ZB)-(math.log10(v)-math.log10(LO))/(math.log10(HI)-math.log10(LO))*(ph-ZB)
    else:
        y=lambda v:t+ph-min(max(v,0),yax['max'])/yax['max']*ph
    o=[f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" style="overflow:visible">']
    for v,txt in yax['ticks']:o.append(f'<line x1="{l}" x2="{l+pw}" y1="{y(v)}" y2="{y(v)}" stroke="{LINE}" stroke-width="2"/><text x="{l-16}" y="{y(v)+8}" text-anchor="end" font-size="22" fill="{FAINT}" style="font-family:{MONO}">{txt}</text>')
    if yax.get('zero_gap'):o.append(f'<text x="{l-16}" y="{(y(0)+y(yax["lo"]))/2+6}" text-anchor="end" font-size="18" fill="{FAINT}">⋮</text>')
    for a in range(0,XM+1,10000):o.append(f'<text x="{x(a)}" y="{t+ph+38}" text-anchor="middle" font-size="22" fill="{FAINT}">{K(a) if a else 0}</text>')
    o.append(f'<text x="{l+pw/2}" y="{t+ph+76}" text-anchor="middle" font-size="22" fill="{FAINT}">concurrent actors / Durable Objects</text>')
    pth=lambda pts:' '.join(('M' if i==0 else 'L')+f'{x(a):.1f},{y(v):.1f}' for i,(a,v) in enumerate(pts))
    for s in series:
        lv=sorted(s['pts'])
        for i in range(len(lv)-1):
            a,b2=lv[i],lv[i+1];gap=LV.index(b2)-LV.index(a)>1;wd=s.get('width',6)
            o.append(f'<path d="{pth([(a,s["pts"][a]),(b2,s["pts"][b2])])}" fill="none" stroke="{s["color"]}" stroke-width="{wd-2 if gap else wd}" stroke-linecap="round" stroke-linejoin="round" {"stroke-dasharray=\"10 9\"" if gap else ""}/>')
    for s in series:
        for a,v in s['pts'].items():o.append(f'<circle cx="{x(a):.1f}" cy="{y(v):.1f}" r="{11 if a==LV[-1] else 6.5}" fill="{s["color"]}" stroke="{PAPER}" stroke-width="3"/>')
    lab=lambda X,Y,txt,col,anc='middle':f'<text x="{X:.1f}" y="{Y:.1f}" text-anchor="{anc}" font-size="24" font-weight="700" fill="{col}" style="font-family:{MONO}">{txt}</text>'
    top,bot=series[-2],series[-1]   # top series: above its peaks, below its troughs; bottom series: always above
    for a in LABELED:
        if a in bot['pts']:
            bv=bot['pts'][a]
            if a in top['pts'] and abs(y(top['pts'][a])-y(bv))<34:   # both on (nearly) the same spot: stack left of the dot
                o.append(lab(x(a)-34,y(bv)-50,fmt(top['pts'][a]),top['color'])+lab(x(a)-34,y(bv)-20,fmt(bv),bot['color']));continue
            if yax['kind']!='linear':o.append(lab(x(a),y(bv)-20,fmt(bv),bot['color']))   # linear axis: the bottom line sits on 0, its end label carries the value
        if a in top['pts']:
            tv=top['pts'][a];lv=sorted(top['pts']);i=lv.index(a);nb=[top['pts'][c] for c in lv[max(0,i-1):i+2] if c!=a]
            prv=top['pts'][lv[i-1]] if i>0 else None;nxt=top['pts'][lv[i+1]] if i+1<len(lv) else None
            if all(tv>=v for v in nb):o.append(lab(x(a),y(tv)-20,fmt(tv),top['color']))        # peak: above
            elif all(tv<=v for v in nb):o.append(lab(x(a),y(tv)+38,fmt(tv),top['color']))      # trough: below
            elif prv is not None and prv<tv:o.append(lab(x(a)-14,y(tv)-16,fmt(tv),top['color'],'end'))   # rising: upper left
            else:o.append(lab(x(a)+14,y(tv)-16,fmt(tv),top['color'],'start'))                   # falling: upper right
    if len(series)>2:
        mid=series[0]
        for a in LABELED:
            if a not in mid['pts'] or (a==max(mid['pts']) and max(mid['pts'])<LV[-1]):continue
            my=y(mid['pts'][a])
            if any(a in o2['pts'] and abs(y(o2['pts'][a])-my)<60 for o2 in series[1:]):continue
            ml=sorted(mid['pts']);i=ml.index(a);mv=mid['pts'][a];nb=[mid['pts'][c] for c in ml[max(0,i-1):i+2] if c!=a]
            o.append(lab(x(a),my-20,fmt(mv),mid['color']) if all(mv>=v for v in nb) else (lab(x(a)+16,my+30,fmt(mv),mid['color'],'start') if my+38>t+ph-50 else lab(x(a),my+38,fmt(mv),mid['color'])))   # above peaks, below troughs (beside the dot near the baseline)
    ends=[s for s in series if max(s['pts'])==LV[-1]]   # right-side labels, pushed apart so they never overlap
    placed=[]   # stack from the bottom up: each label stays at its point unless the one below it needs the room
    for yy,s in sorted(((y(s['pts'][LV[-1]]),s) for s in ends),key=lambda p:-p[0]):
        yy=min(yy,t+ph-40)
        if placed and placed[-1][0]-yy<150:yy=placed[-1][0]-150
        placed.append((yy,s))
    for yy,s in placed:
        ty=yy;tx=l+pw+26;v=s['pts'][LV[-1]]
        o.append(f'<image x="{tx}" y="{ty-21}" width="56" height="56" href="{s["logo"]}" preserveAspectRatio="xMidYMid meet"/><text x="{tx+68}" y="{ty-22}" font-size="24" font-weight="600" fill="{SOFT}">{s["name"]}</text><text x="{tx+66}" y="{ty+28}" font-size="52" font-weight="700" fill="{s["color"]}" style="font-family:{MONO}">{fmt(v)}</text><text x="{tx+68}" y="{ty+60}" font-size="22" font-weight="500" fill="{FAINT}">{endsub}</text>')
    for s in series:   # a series that stops short of the last level gets an inline label at its last point
        if s in ends:continue
        a=max(s['pts']);cx,cy=x(a),y(s['pts'][a])
        o.append(f'<image x="{cx+18}" y="{cy-2}" width="40" height="40" href="{s["logo"]}" preserveAspectRatio="xMidYMid meet"/><text x="{cx+66}" y="{cy+14}" font-size="20" font-weight="600" fill="{SOFT}">{s["name"]}</text><text x="{cx+66}" y="{cy+50}" font-size="34" font-weight="700" fill="{s["color"]}" style="font-family:{MONO}">{fmt(s["pts"][a])}<tspan font-size="18" font-weight="500" fill="{FAINT}" style="font-family:Inter,sans-serif"> {endsub} at {K(a)} (highest tested)</tspan></text>')
    o.append('</svg>')
    logo=lambda u,sz:f'<img src="{u}" style="width:{sz}px;height:{sz}px;object-fit:contain">'
    VS=lambda f:f'<span style="color:{FAINT};font-weight:500;font-size:{f}px;margin:0 6px">vs</span>'
    HEAD=(f'{logo(WLOGO,64)}workerd{VS(34)}{logo(CLOGO,78)}Durable Objects{VS(34)}{logo(RLOGO,64)}Rivet' if three else f'{logo(RLOGO,78)}Rivet{VS(40)}{logo(CLOGO,96)}workerd')
    FONTS=Path(os.path.relpath(ASSETS/'fonts',OUT)).as_posix()
    html=f'''<!doctype html><meta charset="utf-8"><style>@font-face{{font-family:"Inter";src:url("{FONTS}/Inter-Variable-latin.woff2") format("woff2");font-weight:100 900}}@font-face{{font-family:"JetBrains Mono";src:url("{FONTS}/JetBrainsMono-Variable-latin.woff2") format("woff2");font-weight:100 800}}*{{box-sizing:border-box;margin:0}}html,body{{width:{W}px;height:{H}px;background:{PAPER};color:{INK};font-family:Inter,"Helvetica Neue",Arial,sans-serif}}svg text{{font-family:Inter,"Helvetica Neue",Arial,sans-serif;font-variant-numeric:tabular-nums}}</style>
<div style="padding:52px 30px 0 50px;height:{H}px;display:flex;flex-direction:column">
<div style="display:flex;align-items:center;justify-content:center;gap:{16 if three else 22}px;font-size:{50 if three else 62}px;font-weight:700;letter-spacing:-.02em">{HEAD}</div>
<div style="margin-top:22px;text-align:center;font-size:28px;font-weight:500;color:{FAINT}">{title}</div>
<div style="margin-top:30px">{"".join(o)}</div>
<div style="margin-top:auto;margin-bottom:34px;margin-left:46px;font-size:14px;color:#a39c95;line-height:1.4">{foot}</div></div>'''
    OUT.mkdir(parents=True,exist_ok=True);page=OUT/f'{name}.html';page.write_text(html)
    chrome=shutil.which('chromium') or shutil.which('chromium-browser') or shutil.which('google-chrome') or 'chromium'
    subprocess.run([chrome,'--headless=new','--no-sandbox','--disable-gpu','--hide-scrollbars','--force-device-scale-factor=2',f'--window-size={W},{H}','--virtual-time-budget=6000',f'--screenshot={OUT/(name+".png")}',f'file://{page}'],check=True,stderr=subprocess.DEVNULL,timeout=90)
    page.unlink();print(OUT/(name+'.png'))

def lines(three,rivet,workerd,cf):
    s=[]
    if three and cf:s.append({'name':'Durable Objects','color':CFC,'pts':cf,'logo':CLOGO,'width':5})
    s.append({'name':'workerd cluster','color':WDC,'pts':workerd,'logo':WLOGO if three else CLOGO})
    s.append({'name':'Rivet','color':INK,'pts':rivet,'logo':RLOGO})
    return s
SETUP='Each actor lives 60 s and writes to SQLite every 10 s; one five-minute hold per level. Rivet 3.1.1 and workerd v1.20261202.1 (experimental cluster mode, default setup, Azure Blob through a 1:1 S3 gateway) on identical Azure hardware.'
CF_BOTH=20000 in CFD and 50000 in CFD
DO_LAT_NOTE='five-minute holds from Azure; 20K/50K two-minute holds via Cloudflare Containers.'
CFNOTE=' Cloudflare Durable Objects (managed): clients in Azure eastus2 reach Cloudflare over the internet, so its numbers include that path'+('' if CF_BOTH else '; 20K and 50K not measured')+'.'

def reliability(three):
    fmt=lambda v:'0%' if v<=0 else (f'{v:.0f}%' if v>=10 else (f'{v:.1f}%' if v>=0.1 else (f'{v:.2f}%' if v>=0.01 else f'{v:.3f}%')))
    # Durable Objects counts only writes it sent: the writes it never made while a replacement object connected over the
    # internet are a property of the client path, not of Cloudflare's storage (see README).
    card('reliability',three,'Share of writes that failed or took longer than 1 s',
         {'kind':'log','lo':0.001,'hi':100,'zero_gap':46,'ticks':[(v,f'{v:g}%') for v in (0,0.001,0.01,0.1,1,10,100)]},
         lines(three,pick('rivet','failed_pct'),pick('workerd','failed_pct'),pick('cloudflare','failed_or_slow_sent_pct')),fmt,'failed or slow writes',
         'Log scale, lower is better. Each actor lives 60 s and writes to SQLite every 10 s. workerd v1.20261202.1 cluster and Rivet 3.1.1: five-minute holds, identical Azure hardware. Durable Objects: writes sent; 20K/50K two-minute holds.')

def latency(three):
    fmt=lambda v:f'{v:.1f} ms' if v<10 else (f'{v:.0f} ms' if v<1000 else f'{v/1000:.1f} s')
    card('latency',three,'p99 write latency',
         {'kind':'linear','max':3500,'ticks':[(0,'0'),(1000,'1 s'),(2000,'2 s'),(3000,'3 s')]},
         lines(three,pick('rivet','p99_ms'),pick('workerd','p99_ms'),pick('cloudflare','p99_ms')),fmt,'p99 write latency',
         'Lower is better. workerd v1.20261202.1 cluster and Rivet 3.1.1: five-minute holds, identical Azure hardware.'
         +(' Durable Objects: '+DO_LAT_NOTE if three else ' Each actor lives 60 s and writes to SQLite every 10 s.'))

def cost(three):
    fmt=lambda v:f'${v:,.0f}' if v<1000 else (f'${v/1000:,.1f}K' if v<10000 else f'${v/1000:,.0f}K')
    card('cost',three,'Storage request cost per month',
         {'kind':'linear','max':130000,'ticks':[(0,'$0'),(25000,'$25K'),(50000,'$50K'),(75000,'$75K'),(100000,'$100K'),(125000,'$125K')]},
         lines(three,pick('rivet','monthly_usd',costs),pick('workerd','monthly_usd',costs),pick('cloudflare','monthly_usd',costs)),fmt,'per month',
         'Lower is better. Object-storage requests at S3 rates; compute excluded. workerd v1.20261202.1 cluster and Rivet 3.1.1 on identical Azure hardware.'
         +(' Durable Objects: SQLite rows at list price'+('.' if 50000 in pick('cloudflare','monthly_usd',costs) else '; 20K/50K not collected.') if three else ' Nodes: 6 to 10K actors, 12 to 20K, 24 to 50K.'))

for k,f in (('reliability',reliability),('latency',latency),('cost',cost)):
    if A.only in (None,k) and (k!='cost' or costs):f(True)
