"""Collect 广州/深圳 小产权 notes and their comments from Xiaohongshu over CDP.

Driven exactly like a person using an already-logged-in browser: a real Edge behind
--remote-debugging-port with the tier2 persistent profile, Page.navigate between pages,
Runtime.evaluate to read what the page rendered, and synthetic Input.dispatchMouseEvent
wheel/click for scrolling and expanding replies. No site API endpoint is called and no
cookie is exported. Video notes and 推荐词 chips are skipped, never opened.

Everything lands in housing/小产权/: the SQLite database (data/xhs.sqlite), verbatim note
markdown (原文/), and per-run page evidence (captures/<run>/pages/).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp_browser import (  # noqa: E402
    DB_PATH, PORT, SHANGHAI, XHS_ROOT, dump, ensure_edge, eval_json, human_sleep,
    open_session, save_page, set_state, wall_kind, wait_if_paused, xhs_profile_dir,
)

SCHEMA_SQL = XHS_ROOT / "data" / "schema.sql"
ORIGINALS = XHS_ROOT / "原文"
DIRECTIONS_JSON = XHS_ROOT / "data" / "directions.json"
DEFAULT_TARGET = 500

DEFAULT_KEYWORDS = [
    "广州小产权", "广州小产权房", "广州农民房", "广州 小产权 单间", "广州 小产权 现房",
    "深圳小产权", "深圳小产权房", "深圳农民房", "深圳 小产权 单间", "深圳 小产权 现房",
]

#: 结果页是否还沾着「房子」：连续几屏标题全在说盲盒/搬家/纸巾，这个词就没必要滚到底了
RELEVANT = re.compile(
    r"房|屋|产权|宅基地|自建|统建|回迁|村|租|售|卖|买|楼|公寓|法拍|安居|室|厅|平方|㎡|业主|中介|过户|学位|落户")

#: search results as the page holds them; Vue refs unwrapped, video/hot_query flagged
CARDS_JS = r"""
(() => {
  const unwrap = (v) => (v && typeof v === 'object' && '_rawValue' in v ? v._rawValue : v);
  const s = unwrap(window.__INITIAL_STATE__) || {};
  const feeds = unwrap((s.search || {}).feeds) || [];
  const cards = [];
  for (const f of (Array.isArray(feeds) ? feeds : [])) {
    const u = unwrap(f);
    if (!u || typeof u !== 'object') continue;
    const nc = unwrap(u.noteCard) || {};
    const id = String(u.id || nc.noteId || nc.id || '');
    if (!/^[0-9a-f]{24}$/.test(id)) continue;
    const tag = (nc.cornerTagInfo || []).find(t => t && t.type === 'publish_time') || {};
    cards.push({
      id,
      modelType: u.modelType || '',
      type: nc.type || u.indexType || '',
      xsec: u.xsecToken || nc.xsecToken || '',
      title: nc.displayTitle || nc.title || '',
      author: (unwrap(nc.user) || {}).nickname || (unwrap(nc.user) || {}).nickName || '',
      liked: (unwrap(nc.interactInfo) || {}).likedCount || '',
      comments: (unwrap(nc.interactInfo) || {}).commentCount || '',
      publish_tag: tag.text || '',
      card_json: JSON.parse(JSON.stringify(u, (k, v) => (v && v._rawValue !== undefined ? v._rawValue : v))),
    });
  }
  return JSON.stringify({url: location.href, title: document.title || '',
                         body_text: (document.body && document.body.innerText || '').slice(0, 1500),
                         login_wall: !!document.querySelector('.login-container, #login-modal'),
                         cards});
})()
"""

#: note page: author's text verbatim + every rendered comment thread
NOTE_JS = r"""
(() => {
  const unwrap = (v) => (v && typeof v === 'object' && '_rawValue' in v ? v._rawValue : v);
  const q = (sel, root) => { const e = (root || document).querySelector(sel); return e ? e.innerText.trim() : ''; };
  const s = unwrap(window.__INITIAL_STATE__) || {};
  const map = unwrap((unwrap(s.note) || {}).noteDetailMap) || {};
  let key = Object.keys(map)[0] || '';
  if (!key) {
    const m = location.pathname.match(/\/(?:explore|search_result|item)\/([0-9a-f]{24})/);
    key = m ? m[1] : '';
  }
  const detail = unwrap(map[key]) || {};
  const note = unwrap(detail.note) || {};
  const ii = unwrap(note.interactInfo) || {};
  const threads = Array.from(document.querySelectorAll('.parent-comment')).map((pc, i) => {
    const items = Array.from(pc.querySelectorAll('.comment-item')).map(el => {
      const g = (sel) => { const e = el.querySelector(sel); return e ? e.innerText.trim() : ''; };
      return {
        author: g('.author .name, .name'),
        text: g('.note-content .content, .content'),
        timeText: g('.date'),
        location: g('.location'),
        likeText: g('.like-wrapper .count, .like .count'),
        isSub: el.classList.contains('comment-item-sub'),
        raw: (el.innerText || '').trim().slice(0, 700),
      };
    }).filter(c => c.text || c.raw);
    return {thread: i, items, showMore: (pc.querySelector('.show-more') || {}).innerText || ''};
  });
  return JSON.stringify({
    url: location.href, title: document.title || '',
    login_wall: !!document.querySelector('.login-container, #login-modal'),
    page_text: ((document.querySelector('#noteContainer') || document.body) || {}).innerText
                 ? (document.querySelector('#noteContainer') || document.body).innerText.slice(0, 5000) : '',
    note: {
      id: String(note.noteId || key || ''),
      type: note.type || '',
      title: note.title || '',
      desc: note.desc || '',
      time: note.time || null,
      last_update: note.lastUpdateTime || null,
      author: (unwrap(note.user) || {}).nickname || '',
      author_id: (unwrap(note.user) || {}).userId || '',
      xsec: note.xsecToken || '',
      liked: ii.likedCount || '', collected: ii.collectedCount || '',
      comments_hint: ii.commentCount || '', shared: ii.shareCount || '',
      tags: (unwrap(note.tagList) || []).map(t => (t && t.name) || '').filter(Boolean),
      images: (unwrap(note.imageList) || []).map(im => (unwrap(im) || {}).urlDefault
               || (unwrap(im) || {}).urlPre || '').filter(Boolean),
    },
    total_text: q('.comments-container .total, .total'),
    threads,
    show_more_left: document.querySelectorAll('.parent-comment .show-more').length,
    dom_comment_count: document.querySelectorAll('.comment-item').length,
  });
})()
"""

PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:万元|万|[wW])")
AREA_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:㎡|平米|平方米|平方)的?")
ROOM_RE = re.compile(r"([0-9一二三四五六七八九十])\s*房\s*([0-9一二三四五六七八九十])\s*厅")
FEATURE_WORDS = ("电梯", "楼梯", "独栋", "整栋", "单身公寓", "单间", "一房一厅", "两房", "三房",
                 "绿本", "红本", "集资房", "回迁房", "村委", "收据", "律师见证", "永久使用",
                 "旧改", "拆迁", "公寓", "毛坯", "精装", "现房", "自建房")


def to_int(value) -> int | None:
    digits = re.sub(r"\D", "", str(value or ""))
    return int(digits) if digits else None


_COUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([万千wWkK]?)")


def to_count(value) -> int | None:
    """页面上的互动数会写成「1.2万」「3千+」「128」；直接抠数字会把 1.2万 读成 12。"""
    text = str(value or "").strip().replace("+", "").replace(",", "")
    if not text:
        return None
    m = _COUNT_RE.fullmatch(text)
    if not m:
        return to_int(text)
    mult = {"万": 10000, "w": 10000, "W": 10000, "千": 1000, "k": 1000, "K": 1000}.get(m.group(2), 1)
    return int(float(m.group(1)) * mult)


# 页面偶尔把整条评论的外壳（作者名 / 「作者」角标 / 日期+地点 / 赞或点赞数 / 回复）当成正文返回，
# 被删掉的评论尤其如此。这些行各自有字段，留在正文里就是脏数据。
_DATE_LINE_RE = re.compile(r"^(?:\d{4}-)?\d{1,2}-\d{1,2}(?:[一-龥]{2,3})?$")
_CHROME_LINES = {"回复", "分享", "举报", "赞", "作者"}


def strip_metadata_lines(text: str, *, author: str = "", like_text: str = "") -> str:
    """评论正文里剔掉「其实是外壳行」的那些行；纯外壳的评论因此变成空字符串。"""
    kept = []
    for line in (text or "").splitlines():
        s = line.strip()
        if s and (s == author or s in _CHROME_LINES or _DATE_LINE_RE.match(s)
                  or (like_text and s == like_text.strip()) or re.fullmatch(r"赞\s*\d+", s)):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def extract_signals(text: str) -> dict:
    """Heuristic triage hints pulled from the author's own words; never a verified price."""
    prices = []
    for num in PRICE_RE.findall(text):
        try:
            val = float(num)
        except ValueError:
            continue
        if val <= 3000:
            prices.append(round(val, 2))
    areas = []
    for num in AREA_RE.findall(text):
        try:
            val = float(num)
        except ValueError:
            continue
        if 5 <= val <= 2000:
            areas.append(val)
    return {
        "price_wan": sorted(set(prices))[:8],
        "area_sqm": sorted(set(areas))[:8],
        "rooms": sorted({f"{r}房{h}厅" for r, h in ROOM_RE.findall(text)})[:6],
        "features": sorted({w for w in FEATURE_WORDS if w in text}),
    }


