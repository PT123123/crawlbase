"""Second-stage CDP probe: real card fields and the note page's comment DOM.

Reuses the tier2 persistent profile (already holds the Xiaohongshu login) and drives the
same Edge over the debug port. Dumps two card JSON samples, then navigates to a note page
and records __INITIAL_STATE__.note shape plus every comment-selector hit with its text, so
the collector's extraction is written against observed structure.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from probe_cdp import dump, ensure_edge, note_log  # noqa: E402
from tier2_real_browser_cdp.real_browser import launcher  # noqa: E402
from tier2_real_browser_cdp.real_browser.sessions import CdpSession  # noqa: E402

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

#: search cards as the site ships them (Vue refs unwrapped)
CARDS_JS = r"""
(() => {
  const unwrap = (v) => (v && typeof v === 'object' && '_rawValue' in v ? v._rawValue : v);
  const s = unwrap(window.__INITIAL_STATE__) || {};
  const feeds = unwrap((s.search || {}).feeds) || [];
  const out = [];
  for (const f of (Array.isArray(feeds) ? feeds : [])) {
    const u = unwrap(f);
    if (!u || typeof u !== 'object') continue;
    const card = unwrap(u.noteCard || u.note_card || u) || {};
    const id = u.id || u.modelId || card.id || card.noteId;
    if (!id) continue;
    out.push({
      raw: JSON.parse(JSON.stringify(u, (k, v) => (v && v._rawValue !== undefined ? v._rawValue : v))),
      id: String(id), indexType: u.indexType || card.type || '', modelType: u.modelType || '',
    });
  }
  return JSON.stringify({url: location.href, count: out.length, cards: out});
})()
"""

#: everything the note page exposes: state shape + rendered comment text
NOTE_JS = r"""
(() => {
  const unwrap = (v) => {
    if (v && typeof v === 'object' && '_rawValue' in v) return v._rawValue;
    if (v && typeof v === 'object' && '__v_isRef' in v) return v.value;
    return v;
  };
  const shape = (v, depth) => {
    v = unwrap(v);
    if (v === null || v === undefined) return String(v);
    if (Array.isArray(v)) return `array(${v.length})`;
    if (depth > 0 && typeof v === 'object') {
      const o = {};
      for (const k of Object.keys(v).slice(0, 40)) { try { o[k] = shape(v[k], depth - 1); } catch (e) {} }
      return o;
    }
    return typeof v;
  };
  const s = unwrap(window.__INITIAL_STATE__) || {};
  const noteStore = unwrap(s.note) || {};
  const map = unwrap(noteStore.noteDetailMap) || {};
  const firstKey = Object.keys(map)[0] || '';
  const detail = unwrap(firstKey ? map[firstKey] : null) || {};
  const note = unwrap(detail.note) || detail || {};
  const comments = unwrap(detail.comments) || unwrap(noteStore.comments) || [];

  const sel = ['.comments-container', '.comment-item', '.parent-comment', '.comment .note-content',
               '.comment-input', '.total', '.show-more', '.reply', '.sub-comment', '.note-scroller',
               '#noteContainer', '.note-content', '.desc', '.date', '.ip-location', '.tag',
               '.like-wrapper', '.collect-wrapper', '.author-wrapper', '.username', '.title'];
  const hits = {};
  for (const x of sel) { try { hits[x] = document.querySelectorAll(x).length; } catch (e) { hits[x] = -1; } }

  const read = (root) => Array.from(root.querySelectorAll('.comment-item')).slice(0, 30).map(el => {
    const q = (s) => { const e = el.querySelector(s); return e ? e.innerText.trim() : ''; };
    const subs = Array.from(el.querySelectorAll('.note-comment')).slice(1)
      .map(x => (x.innerText || '').trim().slice(0, 300));
    return {author: q('.author .name, .name'), text: q('.note-content .content, .content'),
            timeText: q('.date, .info .date'), location: q('.location, [class*="location"]'),
            likeText: q('.like .count, .like-wrapper .count'), subCount: subs.length, subs,
            outerClasses: el.className, sample: (el.innerText || '').slice(0, 400)};
  });
  const commentHost = document.querySelector('.comments-container') || document;
  return JSON.stringify({
    url: location.href, title: document.title || '', hits,
    detail_map_keys: Object.keys(map), first_key: firstKey,
    note: JSON.parse(JSON.stringify(note, (k, v) => (v && v._rawValue !== undefined ? v._rawValue : v))),
    note_shape: shape(note, 4),
    comments_len: Array.isArray(comments) ? comments.length : String(typeof comments),
    comments_sample: Array.isArray(comments) ? JSON.parse(JSON.stringify(comments.slice(0, 4),
        (k, v) => (v && v._rawValue !== undefined ? v._rawValue : v))) : null,
    dom_comments: read(commentHost),
    page_text: (document.querySelector('#noteContainer') || document.body).innerText.slice(0, 4000),
  });
})()
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--profile", default=None, help="留空则用第二档的专用持久 profile")
    ap.add_argument("--keyword", default="广州小产权")
    ap.add_argument("--out", default=str(Path.cwd() / "小产权" / "probe"))
    args = ap.parse_args()

    profile = Path(args.profile) if args.profile else launcher.resolve_profile_dir("edge", "persistent")[0]
    run = Path(args.out) / ("notes-" + datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S"))
    run.mkdir(parents=True, exist_ok=True)
    search_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(args.keyword)}&source=web_explore_feed"

    info = ensure_edge(args.port, profile, search_url, search_url)
    note_log(run, f"edge: {json.dumps({k: info.get(k) for k in ('reused', 'pid', 'profile')}, ensure_ascii=False)}")
    session = CdpSession(port=args.port, timeout=45).open(create=True)
    result = {"run": str(run), "profile": str(profile), "edge": info}
    try:
        session.navigate(search_url, wait_until="domcontentloaded")
        time.sleep(random.uniform(4, 6))
        cards = json.loads(session.eval(CARDS_JS))
        (run / "search-cards.json").write_text(json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8")
        (run / "search.html").write_text(session.content(), encoding="utf-8")
        result["search"] = {"url": cards["url"], "card_count": cards["count"]}
        note_log(run, f"cards={cards['count']}")

        # 视频帖跳过：indexType/modelType 或 card.type 标 video
        normal = [c for c in cards["cards"] if "video" not in str(c.get("indexType", "")).lower()
                  and "video" not in str(c.get("modelType", "")).lower()]
        picked = []
        for c in normal[:3]:
            raw = c["raw"]
            card = raw.get("noteCard") or raw
            xsec = card.get("xsecToken") or raw.get("xsecToken") or ""
            nid = card.get("noteId") or card.get("id") or c["id"]
            if not xsec:
                continue
            picked.append({"id": str(nid), "xsec": xsec,
                           "type": card.get("type"), "title": card.get("displayTitle") or ""})
        result["picked"] = picked
        result["card_keys_sample"] = sorted({k for c in normal[:5] for k in (c["raw"].get("noteCard") or c["raw"]).keys()})
        if picked:
            url = f"https://www.xiaohongshu.com/explore/{picked[0]['id']}?xsec_token={quote(picked[0]['xsec'])}&xsec_source=pc_search"
            session.navigate(url, wait_until="domcontentloaded")
            time.sleep(random.uniform(4, 6))
            for _ in range(3):
                session.scroll(delta_y=900, x=700, y=400)
                time.sleep(random.uniform(1.4, 2.6))
            note = json.loads(session.eval(NOTE_JS))
            (run / "note-detail.json").write_text(json.dumps(note, ensure_ascii=False, indent=2), encoding="utf-8")
            (run / "note.html").write_text(session.content(), encoding="utf-8")
            (run / "note.png").write_bytes(session.screenshot())
            result["note"] = {"url": note["url"], "hits": {k: v for k, v in note["hits"].items() if v},
                              "comment_dom": len(note["dom_comments"]),
                              "comment_state": note["comments_len"],
                              "note_keys": sorted(note.get("note_shape", {}).keys())[:40]}
            note_log(run, f"note url={note['url'][:70]} state_comments={note['comments_len']} dom_comments={len(note['dom_comments'])}")
        dump(run / "stage2-summary.json", result)
        (run / "stage2-readable.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
