"""量一件事：一个搜索关键词的结果页，人类式滚动到底能翻出多少条不重复笔记。

这个数字决定"每方向 500 条 / 总数 10000 条"要开多少个方向、要跑多久。
只读页面渲染出来的卡片，不调接口；出现风控或登录墙就停下并留证据。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp_browser import (SHANGHAI, XHS_ROOT, ensure_edge, eval_json, human_sleep,
                         open_session, save_page, set_state, wall_kind, xhs_profile_dir)
from collect_xiaoqichan import CARDS_JS  # noqa: E402  复用采集器里那段读卡片的 JS

PORT = 9223  # 单独一个口，绝不抢采集器那台 9222


def probe(keyword: str, scrolls: int = 70, quiet_rounds: int = 6) -> dict:
    run_key = datetime.now(SHANGHAI).strftime("depth-%Y%m%d-%H%M%S")
    run = XHS_ROOT / "captures" / run_key
    run.mkdir(parents=True, exist_ok=True)
    start = f"https://www.xiaohongshu.com/search_result?keyword={keyword}"
    ensure_edge(PORT, xhs_profile_dir(), start)
    session = open_session(PORT)

    seen: dict[str, dict] = {}
    trace = []
    quiet = 0
    wall = ""
    try:
        session.navigate(start, wait_until="domcontentloaded")
        human_sleep(3.5, 6)
        for i in range(1, scrolls + 1):
            page = eval_json(session, CARDS_JS)
            wall = wall_kind(page) or ""
            if wall:
                save_page(session, run, f"wall-{i}", screenshot=True)
                set_state(run, "blocked", f"第 {i} 次滚动后出现 {'风控/验证' if wall=='blocked' else '登录'} 墙",
                          keyword=keyword, scroll=i, cardsTotal=len(seen))
                break
            cards = page.get("cards", [])
            before = len(seen)
            for c in cards:
                if c.get("modelType") == "hot_query":
                    continue
                seen.setdefault(c["id"], c)
            grew = len(seen) - before
            quiet = quiet + 1 if grew == 0 else 0
            trace.append({"scroll": i, "cardsInPage": len(cards), "unique": len(seen),
                          "new": grew, "video": sum(1 for c in cards if c.get("type") == "video"),
                          "quietStreak": quiet})
            set_state(run, "scrolling", f"第 {i} 次滚动：本页 {len(cards)} 张，累计去重 {len(seen)} 条（+{grew}）",
                      keyword=keyword, unique=len(seen), scroll=i)
            if quiet >= quiet_rounds:
                set_state(run, "complete", f"连续 {quiet} 次没有新增，判定到底：去重 {len(seen)} 条",
                          keyword=keyword, unique=len(seen))
                break
            for _ in range(2):  # 每次两个滚轮事件，和采集器一致的节奏
                session.scroll(delta_y=int(1400), x=660, y=420)
                human_sleep(1.4, 2.4)
        save_page(session, run, "final")
    finally:
        videos = sum(1 for c in seen.values() if c.get("type") == "video")
        result = {"keyword": keyword, "run_key": run_key, "wall": wall or None,
                  "unique_cards": len(seen), "video_cards": videos,
                  "text_cards": len(seen) - videos, "scrolls_used": len(trace),
                  "trace": trace, "probed_at": datetime.now(SHANGHAI).isoformat()}
        (run / "depth.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        print(f"关键词「{keyword}」：去重 {len(seen)} 张（图文 {result['text_cards']}、视频 {videos}），"
              f"用了 {len(trace)} 次滚动，墙={result['wall']}")
        print(f"证据 -> {run / 'depth.json'}")
        return result


if __name__ == "__main__":
    kw = sys.argv[1] if len(sys.argv) > 1 else "广州小产权"
    probe(kw)