def city_of(keyword: str) -> str:
    for city in ("广州", "深圳", "东莞", "佛山", "中山", "珠海", "惠州"):
        if city in keyword:
            return city
    return ""


def slugify(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"\s+", "", (text or "").strip())
    cleaned = re.sub(r"[^\w一-鿿-]", "", cleaned)
    return (cleaned[:limit] or "无标题")


def render_original(row: dict, comments: list[dict], *, pass_count: int | None = None) -> str:
    n = row["note"]
    lines = [f"# {n['title'] or n['desc'][:40] or '(无标题)'}", ""]
    lines += [f"- 城市：{row['city'] or '未标注'}　搜索词：{row['keyword']}",
              f"- 作者：{n['author'] or '未知'}（`{n['author_id'] or '?'}`）",
              f"- 发布：{row['published_at'] or '页面未给出'}　笔记类型：{n['type'] or '未知'}",
              f"- 互动：点赞 {n['liked'] or '?'} / 收藏 {n['collected'] or '?'} / 评论 {n['comments_hint'] or '?'}",
              f"- 原帖：{row['url']}",
              f"- 笔记 ID：`{n['id']}`　采集时间：{row['collected_at']}", ""]
    lines += ["## 正文原文", "", "> " + (n["desc"] or "(正文为空)").replace("\n", "\n> "), ""]
    if n["tags"]:
        lines += ["## 标签", "", " ".join(f"`{t}`" for t in n["tags"]), ""]
    if n["images"]:
        lines += ["## 配图链接", ""] + [f"- {u}" for u in n["images"]] + [""]
    stored = len(comments)
    shown = n["comments_hint"] or "?"
    count_text = (f"库里存下 {stored} 条，本轮取到 {pass_count} 条，页面显示 {shown} 条"
                  if pass_count is not None and pass_count != stored
                  else f"库里存下 {stored} 条，页面显示 {shown} 条")
    lines += [f"## 评论原文（{count_text}）", ""]
    if not comments:
        lines += ["(评论区没取到内容)", ""]
    for c in comments:
        if c["is_sub"]:
            lines += [f"  - 回复 **{c['author'] or '匿名'}**：{c['text']}"
                      + (f"　（{c['time_text']} {c['location']}）" if (c["time_text"] or c["location"]) else ""), ""]
        else:
            head = f"**{c['author'] or '匿名'}**"
            meta = "　".join(x for x in (c["time_text"], c["location"], c["like_text"]) if x)
            lines += [f"{head}　{meta}".rstrip(), "", f"　{c['text']}", ""]
    return "\n".join(lines).rstrip() + "\n"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # 采集批次与离线的回灌/重刷可能同时在写同一个库：等锁，别把正在跑的那批顶掉
    conn.execute("PRAGMA busy_timeout = 20000")
    conn.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))
    ensure_columns(conn)
    conn.commit()
    return conn


# 已经存在的表不会因为 CREATE TABLE IF NOT EXISTS 长出新列，改 schema 后得显式补。
ADDED_COLUMNS = {
    # 一次普查花的墙钟时间和「是不是被时间截断的」：没截断又没滚到底是不成立的读法
    "harvests": {"seconds": "INTEGER", "capped": "INTEGER NOT NULL DEFAULT 0"},
}


def ensure_columns(conn: sqlite3.Connection) -> None:
    for table, cols in ADDED_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"pragma table_info({table})")}
        for name, ddl in cols.items():
            if name not in have:
                conn.execute(f"alter table {table} add column {name} {ddl}")


def known_note_ids(conn: sqlite3.Connection) -> set[str]:
    return {r["id"] for r in conn.execute("select id from notes")}


def note_row_from_db(conn: sqlite3.Connection, note_id: str) -> dict | None:
    """把库里那一行拼回 render_original 需要的形状（原文永远是库的视图，不是本轮的快照）。"""
    r = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if r is None:
        return None
    note = {"id": r["id"], "title": r["title"], "desc": r["desc_text"], "author": r["author"],
            "author_id": r["author_id"], "type": r["note_type"], "liked": r["liked_count"],
            "collected": r["collected_count"], "comments_hint": r["comment_count"],
            "shared": r["share_count"],
            "images": json.loads(r["image_urls_json"] or "[]"),
            "tags": json.loads(r["tag_list_json"] or "[]"), "xsec": ""}
    return {"note_id": r["id"], "keyword": r["keyword"], "city": r["city"], "url": r["url"],
            "published_at": r["published_at"], "collected_at": r["collected_at"], "note": note}


def comments_from_db(conn: sqlite3.Connection, note_id: str) -> list[dict]:
    return [dict(c) for c in conn.execute(
        "SELECT thread_index AS thread, position, is_sub, author, text, time_text, location,"
        " like_text FROM comments WHERE note_id=? ORDER BY position, id", (note_id,))]


def write_original(conn: sqlite3.Connection, note_id: str, md_name: str, *,
                   pass_count: int | None = None) -> bool:
    row = note_row_from_db(conn, note_id)
    if row is None:
        return False
    (ORIGINALS / md_name).write_text(
        render_original(row, comments_from_db(conn, note_id), pass_count=pass_count),
        encoding="utf-8")
    return True


