"""Local web dashboard (stdlib only). Binds to 127.0.0.1.

- Reads live state from ``app.latest_snapshot`` (refreshed by the event loop
  every second) and statistics from the strategy's SQLite journal.
- Controls (enable/disable a stock, approve more testing, set quantity,
  add/remove watchlist symbols) are executed ON the event loop thread via
  ``app.post_command``, so they never race with trading logic.
- Every POST must carry the per-process token embedded in the page
  (X-AlgoTrade-Token header), which blocks cross-site request forgery.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .strategies.mtf_adx import reports
from .strategies.mtf_adx.persistence import StrategyDB

log = logging.getLogger("algotrade.dashboard")


class Dashboard:
    def __init__(self, app, strategy_name: str, db_path: str, run_mode: str, host: str = "127.0.0.1",
                 port: int = 8765, add_symbol=None, remove_symbol=None):
        self.app = app
        self.strategy_name = strategy_name
        self.db = StrategyDB(db_path, run_mode)
        self.run_mode = run_mode
        self.token = secrets.token_urlsafe(24)
        self.add_symbol = add_symbol
        self.remove_symbol = remove_symbol
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.url = f"http://{host}:{port}/"

    def start(self) -> None:
        threading.Thread(target=self.server.serve_forever, name="dashboard", daemon=True).start()
        log.info("Dashboard at %s", self.url)

    def stop(self) -> None:
        self.server.shutdown()

    # ------------------------------------------------------------------ data
    def rows(self, mode: str | None = None) -> list[dict]:
        return reports.load_rows(self.db, mode, None)

    def state(self) -> dict:
        snap = dict(self.app.latest_snapshot or {})
        real = [r for r in self.rows("REAL") if r["run_mode"] == self.run_mode]
        snap["summary_real"] = reports.metrics(real)
        by_stock = {g["group"][1]: g for g in reports.group_metrics(real, lambda r: ("REAL", r["symbol"]))}
        snap["stock_metrics"] = by_stock
        return snap

    def shadow(self) -> list[dict]:
        rows = [r for r in self.rows() if r["mode"] in ("SHADOW", "REAL")]
        return reports.group_metrics(rows, lambda r: f"{r['mode']}:{r['variant']}")

    def command(self, kind: str, path: list[str], body: dict) -> dict:
        if kind == "stock":
            token, cmd = int(path[0]), path[1]
            fut = self.app.post_command(lambda: self.app.strategies.command(
                self.strategy_name, cmd, {"token": token, **body}))
            return fut.result(timeout=10)
        if kind == "watchlist":
            fn = self.add_symbol if path[0] == "add" else self.remove_symbol if path[0] == "remove" else None
            if fn is None:
                raise ValueError("watchlist changes are not available in this mode")
            return self.app.post_command(lambda: fn(body["symbol"])).result(timeout=120)
        raise ValueError("unknown command")

    # --------------------------------------------------------------- handler
    def _handler(self):
        dash = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # quiet
                log.debug(fmt, *args)

            def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj, code=200):
                self._send(code, json.dumps(obj, default=str).encode())

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                try:
                    if u.path == "/":
                        self._send(200, PAGE.replace("__TOKEN__", dash.token).encode(), "text/html; charset=utf-8")
                    elif u.path == "/api/state":
                        self._json(dash.state())
                    elif u.path == "/api/shadow":
                        self._json(dash.shadow())
                    elif u.path == "/api/trades":
                        rows = dash.rows(q.get("mode"))
                        if q.get("symbol"):
                            rows = [r for r in rows if r["symbol"] == q["symbol"]]
                        if q.get("variant"):
                            rows = [r for r in rows if r["variant"] == q["variant"]]
                        for r in rows:
                            r.pop("details", None)
                        self._json(rows[-300:])
                    elif u.path.startswith("/api/trade/"):
                        tid = u.path.rsplit("/", 1)[1]
                        rows = dash.db.query("SELECT * FROM trades WHERE trade_id=?", (tid,))
                        if not rows:
                            return self._json({"error": "not found"}, 404)
                        rows[0]["details"] = json.loads(rows[0]["details"] or "{}")
                        self._json(rows[0])
                    elif u.path.startswith("/reports/"):
                        name = u.path.rsplit("/", 1)[1]
                        rows = dash.rows(q.get("mode"))
                        if name == "summary.md":
                            body = reports.summary_markdown(rows).encode()
                            ctype = "text/markdown; charset=utf-8"
                        else:
                            body = reports.report_csv(rows, name.removesuffix(".csv")).encode()
                            ctype = "text/csv; charset=utf-8"
                        self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{name}"'})
                    else:
                        self._json({"error": "not found"}, 404)
                except Exception as exc:
                    log.exception("dashboard GET failed")
                    self._json({"error": str(exc)}, 500)

            def do_POST(self):
                if self.headers.get("X-AlgoTrade-Token") != dash.token:
                    return self._json({"error": "forbidden"}, 403)
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if len(parts) < 3 or parts[0] != "api":
                        return self._json({"error": "not found"}, 404)
                    self._json(dash.command(parts[1], parts[2:], body))
                except Exception as exc:
                    self._json({"error": str(exc)}, 400)

        return H


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>AlgoTrade · MTF ADX Pullback</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{font:13px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f7f9;color:#1d232b}
 header{background:#1d232b;color:#fff;padding:10px 18px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
 header b{font-size:15px} .pill{padding:2px 8px;border-radius:10px;background:#3a4452;font-size:12px}
 .paper{background:#2f6f4f}.live{background:#a3262a}
 main{padding:14px 18px;display:grid;gap:14px}
 section{background:#fff;border:1px solid #e1e4e8;border-radius:8px;padding:12px 14px;overflow-x:auto}
 h2{font-size:14px;margin:0 0 8px} table{border-collapse:collapse;width:100%}
 th,td{padding:4px 8px;border-bottom:1px solid #eef0f2;text-align:right;white-space:nowrap}
 th:first-child,td:first-child{text-align:left} th{font-weight:600;color:#56606b;background:#fafbfc;position:sticky;top:0}
 .ok{color:#1a7f37}.bad{color:#cf222e}.muted{color:#8b949e}.warn{color:#9a6700}
 .kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px}
 .kpi{background:#fafbfc;border:1px solid #eef0f2;border-radius:6px;padding:6px 8px}
 .kpi span{display:block;color:#56606b;font-size:11px}.kpi b{font-size:15px}
 button{font:inherit;padding:2px 8px;border:1px solid #d0d7de;border-radius:5px;background:#fff;cursor:pointer}
 button:hover{background:#f3f4f6} pre{background:#f6f8fa;padding:8px;border-radius:6px;max-height:420px;overflow:auto;white-space:pre-wrap}
 .banner{background:#fff8c5;border:1px solid #e9d36b;padding:6px 10px;border-radius:6px}
</style></head><body>
<header><b>AlgoTrade · MTF_ADX_PULLBACK_V1</b><span id="mode" class="pill"></span><span id="feed" class="pill"></span>
<span id="sq" class="pill"></span><span id="clock" class="pill"></span><span id="kill" class="pill"></span></header>
<main>
<div class="banner">Shadow results are hypothetical (virtual fills). REAL rows are broker executions (the paper broker in paper mode).
Samples under 30 trades are early screening only; nothing here proves profitability.</div>
<section><h2>Overall (real trades)</h2><div id="kpis" class="kpis"></div></section>
<section><h2>Stock-wise testing</h2>
<div style="margin-bottom:6px">Add symbol <input id="addsym" placeholder="NSE:SYMBOL" size="14"> <button onclick="addSym()">Add</button></div>
<table id="stocks"></table></section>
<section><h2>Live setup monitor</h2><table id="monitor"></table></section>
<section><h2>Shadow comparison</h2><table id="shadow"></table></section>
<section><h2>Trades</h2><div>Filter: <select id="tmode"><option value="">all</option><option>REAL</option><option>SHADOW</option><option>REPLAY</option></select>
 <input id="tsym" placeholder="symbol" size="10"> <button onclick="loadTrades()">Load</button>
 · Reports: <span id="replinks"></span></div><table id="trades"></table><pre id="tradedetail" style="display:none"></pre></section>
<section><h2>Recent alerts</h2><table id="alerts"></table></section>
</main>
<script>
const TOKEN="__TOKEN__";
const f=(x,d=2)=>x==null?'<span class=muted>–</span>':(typeof x==='number'?x.toFixed(d):x);
const pct=x=>x==null?'<span class=muted>–</span>':(x*100).toFixed(0)+'%';
const yn=(b)=>b==null?'<span class=muted>–</span>':(b?'<span class=ok>✔</span>':'<span class=bad>✘</span>');
async function post(url,body){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-AlgoTrade-Token':TOKEN},body:JSON.stringify(body||{})});const j=await r.json();if(j.error)alert(j.error);refresh();return j}
function addSym(){const s=document.getElementById('addsym').value.trim();if(s)post('/api/watchlist/add',{symbol:s})}
function kpis(m){const k=[['Trades','trades',0],['Wins','wins',0],['Losses','losses',0],['Breakeven','breakeven',0],['Win rate','win_rate','%'],
 ['Gross P&L','gross_pnl'],['Net P&L','net_pnl'],['Total R','total_net_r'],['Avg win R','avg_win_r'],['Avg loss R','avg_loss_r'],
 ['Realized R:R','realized_rr'],['Profit factor','profit_factor'],['Expectancy R','expectancy_net_r'],['Max DD R','max_drawdown_r']];
 return k.map(([t,key,d])=>`<div class=kpi><span>${t}</span><b>${d==='%'?pct(m[key]):f(m[key],d===0?0:2)}</b></div>`).join('')+(m.sample_warning?'<div class="kpi warn"><span>Sample</span><b>small</b></div>':'')}
async function refresh(){
 const s=await (await fetch('/api/state')).json();
 document.getElementById('mode').textContent=(s.mode||'').toUpperCase();document.getElementById('mode').className='pill '+(s.mode||'');
 document.getElementById('feed').textContent='Feed '+(s.feed||'?');document.getElementById('sq').textContent='Square-off '+(s.square_off||'?');
 document.getElementById('clock').textContent=(s.time||'').slice(11,19);document.getElementById('kill').textContent=s.kill_switch?('KILL: '+s.kill_switch):(s.entries_blocked?('Blocked: '+s.entries_blocked):'Entries allowed');
 const st=(s.strategies||{});const name=Object.keys(st)[0];const S=st[name]||{stocks:[],shadow:{}};
 const sm=s.summary_real||{};document.getElementById('kpis').innerHTML=kpis(sm)+`<div class=kpi><span>Monitored</span><b>${S.monitored||0}</b></div><div class=kpi><span>Active setups</span><b>${S.active_setups||0}</b></div><div class=kpi><span>Open positions</span><b>${(s.open_positions||[]).length}</b></div>`;
 const M=s.stock_metrics||{};
 document.getElementById('stocks').innerHTML='<tr><th>Stock</th><th>Status</th><th>Enabled</th><th>Trades</th><th>W</th><th>L</th><th>BE</th><th>Win%</th><th>Gross</th><th>Net</th><th>R</th><th>Avg win R</th><th>PF</th><th>Qty</th><th>Position</th><th>State</th><th></th></tr>'+
  S.stocks.map(x=>{const p=x.progress||{};const m=M[x.symbol]||{};return `<tr><td>${x.symbol}</td><td>${p.status}</td><td>${yn(p.enabled)}</td><td>${p.completed}/${p.trade_limit}</td><td>${f(m.wins,0)}</td><td>${f(m.losses,0)}</td><td>${f(m.breakeven,0)}</td><td>${pct(m.win_rate)}</td><td>${f(m.gross_pnl)}</td><td>${f(m.net_pnl)}</td><td>${f(m.total_net_r)}</td><td>${f(m.avg_win_r)}</td><td>${f(m.profit_factor)}</td><td>${p.quantity}</td><td>${x.position?x.position.qty+' @ '+f(x.position.entry_price):'–'}</td><td>${x.phase}${x.ready?'':' <span class=warn>(warming)</span>'}${x.degraded?' <span class=bad>'+x.degraded+'</span>':''}</td>
  <td>${p.enabled?`<button onclick="post('/api/stock/${x.token}/disable')">Disable</button>`:`<button onclick="post('/api/stock/${x.token}/enable')">Enable</button>`}
  ${p.status==='REVIEW_PENDING'?`<button onclick="if(confirm('Approve 10 more real test trades?'))post('/api/stock/${x.token}/approve')">Approve more</button>`:''}
  <button onclick="const q=prompt('Quantity (max is the testing cap)',${p.quantity});if(q)post('/api/stock/${x.token}/set_quantity',{quantity:+q})">Qty</button>
  <button onclick="document.getElementById('tsym').value='${x.symbol}';loadTrades()">Trades</button></td></tr>`}).join('');
 document.getElementById('monitor').innerHTML='<tr><th>Stock</th><th>LTP</th><th>2m SMA trend</th><th>2m ADX / DI</th><th>5m ADX</th><th>15m bias</th><th>Setup</th><th>Trigger</th><th>Stop</th><th>Dist.</th><th>Failed mandatory</th><th>Filters A–J</th></tr>'+
  S.stocks.map(x=>{const t=x.trend_2m,m=x.momentum_2m,a=x.adx_5m,b=x.bias_15m,su=x.setup;return `<tr><td>${x.symbol}</td><td>${f(x.ltp)}</td>
  <td>${t?(yn(t.above)+' '+yn(t.rising)):'–'}</td><td>${m?(f(m.adx,1)+' '+yn(m.adx_rising)+' +'+f(m.pdi,1)+'/-'+f(m.mdi,1)):'–'}</td><td>${a?(f(a.adx,1)+' '+yn(a.rising)):'–'}</td>
  <td>${b?(yn(b.bullish)+' ADX '+f(b.adx,1)):'–'}</td><td>${su?su.candle+' '+su.state:'–'}</td><td>${su?f(su.trigger):'–'}</td><td>${su?f(su.stop):'–'}</td><td>${su?f(su.distance):'–'}</td>
  <td class=bad>${(x.failed||[]).join(', ')}</td><td>${Object.entries(x.filters||{}).map(([k,v])=>`<span class=${v?'ok':'bad'}>${k}</span>`).join(' ')}</td></tr>`}).join('');
 const sh=await (await fetch('/api/shadow')).json();
 document.getElementById('shadow').innerHTML='<tr><th>Variant</th><th>Trades</th><th>Win%</th><th>Avg win R</th><th>Avg loss R</th><th>Total R</th><th>Expectancy R</th><th>PF</th><th>Max DD R</th><th>Max consec. L</th><th>Avg MFE</th><th>Avg MAE</th><th>≥3R</th><th>≥4R</th><th>≥5R</th></tr>'+
  sh.map(g=>`<tr><td>${g.group}${g.sample_warning?' <span class=warn>(n='+g.trades+', small)</span>':''}</td><td><b>${g.trades}</b></td><td>${pct(g.win_rate)}</td><td>${f(g.avg_win_r)}</td><td>${f(g.avg_loss_r)}</td><td>${f(g.total_net_r)}</td><td>${f(g.expectancy_net_r)}</td><td>${f(g.profit_factor)}</td><td>${f(g.max_drawdown_r)}</td><td>${f(g.max_consecutive_losses,0)}</td><td>${f(g.avg_mfe_r)}</td><td>${f(g.avg_mae_r)}</td><td>${pct(g.pct_reached_3r)}</td><td>${pct(g.pct_reached_4r)}</td><td>${pct(g.pct_reached_5r)}</td></tr>`).join('');
 document.getElementById('alerts').innerHTML=(s.alerts||[]).slice().reverse().map(a=>`<tr><td class=${a.level==='CRITICAL'?'bad':a.level==='WARNING'?'warn':''}>${a.level}</td><td style="text-align:left">${a.title}</td><td style="text-align:left">${a.detail||''}</td></tr>`).join('');
}
async function loadTrades(){const m=document.getElementById('tmode').value,s=document.getElementById('tsym').value.trim();
 const rows=await (await fetch('/api/trades?mode='+m+'&symbol='+encodeURIComponent(s))).json();
 document.getElementById('trades').innerHTML='<tr><th>Trade</th><th>Mode</th><th>Variant</th><th>Stock</th><th>Entry</th><th>Entry px</th><th>Exit px</th><th>Stop</th><th>Net</th><th>Net R</th><th>MFE R</th><th>Exit</th></tr>'+
 rows.slice().reverse().map(r=>`<tr><td><a href="#" onclick="showTrade('${r.trade_id}');return false">${r.trade_id}</a></td><td>${r.mode}</td><td>${r.variant}</td><td>${r.symbol}</td><td>${(r.entry_ts||'').slice(0,16).replace('T',' ')}</td><td>${f(r.entry_price)}</td><td>${f(r.exit_price)}</td><td>${f(r.initial_stop)}</td><td class=${r.net_pnl>0?'ok':'bad'}>${f(r.net_pnl)}</td><td>${f(r.net_r)}</td><td>${f(r.mfe_r)}</td><td>${r.exit_reason}</td></tr>`).join('')}
async function showTrade(id){const r=await (await fetch('/api/trade/'+id)).json();const el=document.getElementById('tradedetail');el.style.display='block';el.textContent=JSON.stringify(r,null,2)}
document.getElementById('replinks').innerHTML=['trades','by_stock','by_variant','by_entry_mode','by_exit_mode','by_time_window','market_conditions','filter_effectiveness'].map(n=>`<a href="/reports/${n}.csv">${n}</a>`).join(' · ')+' · <a href="/reports/summary.md">summary</a>';
refresh();setInterval(refresh,3000);
</script></body></html>"""
