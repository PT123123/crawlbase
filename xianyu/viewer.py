# -*- coding: utf-8 -*-
"""闲鱼采集实时控制台：进度、样本、暂停/继续/停止。

    python -m xianyu --data-dir <数据目录> serve --port 8777

只做本地回环，不发起任何采集。
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .control import Control, alive, control_command

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>闲鱼采集控制台</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e8ecf3;--muted:#8b95a7;--acc:#4da3ff;--ok:#3ddc84;--warn:#ffb454;--bad:#ff6b6b}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:26px 20px 60px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);font-size:13px;margin:0 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:12px 0}
.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center}
.kpi{flex:1 1 150px;background:#11141a;border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:24px;margin-top:2px}
.kpi span{color:var(--muted);font-size:12px}
.bar{height:10px;background:#0b0d12;border-radius:6px;overflow:hidden;margin:12px 0 6px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#2f6fd0,#4da3ff);width:0}
button{border:1px solid var(--line);background:#1d222c;color:var(--fg);padding:9px 18px;border-radius:9px;font-size:14px;cursor:pointer}
button:hover{background:#252c39}
button:disabled{opacity:.35;cursor:not-allowed}
button.primary{background:#1d4ed8;border-color:#1d4ed8}
button.danger{background:#3a1d22;border-color:#5a2a31;color:#ffb3b3}
.badge{padding:3px 10px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
.running{color:var(--ok);border-color:#245c3d;background:#12241b}
.paused{color:var(--warn);border-color:#5c4a1f;background:#241f12}
.stopped,.idle{color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:500}
.muted{color:var(--muted)}
a{color:var(--acc);text-decoration:none}
</style></head><body><div class="wrap">
<h1>闲鱼采集控制台</h1>
<p class="sub" id="meta">连接中…</p>

<div class="card">
  <div class="row" style="justify-content:space-between">
    <div class="row">
      <span class="badge" id="state">—</span>
      <span class="muted" id="action"></span>
    </div>
    <div class="row">
      <button id="pause" onclick="ctl('pause')">暂停</button>
      <button id="resume" class="primary" onclick="ctl('resume')">继续</button>
      <button id="stop" class="danger" onclick="ctl('stop')">停止</button>
    </div>
  </div>
  <div class="bar"><i id="bar"></i></div>
  <div class="muted" id="prog">—</div>
</div>

<div class="row">
  <div class="kpi"><span>关键词</span><b id="kw">—</b></div>
  <div class="kpi"><span>搜索卡片</span><b id="cards">—</b></div>
  <div class="kpi"><span>详情样本</span><b id="detail">—</b></div>
  <div class="kpi"><span>最近更新</span><b id="upd" style="font-size:14px;margin-top:6px">—</b></div>
</div>

<div class="card">
  <div class="muted" style="margin-bottom:8px">每组样本量（关键词 → 卡片 / 详情）</div>
  <table><thead><tr><th>关键词 / 组</th><th>卡片</th><th>详情</th></tr></thead>
  <tbody id="groups"></tbody></table>
</div>

<div class="card">
  <div class="muted" style="margin-bottom:8px">最新采集到的商品</div>
  <table><thead><tr><th>ID</th><th>价格</th><th>标题</th><th>组</th></tr></thead>
  <tbody id="recent"></tbody></table>
</div>
</div>
<script>
const $ = id => document.getElementById(id);
function esc(s){return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
async function ctl(cmd){
  const r = await fetch('/api/control?cmd='+cmd,{method:'POST'});
  const j = await r.json();
  if(!j.ok) alert(j.error && j.error.message || '操作失败');
  tick();
}
async function tick(){
  let s;
  try { s = await (await fetch('/api/state')).json(); } catch(e){ return; }
  const c = s.control, p = c.progress || {};
  $('meta').textContent = '数据目录：' + s.data_dir + ' · 采集进程 ' + (c.pid || '—') + ' · 每 2 秒自动刷新';
  $('state').textContent = c.state; $('state').className = 'badge ' + c.state;
  $('action').textContent = c.action ? ('任务：' + c.action + (c.alive ? ' · 进程存活' : ' · 进程未运行')) : '';
  const done = p.done || 0, total = p.total || 0;
  $('bar').style.width = total ? Math.min(100, done/total*100).toFixed(1) + '%' : '0';
  $('prog').textContent = total ? (done + ' / ' + total + (p.keyword ? ' · 当前：' + p.keyword : '') + (p.item_id ? ' · 当前：' + p.item_id : '')) : '暂无进行中的任务';
  $('kw').textContent = s.counts.keywords; $('cards').textContent = s.counts.cards;
  $('detail').textContent = s.counts.details; $('upd').textContent = c.updated_at || '—';
  $('pause').disabled = !(c.state === 'running' && c.alive);
  $('resume').disabled = c.state !== 'paused';
  $('stop').disabled = !((c.state === 'running' || c.state === 'paused') && c.alive);
  $('groups').innerHTML = s.groups.map(g =>
    `<tr><td>${esc(g.name)}</td><td>${g.cards}</td><td>${g.details}</td></tr>`).join('');
  $('recent').innerHTML = s.recent.map(r =>
    `<tr><td class="muted">${esc(r.id)}</td><td>${r.price ?? '—'}</td>` +
    `<td><a target="_blank" href="https://www.goofish.com/item?id=${esc(r.id)}">${esc(r.title)}</a></td>` +
    `<td class="muted">${esc(r.kw)}</td></tr>`).join('');
}
tick(); setInterval(tick, 2000);
</script></body></html>"""


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def snapshot(data_dir):
    data_dir = Path(data_dir)
    ctl = Control(data_dir).read()
    ctl["alive"] = alive(ctl.get("pid"))
    try:
        kmap = json.loads((data_dir / "keyword_map.json").read_text(encoding="utf-8"))
    except Exception:
        kmap = {}
    probe = read_jsonl(data_dir / "probe_batch.jsonl")
    detail = read_jsonl(data_dir / "detail.jsonl")
    cards = {}
    for rec in probe:
        key = kmap.get(rec.get("keyword"), rec.get("keyword"))
        cards[key] = cards.get(key, 0) + len(rec.get("rows") or [])
    counts = {}
    for rec in detail:
        key = kmap.get(rec.get("keyword"), rec.get("keyword") or "?")
        counts[key] = counts.get(key, 0) + 1
    names = list(dict.fromkeys(list(counts) + list(cards)))
    recent = [{"id": r.get("id"), "price": r.get("price"),
               "title": (r.get("title") if r.get("title") and len(str(r.get("title"))) > 6
                         else r.get("list_title") or "") or "",
               "kw": kmap.get(r.get("keyword"), r.get("keyword"))}
              for r in detail[-12:]][::-1]
    return {"ok": True, "data_dir": str(data_dir), "control": ctl,
            "counts": {"keywords": len(probe),
                       "cards": sum(cards.values()), "details": len(detail)},
            "groups": [{"name": n, "cards": cards.get(n, 0),
                        "details": counts.get(n, 0)} for n in names],
            "recent": recent}


def make_handler(data_dir):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(200, PAGE, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(200, json.dumps(snapshot(data_dir), ensure_ascii=False))
            else:
                self._send(404, json.dumps({"ok": False, "error": {"code": "NOT_FOUND"}},
                                           ensure_ascii=False))

        def do_POST(self):
            u = urlparse(self.path)
            if u.path != "/api/control":
                return self._send(404, json.dumps({"ok": False}, ensure_ascii=False))
            cmd = (parse_qs(u.query).get("cmd") or [""])[0]
            ok, message, rec = control_command(data_dir, cmd)
            code = 200 if ok else 400
            self._send(code, json.dumps({"ok": ok, "message": message, "control": rec},
                                        ensure_ascii=False))

    return Handler


def serve(data_dir, host="127.0.0.1", port=8777):
    httpd = ThreadingHTTPServer((host, port), make_handler(data_dir))
    print(f"控制台已启动：http://{host}:{port}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
