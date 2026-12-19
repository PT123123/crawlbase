# -*- coding: utf-8 -*-
"""把本地证据库导出成单文件 HTML 预览页（深读笔记 + 卡片库，可搜索、可跳原贴）。

用法：.venv/Scripts/python.exe 安卓控制/build_preview.py
输出：安卓控制/数据预览.html
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CRAWLBASE = HERE.parent
sys.path.insert(0, str(HERE))

from analyze_cards import classify  # noqa: E402

DB = HERE / "data" / "xiaohongshu.sqlite3"
OUT = HERE / "数据预览.html"
SHANGHAI = timezone(timedelta(hours=8))


def like_num(v) -> int:
    try:
        return int(str(v).replace("+", "").replace("赞", "").strip() or 0)
    except ValueError:
        return 0


def build() -> dict:
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row

    notes = []
    for r in db.execute("select * from notes order by cast(nullif(likes,'') as integer) desc"):
        cs = []
        for c in db.execute(
            "select author,content,likes,date_label,is_reply,reply_to_author,relation_source "
            "from comments where note_id=? order by coalesce(root_id,id), first_seen",
            (r["id"],),
        ):
            text = (c["content"] or "").strip()
            if not text:
                continue
            cs.append({
                "a": c["author"] or "",
                "t": text,
                "l": c["likes"] or "",
                "d": c["date_label"] or "",
                "r": bool(c["is_reply"]),
                "rt": c["reply_to_author"] or "",
            })
        notes.append({
            "id": r["id"], "url": r["url"] or "", "title": r["title"] or "（无标题）",
            "author": r["author"] or "", "likes": r["likes"] or "",
            "mt": r["media_type"] or "", "ct": r["comment_total"] or "",
            "seen": (r["first_seen"] or "")[:10],
            "text": (r["content"] or "").strip(), "cm": cs,
        })

    cards = []
    strict_n = 0
    for r in db.execute("select * from search_cards"):
        cats, strict = classify(r["title"] or "")
        strict_n += bool(strict)
        cards.append({
            "id": r["id"], "t": r["title"] or "（无标题）", "a": r["author"] or "",
            "l": like_num(r["likes"]), "c": r["comments"] or "", "k": r["keywords"] or "",
            "u": r["url"] or "", "s": bool(strict), "cats": cats,
        })
    cards.sort(key=lambda x: -x["l"])

    return {
        "generated": datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
        "stats": {"cards": len(cards), "strict": strict_n, "notes": len(notes),
                  "comments": sum(len(n["cm"]) for n in notes)},
        "notes": notes, "cards": cards,
    }


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>数据预览 · 小红书采集证据库</title>
<style>
:root{color-scheme:dark;--bg:#0b0f13;--card:#141b21;--line:#27323b;--ink:#e8edf1;--ink2:#b4c1ca;--ink3:#8595a1;--accent:#ff8a4c;--good:#2dd4bf;--warn:#fbbf24}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif;line-height:1.65}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:1100px;margin:0 auto;padding:0 22px}
header{background:linear-gradient(180deg,#101418,#0b0f13);border-bottom:1px solid var(--line);padding:34px 0 26px}
h1{margin:0 0 8px;font-size:26px;letter-spacing:-.01em}
.sub{color:var(--ink3);font-size:14px;margin:0}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin-top:16px}
.stat{background:#151d24;border:1px solid var(--line);border-radius:10px;padding:9px 14px;font-size:13px;color:var(--ink3)}
.stat b{color:#fff;font-size:16px;margin-right:4px}
.tabs{display:flex;gap:8px;margin:22px 0 0;flex-wrap:wrap}
.tab{background:#151d24;border:1px solid var(--line);color:var(--ink2);border-radius:999px;padding:7px 15px;font-size:13.5px;cursor:pointer}
.tab.on{background:#2a1a12;border-color:#6b3a26;color:var(--accent);font-weight:700}
main{padding:24px 0 70px}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:16px}
input[type=search],select{background:#141b21;border:1px solid var(--line);color:var(--ink);border-radius:9px;padding:8px 12px;font-size:14px;font-family:inherit}
input[type=search]{flex:1;min-width:220px}
.count{font-size:12.5px;color:var(--ink3)}
.note{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-bottom:14px}
.note h3{margin:0 0 6px;font-size:16.5px;line-height:1.45}
.meta{font-size:12.5px;color:var(--ink3);display:flex;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.meta .pill{background:#1b232b;border:1px solid var(--line);border-radius:999px;padding:2px 9px}
.body{font-size:14px;color:var(--ink2);white-space:pre-wrap;max-height:190px;overflow:hidden;position:relative}
.body.open{max-height:none}
.body:not(.open):after{content:"";position:absolute;left:0;right:0;bottom:0;height:52px;background:linear-gradient(180deg,transparent,var(--card))}
.more{background:none;border:none;color:var(--accent);font-size:13px;cursor:pointer;padding:6px 0 0}
.cm{margin-top:12px;border-top:1px dashed var(--line);padding-top:10px}
.cm h4{margin:0 0 8px;font-size:12.5px;color:var(--ink3);letter-spacing:.05em;text-transform:uppercase}
.cm .one{font-size:13.3px;color:var(--ink2);padding:7px 0;border-bottom:1px solid #1c242b}
.cm .one:last-child{border-bottom:none}
.cm .who{color:var(--ink);font-weight:600}
.cm .tag{font-size:11px;color:var(--warn);margin-left:6px}
.cm .lk{font-size:11.5px;color:var(--ink3);margin-left:6px}
table{width:100%;border-collapse:collapse;font-size:13.3px}
th{position:sticky;top:0;background:#10171d;color:var(--ink3);text-align:left;font-size:11.5px;letter-spacing:.04em;text-transform:uppercase;padding:9px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid #1c242b;vertical-align:top}
tr:hover td{background:#161e25}
td.t{color:var(--ink)}
td.a{color:var(--ink3);white-space:nowrap}
td.n{text-align:right;color:var(--ink2);white-space:nowrap}
.yes{color:var(--good)}
.hint{color:var(--ink3);font-size:12.5px;margin:6px 0 14px}
.empty{color:var(--ink3);text-align:center;padding:40px 0}
footer{border-top:1px solid var(--line);padding:18px 0 40px;color:var(--ink3);font-size:12.5px}
</style>
</head>
<body>
<header><div class="wrap">
  <h1>数据预览 · 小红书采集证据库</h1>
  <p class="sub">本页由本地 SQLite 直接导出，所有标题、正文、评论、点赞与链接均来自真实采集结果；点击「原贴」可在新标签打开小红书原文。</p>
  <div class="stats">
    <div class="stat"><b id="s-cards">0</b>搜索结果卡片</div>
    <div class="stat"><b id="s-strict">0</b>标题级严格相关</div>
    <div class="stat"><b id="s-notes">0</b>篇正文深读</div>
    <div class="stat"><b id="s-comments">0</b>条评论</div>
    <div class="stat">导出时间 <b id="s-gen" style="font-size:13px"></b></div>
  </div>
  <div class="tabs">
    <div class="tab on" data-view="notes">深读笔记（正文 + 评论 + 原贴）</div>
    <div class="tab" data-view="cards">卡片库（全部搜索结果）</div>
  </div>
</div></header>
<main class="wrap">
  <section id="view-notes">
    <div class="toolbar">
      <input id="q-notes" type="search" placeholder="搜索标题 / 作者 / 正文 / 评论…">
      <span class="count" id="c-notes"></span>
    </div>
    <p class="hint">每条笔记都可展开全文；评论按「主评论 / 回复某人」区分，点赞数为页面显示值。</p>
    <div id="list-notes"></div>
  </section>
  <section id="view-cards" hidden>
    <div class="toolbar">
      <input id="q-cards" type="search" placeholder="搜索标题 / 作者 / 关键词…">
      <select id="f-strict"><option value="">全部卡片</option><option value="1">只看严格相关</option></select>
      <select id="f-kw"><option value="">全部关键词</option></select>
      <span class="count" id="c-cards"></span>
    </div>
    <p class="hint">卡片只在搜索页采集元数据，未打开正文，因此点赞/评论数可能滞后；排序按点赞从高到低。</p>
    <div class="table-wrap"><table>
      <thead><tr><th style="width:46%">标题</th><th>作者</th><th style="text-align:right">赞</th><th>关键词</th><th>原贴</th></tr></thead>
      <tbody id="rows"></tbody>
    </table></div>
    <div id="empty" class="empty" hidden>没有匹配的卡片</div>
  </section>
</main>
<footer><div class="wrap">
  数据来源：crawlbase 第 2 档真实浏览器 + 真人登录态 · 数据库 <code>安卓控制/data/xiaohongshu.sqlite3</code> · 卡片明细 <code>安卓控制/cards.jsonl</code>
</div></footer>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
document.getElementById('s-cards').textContent = D.stats.cards;
document.getElementById('s-strict').textContent = D.stats.strict;
document.getElementById('s-notes').textContent = D.stats.notes;
document.getElementById('s-comments').textContent = D.stats.comments;
document.getElementById('s-gen').textContent = D.generated;

document.querySelectorAll('.tab').forEach(t => t.onclick = () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('on', x === t));
  document.getElementById('view-notes').hidden = t.dataset.view !== 'notes';
  document.getElementById('view-cards').hidden = t.dataset.view !== 'cards';
});

const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

function cmLine(c) {
  const rel = c.r ? `<span class="tag">回复 ${esc(c.rt || '楼内')}</span>` : '';
  return `<div class="one"><span class="who">${esc(c.a)}</span><span class="lk">赞 ${esc(c.l || '-')} · ${esc(c.d)}</span>${rel}<br>${esc(c.t)}</div>`;
}

function noteCard(n) {
  const cm = n.cm.map(cmLine).join('');
  return `<article class="note" id="n-${esc(n.id)}">
    <h3>${esc(n.title)}</h3>
    <div class="meta">
      <span class="pill">${esc(n.author || '未知作者')}</span>
      <span class="pill">赞 ${esc(n.likes || '-')}</span>
      <span class="pill">${n.mt === 'video' ? '视频' : '图文'}</span>
      ${n.ct ? `<span class="pill">${esc(n.ct)}</span>` : ''}
      <span class="pill">采集 ${esc(n.seen)}</span>
      <a href="${esc(n.url)}" target="_blank" rel="noopener">原贴 →</a>
    </div>
    <div class="body" id="b-${esc(n.id)}">${esc(n.text || '（正文为空或未取到文字）')}</div>
    ${n.text.length > 220 ? `<button class="more" data-id="${esc(n.id)}">展开全文</button>` : ''}
    ${n.cm.length ? `<div class="cm"><h4>评论 ${n.cm.length} 条（页面显示）</h4>${cm}</div>` : '<div class="cm"><h4>评论</h4><div class="one" style="color:var(--ink3)">该篇未采集到评论文本</div></div>'}
  </article>`;
}
const noteHTML = n => noteCard(n);

function renderNotes() {
  const q = document.getElementById('q-notes').value.trim().toLowerCase();
  const list = D.notes.filter(n => !q || (n.title + n.author + n.text + n.cm.map(c => c.a + c.t).join(' ')).toLowerCase().includes(q));
  document.getElementById('c-notes').textContent = `显示 ${list.length} / ${D.notes.length} 篇`;
  document.getElementById('list-notes').innerHTML = list.map(noteHTML).join('') || '<div class="empty">没有匹配的笔记</div>';
  document.querySelectorAll('.more').forEach(b => b.onclick = () => {
    const el = document.getElementById('b-' + b.dataset.id);
    el.classList.toggle('open');
    b.textContent = el.classList.contains('open') ? '收起' : '展开全文';
  });
}

const kws = [...new Set(D.cards.flatMap(c => c.k.split(',')).filter(Boolean))].sort();
const fkw = document.getElementById('f-kw');
kws.forEach(k => { const o = document.createElement('option'); o.value = k; o.textContent = k; fkw.appendChild(o); });

function renderCards() {
  const q = document.getElementById('q-cards').value.trim().toLowerCase();
  const strict = document.getElementById('f-strict').value === '1';
  const kw = fkw.value;
  const list = D.cards.filter(c =>
    (!strict || c.s) && (!kw || c.k.split(',').includes(kw)) &&
    (!q || (c.t + c.a + c.k).toLowerCase().includes(q)));
  document.getElementById('c-cards').textContent = `显示 ${list.length} / ${D.cards.length} 条`;
  document.getElementById('empty').hidden = list.length > 0;
  document.getElementById('rows').innerHTML = list.slice(0, 1500).map(c => `<tr>
    <td class="t">${c.s ? '<span class="yes">●</span> ' : ''}${esc(c.t)}</td>
    <td class="a">${esc(c.a)}</td>
    <td class="n">${c.l || '-'}</td>
    <td class="a">${esc(c.k.split(',')[0] || '')}</td>
    <td><a href="${esc(c.u)}" target="_blank" rel="noopener">打开</a></td>
  </tr>`).join('');
}

document.getElementById('q-notes').oninput = renderNotes;
document.getElementById('q-cards').oninput = renderCards;
document.getElementById('f-strict').onchange = renderCards;
fkw.onchange = renderCards;
renderNotes(); renderCards();

// 支持 ?note=<id> 直接定位到某篇深读笔记（便于从结论页跳转核对）
const want = new URLSearchParams(location.search).get('note');
if (want) {
  document.querySelector('.tab[data-view="notes"]').click();
  const target = document.getElementById('n-' + want);
  if (target) {
    const b = target.querySelector('.more');
    if (b) b.click();
    target.scrollIntoView({block: 'start'});
    target.style.outline = '2px solid var(--accent)';
  } else {
    document.getElementById('q-notes').value = want;
    renderNotes();
  }
}
</script>
</body>
</html>
"""


def main() -> int:
    data = build()
    body = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    OUT.write_text(PAGE.replace("__DATA__", body), encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(OUT), "stats": data["stats"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
