"""Probe the real Xiaohongshu web DOM so the collector parses evidence, not guesses.

Launches a visible Edge through crawlbase tier3 (patchright) with a dedicated persistent
profile, then dumps __INITIAL_STATE__ shape, search-card and comment DOM candidates,
page HTML and screenshots into the housing 小产权/probe folder.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))
from tier3_stealth_browser.stealth.engines import make_session  # noqa: E402

DEFAULT_PROFILE = Path(os.environ.get("HOUSING_ROOT") or CRAWLBASE.parent / "housing")
DEFAULT_OUT = DEFAULT_PROFILE / "小产权" / "probe"

#: structural fingerprint of window.__INITIAL_STATE__: keys + types, two levels deep
STATE_SHAPE_JS = r"""
(() => {
  const shape = (v, depth) => {
    if (v === null) return 'null';
    if (Array.isArray(v)) return `array(${v.length})`;
    if (depth > 0 && v && typeof v === 'object') {
      const out = {};
      for (const k of Object.keys(v).slice(0, 40)) out[k] = shape(v[k], depth - 1);
      return out;
    }
    return typeof v;
  };
  const s = window.__INITIAL_STATE__;
  if (!s) return JSON.stringify({present: false});
  const clean = {};
  for (const k of Object.keys(s)) {
    if (k === 'toJSON') continue;              // Vue ref marker
    clean[k] = shape(s[k], 2);
  }
  return JSON.stringify({present: true, keys: Object.keys(s), shape: clean});
})()
"""

#: every selector that could carry a note card / comment, with its hit count
COUNT_JS = r"""
(() => {
  const selectors = [
    'section.note-item', '.note-item', 'a[href*="/search_result/"]', 'a[href*="/explore/"]',
    '.feeds-container', '#exploreFeeds', '.card-bottom-wrapper', '.title', '.author',
    '.interact-info', '.like-wrapper', '.collect-wrapper', '.comment-wrapper',
    '.comments-container', '.comment-item', '.note-comment', '.parent-comment',
    '.comment-note', '.reply', '.total', '.show-more', '#noteContainer', '.note-content',
    '.desc', '.login-container', '.qrcode-img', '.agree-container',
  ];
  const hits = {};
  for (const sel of selectors) {
    try { hits[sel] = document.querySelectorAll(sel).length; } catch (e) { hits[sel] = -1; }
  }
  return JSON.stringify({url: location.href, title: document.title || '', hits});
})()
"""


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def page_evidence(session, run: Path, tag: str) -> dict:
    info = json.loads(session.eval(COUNT_JS))
    shape = json.loads(session.eval(STATE_SHAPE_JS))
    html = session.content()
    (run / f"{tag}.html").write_text(html, encoding="utf-8")
    try:
        (run / f"{tag}.png").write_bytes(session.screenshot(full_page=False))
    except Exception as exc:  # noqa: BLE001 - screenshot is evidence, never fatal
        info[f"{tag}_screenshot_error"] = str(exc)
    info["initial_state"] = shape
    info["html_bytes"] = len(html.encode("utf-8"))
    dump(run / f"{tag}.json", info)
    return info


def login_state(session) -> dict:
    cookies = session.get_cookies(urls=["https://www.xiaohongshu.com"], include_values=False)
    names = sorted({c.get("name", "") for c in cookies})
    return {"cookie_names": names, "logged_in": "web_session" in names}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE / ".local" / "xhs-profile"))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--keyword", default="广州小产权")
    ap.add_argument("--wait-login", type=int, default=0,
                    help="seconds to wait for a human QR login before probing search")
    ap.add_argument("--engine", default="patchright")
    args = ap.parse_args()

    run = Path(args.out) / datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S")
    run.mkdir(parents=True, exist_ok=True)
    session = make_session(args.engine, timeout=40)
    summary = {"started_at": datetime.now(SHANGHAI).isoformat(), "run": str(run)}
    try:
        session.launch(headless=False, browser_prefer="edge", user_data_dir=args.profile)
        summary["launch"] = getattr(session, "launch_info", {})

        session.navigate("https://www.xiaohongshu.com/explore", wait_until="domcontentloaded")
        time.sleep(4)
        summary["explore_login"] = login_state(session)
        summary["explore"] = page_evidence(session, run, "explore")

        if args.wait_login and not summary["explore_login"]["logged_in"]:
            waited = session.wait_for_human(
                timeout_s=args.wait_login, poll_s=3,
                until_expression="document.cookie.includes('web_session')")
            summary["login_wait"] = waited
            summary["explore_after_login"] = page_evidence(session, run, "explore-after-login")

        search_url = f"https://www.xiaohongshu.com/search_result?keyword={quote(args.keyword)}&source=web_explore_feed"
        session.navigate(search_url, wait_until="domcontentloaded")
        time.sleep(5)
        for _ in range(3):                       # infinite scroll feeds more cards
            session.scroll(delta_y=1400)
            time.sleep(2.5)
        summary["search"] = page_evidence(session, run, "search")

        # first reachable note detail page: comment DOM evidence
        links = json.loads(session.eval(r"""(() => JSON.stringify(
            Array.from(document.querySelectorAll('a[href*="/search_result/"], a[href*="/item/"]'))
              .map(a => a.href).filter(Boolean).slice(0, 5)))()"""))
        summary["candidate_note_links"] = links
        if links:
            session.navigate(links[0], wait_until="domcontentloaded")
            time.sleep(5)
            for _ in range(2):
                session.scroll(delta_y=900)
                time.sleep(2)
            summary["note"] = page_evidence(session, run, "note-detail")
        dump(run / "probe-summary.json", summary)
        print(json.dumps({k: v for k, v in summary.items() if k != "explore"} |
                         {"explore_login": summary["explore_login"],
                          "search_hits": summary["search"]["hits"],
                          "search_state_keys": summary["search"]["initial_state"].get("keys")},
                         ensure_ascii=False, indent=2))
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
