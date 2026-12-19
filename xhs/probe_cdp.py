"""Probe Xiaohongshu's real logged-in DOM through CDP, so the collector parses evidence.

No official API is touched: this spawns a real Edge with --remote-debugging-port and a
dedicated persistent profile, then drives it over CDP (Page.navigate / Runtime.evaluate /
Input.dispatchMouseEvent). Login is judged only by search results actually rendering —
the web_session cookie exists for anonymous visitors too, so it proves nothing.

Outputs HTML, screenshots, selector hit counts and __INITIAL_STATE__ shape into
housing/小产权/probe/<时间>/.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))
from common.browsers import find_browser  # noqa: E402
from tier2_real_browser_cdp.real_browser import launcher  # noqa: E402
from tier2_real_browser_cdp.real_browser.sessions import CdpSession  # noqa: E402

HOUSING = Path(os.environ.get("HOUSING_ROOT") or (CRAWLBASE.parent / "housing")).resolve()
PROBE_ROOT = HOUSING / "小产权" / "probe"
DEFAULT_PROFILE = HOUSING / ".local" / "xhs-profile"

#: candidate selectors for cards / detail / comments; hit counts are the evidence we want
COUNT_JS = r"""
(() => {
  const sel = [
    'section.note-item', '.note-item', '.feeds-container', '#exploreFeeds',
    'a[href*="/search_result/"]', 'a[href*="/explore/"]', 'a.cover', '.card-container',
    '.footer', '.title', '.author-wrapper', '.author .name', '.like-wrapper', '.count',
    '#noteContainer', '.note-scroller', '.note-content', '.header .title', '#detailDesc',
    '.desc', '.tag', '.date', '.ip-location', '.operate', '.like-wrapper .like',
    '.comments-container', '.comment-item', '.note-comment', '.parent-comment',
    '.comment .note-content', '.show-more', '.total', '.reply-container', '.sub-comment',
    '.comment-input', '.login-container', '.qrcode-img', '.reds-mask', '#login-modal',
  ];
  const hits = {};
  for (const s of sel) { try { hits[s] = document.querySelectorAll(s).length; } catch (e) { hits[s] = -1; } }
  const cards = Array.from(document.querySelectorAll('a[href*="/search_result/"], a[href*="/explore/"]')).slice(0, 12)
    .map(a => ({href: a.href, text: (a.innerText || '').slice(0, 160),
               cls: a.className, rect: (() => { const r = a.getBoundingClientRect();
               return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; })()}));
  return JSON.stringify({url: location.href, title: document.title || '',
                         bodyText: (document.body && document.body.innerText || '').slice(0, 3000),
                         loginWall: !!document.querySelector('.login-container, #login-modal'),
                         hits, cards});
})()
"""

#: shape of window.__INITIAL_STATE__ plus any note-like leaves (field names drift, shapes rarely do)
STATE_JS = r"""
(() => {
  const shape = (v, depth) => {
    if (v === null) return 'null';
    if (Array.isArray(v)) return `array(${v.length})`;
    if (depth > 0 && v && typeof v === 'object') {
      const o = {};
      for (const k of Object.keys(v).slice(0, 30)) { try { o[k] = shape(v[k], depth - 1); } catch (e) {} }
      return o;
    }
    return typeof v;
  };
  let s;
  try { s = window.__INITIAL_STATE__; } catch (e) { return JSON.stringify({error: String(e)}); }
  if (!s) return JSON.stringify({present: false});
  const keys = Object.keys(s);
  const clean = {};
  for (const k of keys) clean[k] = shape(s[k], 2);
  const leaves = [];
  const seen = new Set();
  const walk = (v, path, depth) => {
    if (!v || depth > 10 || leaves.length > 40) return;
    if (Array.isArray(v)) { v.forEach((x, i) => walk(x, `${path}[${i}]`, depth + 1)); return; }
    if (typeof v !== 'object' || seen.has(v)) return;
    seen.add(v);
    const idish = v.id || v.noteId;
    const titleish = v.displayTitle || v.title || (v.noteCard && v.noteCard.displayTitle);
    if (typeof idish === 'string' && typeof titleish === 'string') {
      leaves.push({path, keys: Object.keys(v), sample: shape(v, 3)});
    }
    for (const k of Object.keys(v)) { try { walk(v[k], `${path}.${k}`, depth + 1); } catch (e) {} }
  };
  try { walk(s, '__INITIAL_STATE__', 0); } catch (e) {}
  return JSON.stringify({present: true, keys, shape: clean, note_leaves: leaves});
})()
"""


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def note_log(run: Path, message: str) -> None:
    with (run / "probe.log").open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(SHANGHAI).isoformat()} {message}\n")


def page_evidence(session: CdpSession, run: Path, tag: str) -> dict:
    info = json.loads(session.eval(COUNT_JS))
    state = json.loads(session.eval(STATE_JS))
    (run / f"{tag}.html").write_text(session.content(), encoding="utf-8")
    try:
        (run / f"{tag}.png").write_bytes(session.screenshot())
    except Exception as exc:  # noqa: BLE001 - screenshot is corroborating evidence only
        info[f"{tag}_screenshot_error"] = str(exc)
    info["initial_state"] = state
    dump(run / f"{tag}.json", info)
    note_log(run, f"{tag}: url={info['url']} cards={len(info['cards'])} "
                  f"loginWall={info['loginWall']} state_present={state.get('present')}")
    return info


def ensure_edge(port: int, profile: Path, url: str, start_url: str) -> dict:
    """Reuse a debug browser already on the port; otherwise spawn real Edge with CDP open."""
    if launcher.port_in_use(port):
        return {"reused": True, "port": port}
    name, exe = find_browser("edge")
    profile.mkdir(parents=True, exist_ok=True)
    args = launcher.build_args(port=port, user_data_dir=profile, url=start_url)
    proc = subprocess.Popen([str(exe), *args], creationflags=0x00000008 | 0x00000200,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, close_fds=True)
    if not launcher.wait_for_port(port, timeout=40):
        raise RuntimeError(f"Edge 起来了（pid {proc.pid}）但调试端口 {port} 没开")
    return {"reused": False, "pid": proc.pid, "browser": name, "exe": str(exe),
            "port": port, "profile": str(profile), "args": args}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE))
    ap.add_argument("--out", default=str(PROBE_ROOT))
    ap.add_argument("--keyword", default="广州小产权")
    ap.add_argument("--wait-login", type=int, default=600,
                    help="seconds to keep polling the search page for real cards while a human scans the QR")
    ap.add_argument("--open-note", action="store_true", default=True,
                    help="click the first card and dump detail + comment DOM")
    args = ap.parse_args()

    run = Path(args.out) / datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S")
    run.mkdir(parents=True, exist_ok=True)
    search_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(args.keyword)}&source=web_explore_feed"
    summary = {"run": str(run), "keyword": args.keyword, "search_url": search_url}
    summary["edge"] = ensure_edge(args.port, Path(args.profile), search_url,
                                  "https://www.xiaohongshu.com/explore")
    session = CdpSession(port=args.port, timeout=45).open(create=True)
    try:
        session.navigate(search_url, wait_until="domcontentloaded")
        time.sleep(random.uniform(3, 5))
        info = page_evidence(session, run, "search-0")
        summary["first_probe"] = {"cards": len(info["cards"]), "login_wall": info["loginWall"]}

        deadline = time.monotonic() + args.wait_login
        waited = 0
        while not info["cards"] and time.monotonic() < deadline:
            waited = round(deadline - time.monotonic(), 0)
            note_log(run, f"still no cards; waiting for human login ({int(waited)}s left)")
            time.sleep(8)
            try:
                session.navigate(search_url, wait_until="domcontentloaded")
            except Exception:  # noqa: BLE001 - navigation can blip while the page reloads itself
                pass
            time.sleep(3)
            info = page_evidence(session, run, f"search-login-poll-{int((args.wait_login - waited) / 8)}")
        summary["cards_after_login_wait"] = len(info["cards"])
        if not info["cards"]:
            summary["outcome"] = "NO_CARDS"
            dump(run / "probe-summary.json", summary)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 1

        # human-like feed scroll: synthetic wheel events, not window.scrollTo
        for _ in range(3):
            session.scroll(delta_y=random.randint(1200, 1700), x=640, y=420)
            time.sleep(random.uniform(1.5, 3))
        summary["search_after_scroll"] = page_evidence(session, run, "search-scrolled")

        if args.open_note:
            target = next((c for c in summary["search_after_scroll"]["cards"]
                           if c["rect"]["w"] > 60 and c["rect"]["x"] > 0), None)
            if target:
                session.click(x=target["rect"]["x"] + target["rect"]["w"] // 2,
                              y=target["rect"]["y"] + 40, mode="mouse")
                time.sleep(random.uniform(3, 5))
                for _ in range(3):
                    session.scroll(delta_y=800, x=700, y=400)
                    time.sleep(random.uniform(1.2, 2.2))
                summary["note_detail"] = page_evidence(session, run, "note-detail")
        summary["outcome"] = "OK"
        dump(run / "probe-summary.json", summary)
        print(json.dumps({"outcome": summary["outcome"], "run": str(run),
                          "cards": summary["search_after_scroll"]["cards"][:3],
                          "search_hits": {k: v for k, v in summary["search_after_scroll"]["hits"].items() if v},
                          "state_keys": info["initial_state"].get("keys"),
                          "note_hits": {k: v for k, v in (summary.get("note_detail") or {}).get("hits", {}).items() if v},
                          "note_leaves": [l["path"] for l in info["initial_state"].get("note_leaves", [])][:12]},
                         ensure_ascii=False, indent=2))
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
