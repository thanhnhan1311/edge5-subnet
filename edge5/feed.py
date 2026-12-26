"""Ensemble feed API and leaderboard dashboard, served by the validator.

GET /api/feed         latest ensemble probabilities; live with a valid ?key=, else delayed one window
GET /api/leaderboard  each miner's current skill, scored predictions and weight
GET /api/skills       skill snapshots over time (for the chart)
GET /                 dashboard page
"""
from __future__ import annotations

import time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from . import config
from .storage import Store


def create_app(store: Store, live_keys: set[str]) -> FastAPI:
    app = FastAPI(title="Edge5 feed", docs_url="/api/docs")

    @app.get("/api/feed")
    def feed(key: str = "", limit: int = 20):
        live = bool(key) and key in live_keys
        cutoff = time.time() if live else time.time() - config.WINDOW_S
        return {"live": live, "items": store.latest_checkpoints(cutoff, min(limit, 200))}

    @app.get("/api/leaderboard")
    def leaderboard():
        return {"min_scored": config.MIN_SCORED, "miners": store.latest_skills()}

    @app.get("/api/skills")
    def skills(limit: int = 2000):
        return {"points": store.skill_history(min(limit, 20000))}

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return DASHBOARD_HTML

    return app


DASHBOARD_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Edge5 dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:32px auto;max-width:980px;
      padding:0 16px;color:#1c2330;background:#fafbfc}
 h1{font-size:22px;margin:0 0 4px} p.sub{color:#5b6573;margin:0 0 24px}
 h2{font-size:16px;margin:28px 0 8px}
 table{border-collapse:collapse;width:100%;font-size:14px;background:#fff}
 th,td{text-align:left;padding:8px 10px;border-bottom:1px solid #e6e9ee}
 th{color:#5b6573;font-weight:600} td.num{text-align:right;font-variant-numeric:tabular-nums}
 .pos{color:#1a7f4b} .neg{color:#b42318} .muted{color:#8a93a0}
 svg{background:#fff;border:1px solid #e6e9ee;border-radius:8px}
</style></head><body>
<h1>Edge5: BTC 5-minute probability subnet</h1>
<p class="sub">Miners are scored by Brier improvement over the live market odds, and separately over the
public volatility formula. Weight goes only to an edge that is clearly above zero against both (the smaller
of the two lower bounds, skill minus two standard errors); otherwise emission goes to the burn uid.
Updates every 30 s.</p>
<h2>Leaderboard</h2>
<table id="lb"><thead><tr><th>UID</th><th>Hotkey</th><th class="num">Skill vs market</th>
<th class="num">Skill vs formula</th><th class="num">Edge (lower bound)</th><th class="num">Scored</th><th class="num">Weight</th></tr></thead><tbody></tbody></table>
<h2>Skill over time</h2>
<svg id="chart" viewBox="0 0 940 260" width="100%"></svg>
<h2>Ensemble feed (public, delayed one window)</h2>
<table id="feed"><thead><tr><th>Window (UTC)</th><th class="num">Checkpoint</th>
<th class="num">Ensemble P(up)</th><th class="num">Baseline</th><th>Baseline source</th></tr></thead><tbody></tbody></table>
<script>
const fmt=(x,d=4)=>x==null?'':Number(x).toFixed(d);
const cls=x=>x>0?'pos':(x<0?'neg':'muted');
async function load(){
 const lb=await (await fetch('/api/leaderboard')).json();
 document.querySelector('#lb tbody').innerHTML=lb.miners.map(m=>`<tr><td>${m.uid}</td>
  <td class="muted">${m.hotkey.slice(0,10)}…</td><td class="num ${cls(m.skill)}">${fmt(m.skill*1e3,3)}e-3</td>
  <td class="num ${cls(m.skill_vs_formula)}">${m.skill_vs_formula==null?'':fmt(m.skill_vs_formula*1e3,3)+'e-3'}</td>
  <td class="num ${cls(m.edge)}">${m.edge==null?'':fmt(m.edge*1e3,3)+'e-3'}</td>
  <td class="num">${m.scored}${m.scored<lb.min_scored?' <span class=muted>(not yet eligible)</span>':''}</td>
  <td class="num">${fmt(m.weight,3)}</td></tr>`).join('');
 const fd=await (await fetch('/api/feed')).json();
 document.querySelector('#feed tbody').innerHTML=fd.items.map(r=>`<tr>
  <td>${new Date(r.window_start*1000).toISOString().slice(0,16).replace('T',' ')}</td>
  <td class="num">${r.checkpoint}s</td><td class="num">${fmt(r.ensemble,3)}</td>
  <td class="num">${fmt(r.baseline,3)}</td><td>${r.source}</td></tr>`).join('');
 const pts=(await (await fetch('/api/skills')).json()).points; drawChart(pts);
}
function drawChart(pts){
 const svg=document.getElementById('chart'); if(!pts.length){svg.innerHTML='';return;}
 const W=940,H=260,L=56,R=16,T=16,B=28;
 const ts=pts.map(p=>p.ts), ys=pts.map(p=>p.skill);
 const t0=Math.min(...ts), t1=Math.max(...ts)||t0+1, y0=Math.min(0,...ys), y1=Math.max(0,...ys)||1e-6;
 const X=t=>L+(t-t0)/((t1-t0)||1)*(W-L-R), Y=v=>T+(y1-v)/((y1-y0)||1)*(H-T-B);
 const by={}; pts.forEach(p=>(by[p.uid]=by[p.uid]||[]).push(p));
 const colors=['#2f6fde','#1a7f4b','#b42318','#a15c07','#6941c6','#0e7490','#c11574','#475467'];
 let s=`<line x1="${L}" x2="${W-R}" y1="${Y(0)}" y2="${Y(0)}" stroke="#98a2b3" stroke-dasharray="4 4"/>
  <text x="${L-6}" y="${Y(0)+4}" text-anchor="end" font-size="11" fill="#5b6573">0</text>
  <text x="${L-6}" y="${Y(y1)+4}" text-anchor="end" font-size="11" fill="#5b6573">${(y1*1e3).toFixed(1)}e-3</text>
  <text x="${L-6}" y="${Y(y0)+4}" text-anchor="end" font-size="11" fill="#5b6573">${(y0*1e3).toFixed(1)}e-3</text>`;
 Object.entries(by).forEach(([uid,arr],i)=>{const c=colors[i%colors.length];
  s+=`<polyline fill="none" stroke="${c}" stroke-width="1.6" points="${arr.map(p=>X(p.ts)+','+Y(p.skill)).join(' ')}"/>`;
  const last=arr[arr.length-1]; s+=`<text x="${Math.min(X(last.ts)+4,W-R-30)}" y="${Y(last.skill)-4}" font-size="11" fill="${c}">uid ${uid}</text>`;});
 svg.innerHTML=s;
}
load(); setInterval(load,30000);
</script></body></html>
"""