def backfill_cards() -> int:
    """离线把历次批次已经落盘的搜索页（search-*.json）回灌进广度层。

    前两轮的卡片本来就 dump 在 captures/ 里，回灌一次就能让「每方向多少条」这个数
    从第一条批次起就成立，不用重新开浏览器再滚一遍。
    """
    conn = connect()
    dirs = sync_directions(conn)
    kw2dir = {}
    for d in dirs:
        for kw in d["keywords"]:
            kw2dir.setdefault(kw, d["key"])
    conn.execute("INSERT OR IGNORE INTO directions (key, name, city, target, keywords_json, updated_at)"
                 " VALUES ('misc', '未编入方向的关键词', '', 0, '[]', ?)",
                 (datetime.now(SHANGHAI).isoformat(),))
    files = sorted((XHS_ROOT / "captures").glob("*/search-*.json"))
    total = new = orphan_kw = 0
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        keyword = data.get("keyword") or ""
        stamp = f.parent.name
        try:
            seen_at = datetime.strptime(stamp, "%Y-%m-%d-%H%M%S").replace(tzinfo=SHANGHAI).isoformat()
        except ValueError:
            seen_at = datetime.fromtimestamp(f.stat().st_mtime, SHANGHAI).isoformat()
        dir_key = kw2dir.get(keyword, "misc")
        if keyword not in kw2dir:
            orphan_kw += 1
        for pos, c in enumerate(data.get("cards", [])):
            if c.get("modelType") == "hot_query" or not c.get("id"):
                continue
            city = c.get("city") or city_of(keyword)
            if upsert_card(conn, stamp, c, keyword=keyword, city=city,
                           direction_key=dir_key, position=pos, seen_at=seen_at):
                new += 1
            total += 1
        conn.commit()
    stats = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    detailed = conn.execute("SELECT COUNT(*) FROM notes n JOIN cards c ON c.id = n.id").fetchone()[0]
    conn.close()
    print(f"回灌 {len(files)} 份搜索页 · 卡片行 {total} 条（库里新增 {new}）· 库内卡片共 {stats} 张，"
          f"其中已深挖 {detailed} 条" + (f"；{orphan_kw} 份搜索页的关键词不在方向清单里，记到 misc"
                                        if orphan_kw else ""))
    return 0


def render_only() -> int:
    """离线按库里的现状重刷全部原文（改文案或修数据后用，不用重新开浏览器）。"""
    conn = connect()
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    rows = conn.execute("SELECT id, original_md_path FROM notes ORDER BY collected_at").fetchall()
    missing = [r["id"] for r in rows if not r["original_md_path"]]
    written = 0
    for r in rows:
        name = Path(r["original_md_path"]).name
        if write_original(conn, r["id"], name):
            written += 1
    conn.close()
    print(f"重刷原文 {written} 份 -> {ORIGINALS}" + (f"；缺路径的 {len(missing)} 条未动" if missing else ""))
    return 0


def record_source(conn, run_key, kind, url, evidence, *, keyword=None, note_id=None,
                  cards_seen=None, cards_kept=None) -> int:
    cur = conn.execute(
        "INSERT INTO sources (run_key, kind, keyword, note_id, url, html_path, png_path, sha256,"
        " captured_at, cards_seen, cards_kept) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_key, kind, keyword, note_id, url, evidence.get("html_path"), evidence.get("png_path"),
         evidence.get("sha256"), datetime.now(SHANGHAI).isoformat(), cards_seen, cards_kept))
    return int(cur.lastrowid)


def scroll_feed(session, times: int, x: int = 660, y: int = 420) -> None:
    """Synthetic wheel events only — same load behaviour as a real scroll."""
    for _ in range(times):
        session.scroll(delta_y=int(random.uniform(900, 1600)), x=x, y=y)
        human_sleep(1.8, 3.6)


# ---------------------------------------------------------------------------
# 广度层：方向清单 + 搜索结果卡片
# ---------------------------------------------------------------------------

def load_directions() -> list[dict]:
    """方向清单是数据文件（data/directions.json），加关键词不用改代码。"""
    try:
        raw = json.loads(DIRECTIONS_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    default_target = int(raw.get("target_default") or DEFAULT_TARGET)
    out: list[dict] = []
    for d in raw.get("directions", []):
        kws = [str(k).strip() for k in d.get("keywords", []) if str(k).strip()]
        if not kws:
            continue
        out.append({"key": str(d["key"]), "name": str(d.get("name") or d["key"]),
                    "city": str(d.get("city") or city_of(kws[0])),
                    "target": int(d.get("target") or default_target), "keywords": kws})
    return out


def sync_directions(conn) -> list[dict]:
    dirs = load_directions()
    now = datetime.now(SHANGHAI).isoformat()
    for d in dirs:
        conn.execute("INSERT OR REPLACE INTO directions (key, name, city, target, keywords_json, updated_at)"
                     " VALUES (?,?,?,?,?,?)",
                     (d["key"], d["name"], d["city"], d["target"],
                      json.dumps(d["keywords"], ensure_ascii=False), now))
    conn.commit()
    return dirs


def pick_directions(conn, args) -> list[dict]:
    """--direction 可以按 key 或城市挑；都不给就跑清单里的全部方向。"""
    dirs = sync_directions(conn)
    wanted = [w.strip() for a in (args.direction or []) for w in a.split(",") if w.strip()]
    if not wanted:
        return dirs
    picked = [d for d in dirs if d["key"] in wanted or d["city"] in wanted or d["name"] in wanted]
    unknown = [w for w in wanted if not any(w in (d["key"], d["city"], d["name"]) for d in dirs)]
    if unknown:
        print(f"方向清单里没有这些：{unknown}", file=sys.stderr)
    return picked


def upsert_card(conn, run_key, card, *, keyword, city, direction_key, position, seen_at) -> bool:
    """卡片只存搜索页已经渲染出来的那几个字段。返回这张是不是库里第一次出现。"""
    url = f"https://www.xiaohongshu.com/explore/{card['id']}"
    conn.execute(
        "INSERT INTO cards (id, note_type, title, author, liked_count, comment_hint, publish_tag,"
        " xsec_token, url, keyword, city, direction_key, first_run_key, first_seen_at, last_seen_at,"
        " hits, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)"
        " ON CONFLICT(id) DO UPDATE SET"
        "   last_seen_at = excluded.last_seen_at,"
        "   hits = cards.hits + 1,"
        "   liked_count = COALESCE(excluded.liked_count, cards.liked_count),"
        "   comment_hint = COALESCE(excluded.comment_hint, cards.comment_hint),"
        "   xsec_token = CASE WHEN excluded.xsec_token <> '' THEN excluded.xsec_token"
        "                      ELSE cards.xsec_token END,"
        "   title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE cards.title END",
        (card["id"], card.get("type") or "", card.get("title") or "", card.get("author") or "",
         to_count(card.get("liked")), to_count(card.get("comments")), card.get("publish_tag") or "",
         card.get("xsec") or "", url, keyword, city, direction_key, run_key, seen_at, seen_at,
         json.dumps({k: v for k, v in card.items() if k != "card_json"}, ensure_ascii=False)))
    conn.execute("INSERT OR IGNORE INTO card_hits (card_id, direction_key, keyword, position, run_key, seen_at)"
                 " VALUES (?,?,?,?,?,?)", (card["id"], direction_key, keyword, position, run_key, seen_at))
    return conn.execute("SELECT first_run_key = ? FROM cards WHERE id = ?",
                        (run_key, card["id"])).fetchone()[0] == 1


def open_run(args, keywords, note: str) -> tuple[str, Path, sqlite3.Connection]:
    run_key = datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S")
    run = XHS_ROOT / "captures" / run_key
    run.mkdir(parents=True, exist_ok=True)
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    profile = Path(args.profile) if args.profile else xhs_profile_dir()
    set_state(run, "initializing", note, keywords=keywords, mode=getattr(args, "mode", "collect"),
              port=args.port, profile=str(profile))
    dump(run / "config.json", {"run_key": run_key, "mode": getattr(args, "mode", "collect"),
                               "keywords": keywords, "profile": str(profile), "port": args.port,
                               "argv": vars(args), "started_at": datetime.now(SHANGHAI).isoformat()})
    conn = connect()
    conn.execute("INSERT OR REPLACE INTO runs (run_key, started_at, keywords_json, note_limit, profile, note)"
                 " VALUES (?,?,?,?,?,?)",
                 (run_key, datetime.now(SHANGHAI).isoformat(), json.dumps(keywords, ensure_ascii=False),
                  args.max_notes, str(profile), note))
    conn.commit()
    return run_key, run, conn


def finish_run(conn, run, run_key, args, outcome, summary) -> None:
    totals = conn.execute("SELECT COUNT(*) n FROM notes").fetchone()["n"]
    ctotals = conn.execute("SELECT COUNT(*) n FROM comments").fetchone()["n"]
    cards = conn.execute("SELECT COUNT(*) n FROM cards").fetchone()["n"]
    conn.execute("UPDATE runs SET finished_at=?, status=?, notes_collected=?, comments_collected=?"
                 " WHERE run_key=?",
                 (datetime.now(SHANGHAI).isoformat(), outcome,
                  summary.get("notes_saved", 0), summary.get("comments_saved", 0), run_key))
    conn.commit()
    conn.close()
    rest = {k: v for k, v in summary.items() if k != "message"}
    set_state(run, outcome, summary["message"], **rest,
              dbTotals={"notes": totals, "comments": ctotals, "cards": cards})
    dump(run / "run-meta.json", {"run_key": run_key, "status": outcome, **summary,
                                 "db_totals": {"notes": totals, "comments": ctotals, "cards": cards}})


def keyword_last_harvest(conn) -> dict[str, str]:
    """每个关键词最近一次「滚到底」的时间：靠它自动接着上一波的尾巴往下走。

    读 harvests 而不是 card_hits —— 常规采集在结果页只滚两三次也算「见过卡片」，
    但那不算普查，不能因为见过就把主力关键词跳过。
    """
    return {r["keyword"]: r["at"] for r in conn.execute(
        "SELECT keyword, MAX(harvested_at) AS at FROM harvests GROUP BY keyword")}


def harvest_todo(conn, dirs, args) -> list[tuple[dict, str]]:
    """这一波要跑哪些关键词：--skip-hours 之内的不重复滚，跑满 --max-keywords 就收。"""
    last = keyword_last_harvest(conn)
    cutoff = None
    if args.skip_hours:
        cutoff = (datetime.now(SHANGHAI) - timedelta(hours=args.skip_hours)).isoformat()
    todo: list[tuple[dict, str]] = []
    for d in dirs:
        for kw in d["keywords"]:
            if cutoff and (last.get(kw) or "") >= cutoff:
                continue
            todo.append((d, kw))
    if args.max_keywords:
        todo = todo[:args.max_keywords]
    return todo


def classify_wave(reached_bottom: bool, cut_by_budget: bool, wall: str | None) -> tuple[int, int]:
    """一波普查结束时，这一行的「最多捞到」能不能当上限读。

    plateau=1 是滚到连续 N 轮不新增，测到了这个关键词的天花板；
    capped=1 是没到底就被滚动次数或时间预算截断，这个数只能当下限看，下次还得滚。
    被拦（wall）时两个都不成立 —— 那次数不是页面给的answer。
    """
    if wall:
        return 0, 0
    if reached_bottom:
        return 1, 0
    return 0, 1


def harvest(args) -> int:
    """广度层：逐方向、逐关键词把结果页滚到底，只存卡片不开笔记。

    每轮都读一次卡片列表，连续 --quiet-rounds 轮不新增就判定到底 —— 这个数就是
    「一个关键词最多能捞到多少条」的实测上限，也是「每方向 500 / 总数 10000」能不能到的依据。
    """
    conn0 = connect()
    dirs = pick_directions(conn0, args)
    if not dirs:
        print("方向清单是空的：检查 小产权/data/directions.json", file=sys.stderr)
        conn0.close()
        return 2
    todo = harvest_todo(conn0, dirs, args)
    conn0.close()
    if not todo:
        print(f"这一波没有要跑的关键词：{args.skip_hours} 小时内都普查过了")
        return 0
    run_key, run, conn = open_run(args, [kw for _, kw in todo],
                                  f"广度层卡片普查 · 本波 {len(todo)} 个关键词（清单共 "
                                  f"{sum(len(d['keywords']) for d in dirs)} 个 / {len(dirs)} 个方向）")
    outcome = "complete"
    new_total = 0
    irrelevant_keywords = 0
    trace_all = []
    set_state(run, "opening_browser", f"连接/启动带调试口的 Edge（端口 {args.port}）")
    ensure_edge(args.port, Path(args.profile) if args.profile else xhs_profile_dir(),
                f"https://www.xiaohongshu.com/search_result?keyword={quote(todo[0][1])}")
    session = open_session(args.port)
    try:
        for index, (direction, keyword) in enumerate(todo, 1):
            wait_if_paused(run)
            city = direction["city"] or city_of(keyword)
            search_url = (f"https://www.xiaohongshu.com/search_result?keyword={quote(keyword)}"
                          f"&source=web_explore_feed")
            set_state(run, "searching", f"[{index}/{len(todo)}] {direction['name']} · 「{keyword}」",
                      keyword=keyword, direction=direction["key"], directionIndex=index, city=city)
            session.navigate(search_url, wait_until="domcontentloaded")
            human_sleep(3.5, 6)

            pool: dict[str, dict] = {}
            written: set[str] = set()
            trace, quiet, wall = [], 0, None
            irrelevant_streak = 0
            # 一个关键词最多占这么多墙钟时间：+20/+0 交替的页面能一直「还在涨」，
            # 没有这个预算一波普查能挂四五个小时，风险全程压在同一台已登录浏览器上。
            budget = args.keyword_max_minutes * 60
            started = time.monotonic()
            capped = False
            scroll_round = 0
            while scroll_round < args.harvest_scrolls:
                scroll_round += 1
                page = eval_json(session, CARDS_JS)
                wall = wall_kind(page)
                if wall:
                    break
                before = len(pool)
                for pos, c in enumerate(page.get("cards", [])):
                    if c.get("modelType") == "hot_query" or not c.get("id"):
                        continue
                    pool.setdefault(c["id"], c)
                    if c["id"] not in written:
                        now = datetime.now(SHANGHAI).isoformat()
                        upsert_card(conn, run_key, c, keyword=keyword, city=city,
                                    direction_key=direction["key"], position=pos, seen_at=now)
                        written.add(c["id"])
                        new_total += 1
                grew = len(pool) - before
                quiet = quiet + 1 if grew == 0 else 0
                # 结果页一眼就是无关内容（盲盒/搬家/纸巾）就别往下滑了：连续两屏标题全不沾房子，
                # 这个词已经废了——要么被降权要么词本身不对，再多滚也是白费时间还加重风控。
                titled = [(c.get("title") or "").strip() for c in page.get("cards", [])
                          if c.get("id") and (c.get("title") or "").strip()]
                if len(titled) >= 5 and not any(RELEVANT.search(t) for t in titled):
                    irrelevant_streak += 1
                else:
                    irrelevant_streak = 0
                if irrelevant_streak >= 2:
                    wall = "irrelevant"
                    break
                spent = time.monotonic() - started
                trace.append({"scroll": scroll_round, "cardsInPage": len(page.get("cards", [])),
                              "unique": len(pool), "new": grew, "quietStreak": quiet,
                              "seconds": round(spent, 1)})
                conn.commit()
                set_state(run, "scrolling",
                          f"[{index}/{len(todo)}]「{keyword}」第 {scroll_round} 次滚动："
                          f"累计去重 {len(pool)} 条（+{grew}）· 已用 {int(spent)} 秒"
                          f"（预算 {budget} 秒）· 库里新增 {new_total}",
                          keyword=keyword, direction=direction["key"], unique=len(pool),
                          newThisRun=new_total, scroll=scroll_round, seconds=round(spent, 1))
                if quiet >= args.quiet_rounds:
                    break
                if spent >= budget:
                    capped = True
                    break
                scroll_feed(session, 2)
            spent_total = round(time.monotonic() - started, 1)
            evidence = save_page(session, run,
                                 f"{'wall' if wall else 'search'}-{index}-{slugify(keyword, 12)}",
                                 screenshot=bool(wall))
            src_id = record_source(conn, run_key, "search", page.get("url") or search_url, evidence,
                                   keyword=keyword, cards_seen=len(pool), cards_kept=len(written))
            videos = sum(1 for c in pool.values() if c.get("type") == "video")
            plateau, capped = classify_wave(quiet >= args.quiet_rounds, capped, wall)
            conn.execute(
                "INSERT INTO harvests (run_key, direction_key, keyword, scrolls, unique_cards,"
                " video_cards, plateau, seconds, capped, wall, page_file, harvested_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_key, direction["key"], keyword, len(trace), len(pool), videos, plateau,
                 spent_total, capped, wall, evidence.get("html_path"),
                 datetime.now(SHANGHAI).isoformat()))
            dump(run / f"harvest-{index}.json",
                 {"direction": direction["key"], "keyword": keyword, "url": search_url,
                  "source_id": src_id, "unique_cards": len(pool), "video_cards": videos,
                  "text_cards": len(pool) - videos, "scrolls_used": len(trace),
                  "seconds": spent_total, "budget_seconds": budget,
                  "plateau": bool(plateau), "capped": bool(capped), "wall": wall, "trace": trace})
            conn.commit()
            trace_all.append({"direction": direction["key"], "keyword": keyword,
                              "unique": len(pool), "video": videos, "scrolls": len(trace),
                              "seconds": spent_total, "plateau": bool(plateau),
                              "capped": bool(capped), "wall": wall})
            if wall in ("blocked", "login"):
                outcome = "blocked"
                set_state(run, "blocked",
                          f"{'风控/验证' if wall == 'blocked' else '登录'}墙出现在「{keyword}」"
                          f"第 {len(trace)} 次滚动；已存 {new_total} 张卡片，请在 Edge 窗口人工处理",
                          keyword=keyword, wall=wall, newCards=new_total)
                return 5 if wall == "blocked" else 3
            if wall == "irrelevant":
                # 单个词的结果页全是无关内容：跳过它接着跑下一个；但连续 3 个词都这样，
                # 就不是词的问题了，是账号被软性降权——停下来走冷却探针，别再喂请求。
                irrelevant_keywords += 1
                set_state(run, "searching",
                          f"「{keyword}」的结果页连续两屏不沾房子，提前停"
                          f"（本波连续第 {irrelevant_keywords} 个这样的词）",
                          keyword=keyword, wall=wall, newCards=new_total)
                if irrelevant_keywords >= 3:
                    outcome = "blocked"
                    set_state(run, "blocked",
                              f"连续 {irrelevant_keywords} 个关键词的结果页全是无关内容——"
                              f"账号疑似被软性降权。已存 {new_total} 张卡片；"
                              f"冷却后再探：bash scripts/xhs-cooldown-probe.sh 4500",
                              keyword=keyword, wall=wall, newCards=new_total)
                    return 5
                human_sleep(args.delay_min, args.delay_max)
                continue
            irrelevant_keywords = 0
            human_sleep(args.delay_min, args.delay_max)
        bottoms = sum(1 for t in trace_all if not t["capped"])
        dump(run / "harvest-summary.json", {"run_key": run_key, "keywords": trace_all,
                                            "new_cards": new_total,
                                            "keywords_at_bottom": bottoms,
                                            "keywords_cut_by_budget": len(trace_all) - bottoms})
        set_state(run, "saving", f"本批新增卡片 {new_total} 张", newCards=new_total)
        set_state(run, "complete",
                  f"这一波普查了 {len(trace_all)} 个关键词：{bottoms} 个滚到不再新增（上限已测出），"
                  f"{len(trace_all) - bottoms} 个是被滚动次数或时间预算截断的；新增卡片 {new_total} 张")
        return 0
    except KeyboardInterrupt:
        outcome = "partial"
        set_state(run, "partial", "收到中断信号；已写库的卡片都在，可直接续采")
        return 1
    except Exception as exc:  # noqa: BLE001
        outcome = "error"
        set_state(run, "error", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            if not args.keep_open:
                session.close()
        except Exception:  # noqa: BLE001
            pass
        finish_run(conn, run, run_key, args, outcome, {
            "message": f"卡片普查结束：本批新增 {new_total} 张卡片，跑完 {len(trace_all)} 个关键词",
            "notes_saved": 0, "comments_saved": 0, "cards_new": new_total,
            "keywords_done": len(trace_all)})


FILL_ORDERS = {"fresh": "c.last_seen_at DESC",
               "hot": "COALESCE(c.comment_hint,0) DESC, COALESCE(c.liked_count,0) DESC",
               "old": "c.first_seen_at ASC",
               "random": "RANDOM()",
               # 标题像真实挂牌/带价的先开：出售·转让·一口价·N万·N万起排最前，再按新鲜度
               "listed": ("(CASE WHEN c.title LIKE '%出售%' OR c.title LIKE '%转让%'"
                          " OR c.title LIKE '%转手%' OR c.title LIKE '%一口价%'"
                          " OR c.title LIKE '%直售%' OR c.title LIKE '%笋盘%' THEN 0 ELSE 1 END),"
                          "(CASE WHEN c.title GLOB '*[0-9]万*' THEN 0 ELSE 1 END),"
                          "c.last_seen_at DESC")}


def fill_queue(conn, dirs, *, per_direction: int, order: str = "fresh",
               limit: int | None = None) -> list[dict]:
    """每个方向挑 per_direction 条「还没入库正文」的图文卡片排队补采。

    打不开过两次（多半是 token 过期或帖子被删）的卡片不再排，避免一批里死磕同一批废卡。
    """
    if order not in FILL_ORDERS:
        raise ValueError(f"未知的排队口径：{order}")
    out: list[dict] = []
    for direction in dirs:
        out.extend(dict(r) for r in conn.execute(
            "SELECT c.id, c.xsec_token, c.title, h.keyword, d.city, d.key AS direction_key"
            "  FROM cards c JOIN card_hits h ON h.card_id = c.id"
            "  JOIN directions d ON d.key = h.direction_key"
            " WHERE h.direction_key = ? AND c.note_type <> 'video' AND c.open_fail_count < 2"
            "   AND COALESCE(c.xsec_token, '') <> '' AND c.id NOT IN (SELECT id FROM notes)"
            f" ORDER BY {FILL_ORDERS[order]} LIMIT ?", (direction["key"], per_direction)))
    return out[:limit] if limit else out


def fill(args) -> int:
    """深挖队列：从已捞到的卡片里挑还没入库正文的，按方向补齐开一次、存一条。

    默认先补「最近一次滚到的」卡片 —— 卡片上的 xsec_token 会过期，新鲜的那批才打得开。
    """
    conn0 = connect()
    dirs = pick_directions(conn0, args)
    conn0.close()
    if not dirs:
        print("方向清单是空的：检查 小产权/data/directions.json", file=sys.stderr)
        return 2
    run_key, run, conn = open_run(args, [d["key"] for d in dirs],
                                  f"深挖队列 · {len(dirs)} 个方向 × 每方向 {args.fill_per_direction} 条")
    queue = fill_queue(conn, dirs, per_direction=args.fill_per_direction,
                       order=args.fill_order, limit=args.max_notes)
    outcome = "complete" if queue else "partial"
    notes_saved = comments_saved = 0
    skipped_empty: list[dict] = []
    seen_ids: set[str] = set()
    if not queue:
        set_state(run, "partial", "队列是空的：卡片还没普查出来，或全都已入库/打不开")
        finish_run(conn, run, run_key, args, "partial",
                   {"message": "无可补采卡片", "notes_saved": 0, "comments_saved": 0})
        return 0
    set_state(run, "opening_browser", f"连接/启动带调试口的 Edge（端口 {args.port}）；本轮队列 {len(queue)} 条")
    ensure_edge(args.port, Path(args.profile) if args.profile else xhs_profile_dir(),
                f"https://www.xiaohongshu.com/explore/{queue[0]['id']}")
    session = open_session(args.port)
    try:
        for item in queue:
            wait_if_paused(run)
            card = {"id": item["id"], "xsec": item["xsec_token"], "title": item["title"]}
            status, saved = detail_note(session, run, conn, run_key, card=card,
                                        keyword=item["keyword"], city=item["city"], args=args,
                                        skipped_empty=skipped_empty, seen_ids=seen_ids)
            if status == "blocked":
                outcome = "blocked"
                return 5
            if status != "saved":
                continue
            notes_saved += 1
            comments_saved += saved
            set_state(run, "saving",
                      f"队列 {len(queue)} 条 · 本批已补 {notes_saved} 条笔记 / {comments_saved} 条评论",
                      notesSaved=notes_saved, queueLeft=len(queue) - notes_saved,
                      direction=item["direction_key"])
            human_sleep(args.delay_min, args.delay_max)
        return 0
    except KeyboardInterrupt:
        outcome = "partial"
        set_state(run, "partial", "收到中断信号；已写库的都在，可直接续采")
        return 1
    except Exception as exc:  # noqa: BLE001
        outcome = "error"
        set_state(run, "error", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            if not args.keep_open:
                session.close()
        except Exception:  # noqa: BLE001
            pass
        finish_run(conn, run, run_key, args, outcome, {
            "message": f"深挖队列结束：本批新增 {notes_saved} 条笔记 / {comments_saved} 条评论",
            "notes_saved": notes_saved, "comments_saved": comments_saved, "queue": len(queue)})


def detail_note(session, run, conn, run_key, *, card, keyword, city, args,
                skipped_empty: list, seen_ids: set) -> tuple[str, int]:
    """打开一篇笔记：正文与评论逐字入库，原文按库的现状重写。

    返回 ("saved"|"empty"|"blocked"|"error", 本轮取到的评论数)。调用方只管计数和节流，
    采集模式（边搜边采 / 队列补采）都走这一个函数。
    """
    note_id = card["id"]
    token = card.get("xsec") or card.get("xsec_token") or ""
    note_url = (f"https://www.xiaohongshu.com/explore/{note_id}"
                f"?xsec_token={quote(token, safe='')}&xsec_source=pc_search")
    set_state(run, "opening_note", f"打开笔记 {note_id}", noteId=note_id, keyword=keyword)
    try:
        session.navigate(note_url, wait_until="domcontentloaded")
    except Exception as exc:  # noqa: BLE001
        set_state(run, "error", f"笔记页打不开 {note_id}：{type(exc).__name__}", noteId=note_id)
        conn.execute("UPDATE cards SET open_fail_count = open_fail_count + 1 WHERE id = ?", (note_id,))
        conn.commit()
        return "error", 0
    human_sleep(3, 5)

    # comments load lazily: wheel inside the note, then expand reply threads by clicking
    thread_clicks = 0
    for _round in range(args.comment_rounds):
        scroll_feed(session, 2, x=760, y=460)
        if thread_clicks < args.expand_replies:
            left = session.eval("document.querySelectorAll('.parent-comment .show-more').length")
            if isinstance(left, int) and left > 0:
                try:
                    session.click(selector=".parent-comment .show-more", mode="mouse")
                    thread_clicks += 1
                    human_sleep(1.6, 3)
                except Exception:  # noqa: BLE001 - element may vanish after the last expand
                    pass
    set_state(run, "expanding_comments", f"笔记 {note_id}：滚动 {args.comment_rounds} 轮、"
                                        f"展开 {thread_clicks} 条回复串", noteId=note_id)
    data = eval_json(session, NOTE_JS)
    if wall_kind(data) == "blocked":
        save_page(session, run, f"blocked-{note_id}")
        set_state(run, "blocked", f"笔记页出现验证提示，停在 {note_id}", noteId=note_id,
                  verificationType="captcha")
        return "blocked", 0
    note = data.get("note") or {}
    desc = note.get("desc") or ""
    title = note.get("title") or ""
    if not desc.strip() and not title.strip():
        evidence = save_page(session, run, f"empty-{note_id}", screenshot=False)
        record_source(conn, run_key, "note", data.get("url") or note_url, evidence,
                      keyword=keyword, note_id=note_id, cards_kept=0)
        # 标题和正文都空 = 打不开（多半是卡片上的 xsec_token 过期，或笔记已删），别再排队
        conn.execute("UPDATE cards SET open_fail_count = open_fail_count + 1 WHERE id = ?", (note_id,))
        conn.commit()
        seen_ids.add(note_id)
        skipped_empty.append({"note_id": note_id, "keyword": keyword, "url": note_url,
                              "evidence": evidence.get("html_path")})
        dump(run / "skipped-empty.json", skipped_empty)
        set_state(run, "reading_note", f"笔记 {note_id} 正文与标题皆空（可能已删除或 token 过期），跳过",
                  noteId=note_id)
        return "empty", 0

    ms = note.get("time")
    published = (datetime.fromtimestamp(ms / 1000, SHANGHAI).strftime("%Y-%m-%d %H:%M")
                 if isinstance(ms, (int, float)) and ms > 10**11 else "")
    comments: list[dict] = []
    position = 0
    shells = 0
    for thread in data.get("threads", []):
        for item in thread.get("items", []):
            position += 1
            time_text = item.get("timeText") or ""
            location = item.get("location") or ""
            # the page renders "03-29广东" inside .date; location is already its own field
            if location and time_text.endswith(location):
                time_text = time_text[: -len(location)]
            text = strip_metadata_lines(
                (item.get("text") or item.get("raw") or "").strip(),
                author=item.get("author") or "",
                like_text=item.get("likeText") or "")
            if not text:
                shells += 1     # 只剩外壳：作者名 + 日期 + 赞 + 回复，没有正文
                continue
            comments.append({"position": position, "thread": thread.get("thread", 0),
                             "is_sub": 1 if item.get("isSub") else 0,
                             "author": item.get("author") or "",
                             "text": text,
                             "time_text": time_text,
                             "location": location,
                             "like_text": item.get("likeText") or "",
                             "raw_block": item.get("raw") or ""})
    signals = extract_signals(f"{title}\n{desc}\n" +
                              "\n".join(c["text"] for c in comments[:40]))
    note_evidence = save_page(session, run, f"note-{note_id}")
    src_id = record_source(conn, run_key, "note", data.get("url") or note_url, note_evidence,
                           keyword=keyword, note_id=note_id,
                           cards_seen=data.get("dom_comment_count"), cards_kept=len(comments))
    collected_at = datetime.now(SHANGHAI).isoformat()
    md_name = f"{city or '未标注'}-{note_id}-{slugify(title or desc)}.md"
    set_state(run, "reading_comments",
              f"笔记 {note_id}：正文 {len(desc)} 字，评论区取到 {len(comments)} 条"
              f"（页面显示 {note.get('comments_hint') or '?'} 条）"
              + (f"，跳过 {shells} 条只剩外壳的" if shells else ""),
              noteId=note_id, bodyChars=len(desc), commentsSaved=len(comments),
              shellComments=shells)
    conn.execute(
        "INSERT OR REPLACE INTO notes (id, run_key, source_id, keyword, city, url, xsec_token,"
        " note_type, title, desc_text, author, author_id, published_at, time_ms, liked_count,"
        " collected_count, comment_count, share_count, image_urls_json, tag_list_json,"
        " signals_json, body_chars, original_md_path, raw_json, collected_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (note_id, run_key, src_id, keyword, city, note_url, note.get("xsec"),
         note.get("type"), title, desc, note.get("author"), note.get("author_id"),
         published, ms if isinstance(ms, (int, float)) else None,
         to_count(note.get("liked")), to_count(note.get("collected")),
         to_count(note.get("comments_hint")), to_count(note.get("shared")),
         json.dumps(note.get("images") or [], ensure_ascii=False),
         json.dumps(note.get("tags") or [], ensure_ascii=False),
         json.dumps(signals, ensure_ascii=False), len(desc),
         f"原文/{md_name}", json.dumps({"card": {k: v for k, v in card.items() if k != 'card_json'},
                                       "page": {k: v for k, v in data.items()
                                                if k in ('total_text', 'show_more_left',
                                                         'dom_comment_count')}},
                                      ensure_ascii=False),
         collected_at))
    for c in comments:
        conn.execute(
            "INSERT OR IGNORE INTO comments (note_id, source_id, run_key, thread_index,"
            " position, is_sub, author, text, time_text, location, like_text, raw_block,"
            " collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (note_id, src_id, run_key, c["thread"], c["position"], c["is_sub"], c["author"],
             c["text"], c["time_text"], c["location"], c["like_text"], c["raw_block"],
             collected_at))
    conn.commit()
    write_original(conn, note_id, md_name, pass_count=len(comments))
    seen_ids.add(note_id)
    return "saved", len(comments)


def collect(args) -> int:
    run_key = datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S")
    run = XHS_ROOT / "captures" / run_key
    run.mkdir(parents=True, exist_ok=True)
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    keywords = args.keyword or list(DEFAULT_KEYWORDS)
    profile = Path(args.profile) if args.profile else xhs_profile_dir()
    start_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(keywords[0])}&source=web_explore_feed"

    set_state(run, "initializing", f"{len(keywords)} 个关键词 · 单批上限 {args.max_notes} 条笔记",
              keywords=keywords, maxNotes=args.max_notes, port=args.port, profile=str(profile))
    dump(run / "config.json", {"run_key": run_key, "keywords": keywords, "max_notes": args.max_notes,
                              "notes_per_keyword": args.notes_per_keyword, "profile": str(profile),
                              "port": args.port, "started_at": datetime.now(SHANGHAI).isoformat()})
    conn = connect()
    conn.execute("INSERT OR REPLACE INTO runs (run_key, started_at, keywords_json, note_limit, profile)"
                 " VALUES (?,?,?,?,?)",
                 (run_key, datetime.now(SHANGHAI).isoformat(), json.dumps(keywords, ensure_ascii=False),
                  args.max_notes, str(profile)))
    conn.commit()

    set_state(run, "opening_browser", f"连接/启动带调试口的 Edge（端口 {args.port}，profile {profile}）")
    ensure_edge(args.port, profile, start_url)
    session = open_session(args.port)
    notes_saved = comments_saved = 0
    skipped_empty: list[dict] = []
    seen_ids = known_note_ids(conn) if not args.redo else set()
    kw2dir = {}
    for d in sync_directions(conn):
        for kw in d["keywords"]:
            kw2dir.setdefault(kw, d["key"])
    outcome = "partial"
    try:
        for kw_index, keyword in enumerate(keywords, 1):
            if notes_saved >= args.max_notes:
                break
            wait_if_paused(run)
            city = city_of(keyword)
            search_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(keyword)}&source=web_explore_feed"
            set_state(run, "searching", f"[{kw_index}/{len(keywords)}] 关键词「{keyword}」",
                      keyword=keyword, keywordIndex=kw_index, city=city)
            session.navigate(search_url, wait_until="domcontentloaded")
            human_sleep(3.5, 6)
            set_state(run, "scrolling", f"「{keyword}」向下滚动 {args.scrolls} 次", keyword=keyword)
            scroll_feed(session, args.scrolls)
            page = eval_json(session, CARDS_JS)
            wall = wall_kind(page)
            if wall:
                evidence = save_page(session, run, f"wall-{kw_index}-{slugify(keyword, 10)}", True)
                record_source(conn, run_key, "search", page.get("url") or search_url, evidence,
                              keyword=keyword, cards_seen=0, cards_kept=0)
                conn.commit()
                reason = "结果页出现风控/验证提示" if wall == "blocked" else "结果页要求登录（登录态已失效）"
                set_state(run, "blocked", f"{reason}；本批停在「{keyword}」，请在 Edge 窗口里人工处理后续采",
                          keyword=keyword, wall=wall)
                outcome = "blocked"
                return 5 if wall == "blocked" else 3
            cards = page.get("cards", [])
            kept = [c for c in cards
                    if c["id"] not in seen_ids and c.get("type") != "video"
                    and c.get("modelType") != "hot_query" and c.get("xsec")]
            skipped = {
                "video": sum(1 for c in cards if c.get("type") == "video"),
                "hot_query": sum(1 for c in cards if c.get("modelType") == "hot_query"),
                "already_saved": sum(1 for c in cards if c["id"] in seen_ids),
            }
            # 这一页看到的所有卡片都先进广度层，不只是本轮要点开的那几条
            dir_key = kw2dir.get(keyword)
            if dir_key is None:
                conn.execute("INSERT OR IGNORE INTO directions (key, name, city, target, keywords_json, updated_at)"
                             " VALUES ('misc', '未编入方向的关键词', '', 0, '[]', ?)",
                             (datetime.now(SHANGHAI).isoformat(),))
                dir_key = "misc"
            now = datetime.now(SHANGHAI).isoformat()
            for pos, c in enumerate(cards):
                if c.get("modelType") == "hot_query" or not c.get("id"):
                    continue
                upsert_card(conn, run_key, c, keyword=keyword, city=city,
                            direction_key=dir_key, position=pos, seen_at=now)
            evidence = save_page(session, run, f"search-{kw_index}-{slugify(keyword, 12)}")
            src_id = record_source(conn, run_key, "search", page["url"], evidence, keyword=keyword,
                                   cards_seen=len(cards), cards_kept=len(kept))
            dump(run / f"search-{kw_index}.json", {"keyword": keyword, "url": page["url"],
                                                   "cards": [{k: v for k, v in c.items() if k != 'card_json'}
                                                             for c in cards],
                                                   "skipped": skipped, "page_file": evidence.get("html_path")})
            conn.commit()
            set_state(run, "reading_cards", f"「{keyword}」页面卡片 {len(cards)} 张，可采 {len(kept)} 条 "
                                            f"（视频帖 {skipped['video']}、已存 {skipped['already_saved']}）",
                      keyword=keyword, cardsSeen=len(cards), cardsKept=len(kept), skippedVideo=skipped["video"])

            for card in kept[:args.notes_per_keyword]:
                if notes_saved >= args.max_notes:
                    break
                wait_if_paused(run)
                status, saved = detail_note(session, run, conn, run_key, card=card,
                                            keyword=keyword, city=city, args=args,
                                            skipped_empty=skipped_empty, seen_ids=seen_ids)
                if status == "blocked":
                    outcome = "blocked"
                    return 5
                if status != "saved":
                    continue
                comments_saved += saved
                notes_saved += 1
                set_state(run, "saving", f"本批已存 {notes_saved} 条笔记 / {comments_saved} 条评论",
                          notesSaved=notes_saved, commentsSaved=comments_saved)
                human_sleep(args.delay_min, args.delay_max)
        outcome = "complete" if notes_saved else "partial"
        return 0
    except KeyboardInterrupt:
        set_state(run, "partial", "收到中断信号；检查点已在数据库里，可直接续采")
        outcome = "partial"
        return 1
    except Exception as exc:  # noqa: BLE001
        set_state(run, "error", f"{type(exc).__name__}: {exc}")
        outcome = "error"
        raise
    finally:
        conn.execute("UPDATE runs SET finished_at=?, status=?, notes_collected=?, comments_collected=?"
                     " WHERE run_key=?",
                     (datetime.now(SHANGHAI).isoformat(), outcome, notes_saved, comments_saved, run_key))
        conn.commit()
        totals = conn.execute("SELECT COUNT(*) n FROM notes").fetchone()["n"]
        ctotals = conn.execute("SELECT COUNT(*) n FROM comments").fetchone()["n"]
        conn.close()
        set_state(run, outcome, f"本批结束：新增 {notes_saved} 条笔记 / {comments_saved} 条评论；"
                                f"库内累计 {totals} 条笔记 / {ctotals} 条评论",
                  notesSaved=notes_saved, commentsSaved=comments_saved,
                  dbTotals={"notes": totals, "comments": ctotals})
        dump(run / "run-meta.json", {"run_key": run_key, "status": outcome,
                                     "notes_saved": notes_saved, "comments_saved": comments_saved})
        if not args.keep_open:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="小红书广深小产权采集（CDP 驱动真 Edge）")
    ap.add_argument("--keyword", action="append", help="可重复；覆盖默认关键词清单")
    ap.add_argument("--max-notes", type=int, default=30, help="本批最多采集笔记数")
    ap.add_argument("--notes-per-keyword", type=int, default=5)
    ap.add_argument("--scrolls", type=int, default=3, help="结果页滚动次数")
    ap.add_argument("--harvest-scrolls", type=int, default=200,
                    help="广度层：每个关键词最多滚多少轮（每轮 2 个滚轮事件后读一次卡片）。"
                         "实测一轮约 5.7 秒，这个数只是保险丝，真正掐时间的是 --keyword-max-minutes")
    ap.add_argument("--keyword-max-minutes", type=float, default=10.0,
                    help="广度层：一个关键词最多占多少分钟墙钟时间。页面常是 +20/+0 交替，"
                         "只靠「连续 N 轮不涨」判底会让一波挂四五个小时；到点就截断并记 capped")
    ap.add_argument("--max-keywords", type=int, default=8,
                    help="广度层：本波最多跑几个关键词（0=不限，跑完整个清单）")
    ap.add_argument("--skip-hours", type=float, default=24,
                    help="广度层：这么多小时内已经普查过的关键词这一波跳过（0=不跳）")
    ap.add_argument("--comment-rounds", type=int, default=4, help="笔记页评论区滚动轮次")
    ap.add_argument("--expand-replies", type=int, default=2, help="每篇点击「展开 N 条回复」的次数")
    ap.add_argument("--delay-min", type=float, default=8.0)
    ap.add_argument("--delay-max", type=float, default=16.0)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--profile", default=None, help="专用持久 profile；默认用第二档那份已登录的")
    ap.add_argument("--redo", action="store_true", help="已存过的笔记也重采一遍")
    ap.add_argument("--harvest", action="store_true",
                    help="广度层：按方向清单把每个关键词的结果页滚到底，只存卡片不开笔记")
    ap.add_argument("--fill", action="store_true",
                    help="深挖队列：从已存卡片里挑还没入库正文的，补正文与评论")
    ap.add_argument("--direction", action="append",
                    help="限定方向（可重复，按 key / 城市 / 名称，逗号分隔）；默认全部")
    ap.add_argument("--quiet-rounds", type=int, default=6,
                    help="广度层：连续这么多轮没有新增就判定到底（实测关键词上限）")
    ap.add_argument("--fill-per-direction", type=int, default=3,
                    help="深挖队列：每个方向一次补几条")
    ap.add_argument("--fill-order", choices=("fresh", "hot", "old", "random", "listed"), default="fresh",
                    help="补采排队口径：fresh=最近滚到的（token 最可用）、hot=评论/点赞最高的、"
                         "listed=标题像真实挂牌或带价钱的先开（找真实卖家/买家用）")
    ap.add_argument("--render-only", action="store_true",
                    help="不开浏览器，只按数据库现状重刷 原文/ 里的全部 markdown")
    ap.add_argument("--backfill-cards", action="store_true",
                    help="不开浏览器，把历次批次已落盘的搜索页卡片回灌进广度层")
    ap.add_argument("--keep-open", action="store_true", help="采完不关标签页，便于人工核对")
    args = ap.parse_args()
    args.mode = ("render" if args.render_only else "backfill" if args.backfill_cards
                 else "harvest" if args.harvest else "fill" if args.fill else "collect")
    if args.render_only:
        return render_only()
    if args.backfill_cards:
        return backfill_cards()
    if args.harvest:
        return harvest(args)
    if args.fill:
        return fill(args)
    return collect(args)


if __name__ == "__main__":
    sys.exit(main())
