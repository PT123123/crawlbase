"""批量扫描小红书搜索结果卡片（不打开正文），用于千篇级选型样本。

复用 crawlbase 第 2 档真实浏览器 + 已登录的持久 profile，按关键词打开搜索页并
人工式滚动，从页面 __INITIAL_STATE__ 读取卡片元数据。命中风控/登录墙立即停止。

输出：SQLite 表 search_cards + cards.jsonl + 汇总 JSON（stdout）。
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))
if str(CRAWLBASE / "xhs") not in sys.path:
    sys.path.insert(0, str(CRAWLBASE / "xhs"))

from xhs.cdp_browser import ensure_edge, eval_json, open_session, wall_kind  # noqa: E402

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
EXTRACT = (CRAWLBASE / "xiaohongshu" / "extract.js").read_text(encoding="utf-8")
WAIT_READY = (CRAWLBASE / "xiaohongshu" / "wait_ready.js").read_text(encoding="utf-8")

DEFAULT_KEYWORDS = [
    # ESP32 / HID 路线
    "ESP32 控制手机", "ESP32-S3 控制手机", "ESP32 模拟键鼠", "ESP32 手机自动化",
    "ESP32 安卓 自动化", "ESP32 iPhone Agent", "单片机 控制手机", "单片机 模拟鼠标",
    "USB HID 安卓", "ESP32 触摸屏 平板", "ESP32 自动点击", "ESP32 蓝牙 鼠标",
    # 安卓 Agent / 软件路线
    "手机自动化 免root", "安卓 自动点击 硬件", "手机自动点击器 硬件",
    "AI Agent 控制手机", "手机 Agent 开源", "安卓 Agent", "Open-AutoGLM", "Operit",
    "手机自动化 脚本", "adb 控制手机", "adb 自动化 手机", "Shizuku adb",
    "手机 远程控制 adb", "无障碍 自动点击", "手机 RPA", "手机 自动签到",
    # 低成本主机 / 旧手机 / 开发板
    "旧手机 服务器", "旧手机 控制手机", "树莓派 控制手机", "香橙派 zero",
    "Radxa Zero", "Luckfox Pico", "电视盒子 armbian", "云手机 挂机",
    # 群控 / 成品
    "手机 群控", "手机群控 盒子", "低成本 自动化 手机", "手机 挂机 盒子",
    "AI 操作手机", "手机 主板 控制", "手机 自动化 测试",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_cards (
  id TEXT PRIMARY KEY,
  title TEXT,
  author TEXT,
  likes TEXT,
  comments TEXT,
  media_type TEXT,
  publish_tag TEXT,
  url TEXT,
  keywords TEXT,
  first_seen TEXT,
  last_seen TEXT,
  seen_count INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_cards_keyword ON search_cards(keywords);
"""


def now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat()


def read_cards(session, seen: list[str]) -> dict:
    options = {"mode": "cards", "before": seen, "path": "/search_result",
               "search": True, "timeout_ms": 6000}
    expr = WAIT_READY.replace("__EXTRACT__", EXTRACT).replace(
        "__OPTIONS__", json.dumps(options, ensure_ascii=True))
    return eval_json(session, expr)


def human(low: float, high: float) -> None:
    time.sleep(random.uniform(low, high))


def save(db: sqlite3.Connection, cards: list[dict], keyword: str) -> None:
    ts = now_iso()
    db.executemany(
        """INSERT INTO search_cards(id,title,author,likes,comments,media_type,publish_tag,url,keywords,first_seen,last_seen,seen_count)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,1)
           ON CONFLICT(id) DO UPDATE SET
             last_seen=excluded.last_seen,
             seen_count=search_cards.seen_count+1,
             keywords=search_cards.keywords||','||excluded.keywords""",
        [(c["id"], c.get("title", ""), c.get("author", ""), str(c.get("likes", "")),
          str(c.get("comments", "")), c.get("media_type", ""), c.get("publish_tag", ""),
          c.get("url", ""), keyword, ts, ts) for c in cards])
    db.commit()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(Path(__file__).with_name("data") / "xiaohongshu.sqlite3"))
    ap.add_argument("--target", type=int, default=1100)
    ap.add_argument("--max-scrolls", type=int, default=10, help="每个关键词最多滚动次数")
    ap.add_argument("--keywords", nargs="*", default=None)
    ap.add_argument("--out", default=str(Path(__file__).with_name("cards.jsonl")))
    ap.add_argument("--port", type=int, default=9222)
    args = ap.parse_args()

    keywords = args.keywords or DEFAULT_KEYWORDS
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path)
    db.executescript(SCHEMA)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    ensure_edge(port=args.port)
    session = open_session(port=args.port)

    seen: set[str] = {row[0] for row in db.execute("select id from search_cards")}
    summary = {"started_at": now_iso(), "keywords": [], "stopped": "", "total": len(seen)}
    try:
        for kw in keywords:
            if len(seen) >= args.target:
                summary["stopped"] = "target"
                break
            url = ("https://www.xiaohongshu.com/search_result?keyword="
                   + quote(kw, safe="") + "&source=web_explore_feed")
            print(f"[{len(seen)}] 搜索：{kw}", file=sys.stderr, flush=True)
            session.navigate(url, wait_until="domcontentloaded")
            human(3.2, 5.0)
            data = read_cards(session, list(seen))
            if data.get("blocked"):
                summary["stopped"] = "blocked"
                print("出现验证/访问限制，停止", file=sys.stderr, flush=True)
                break
            if data.get("login"):
                summary["stopped"] = "login"
                print("登录墙可见，停止", file=sys.stderr, flush=True)
                break
            kind = wall_kind(data)
            if kind in ("blocked", "login"):
                summary["stopped"] = kind
                break

            kw_new = 0
            empty = 0
            for scroll in range(args.max_scrolls + 1):
                fresh = [c for c in data.get("cards", []) if c.get("id") not in seen]
                for c in fresh:
                    seen.add(c["id"])
                if fresh:
                    save(db, fresh, kw)
                    with out.open("a", encoding="utf-8") as fh:
                        for c in fresh:
                            fh.write(json.dumps({**c, "keyword": kw}, ensure_ascii=False) + "\n")
                    kw_new += len(fresh)
                    empty = 0
                else:
                    empty += 1
                if len(seen) >= args.target or scroll == args.max_scrolls or empty >= 2:
                    break
                session.scroll(delta_y=random.randint(1000, 1400))
                human(3.2, 5.0)
                data = read_cards(session, list(seen))
                if data.get("blocked") or data.get("login"):
                    summary["stopped"] = "blocked" if data.get("blocked") else "login"
                    break
            summary["keywords"].append({"keyword": kw, "new": kw_new, "total": len(seen)})
            print(f"  +{kw_new} → 累计 {len(seen)}", file=sys.stderr, flush=True)
            if summary["stopped"] in ("blocked", "login"):
                break
            human(10.0, 16.0)
    finally:
        summary["finished_at"] = now_iso()
        summary["total"] = len(seen)
        summary["db"] = str(db_path.resolve())
        summary["jsonl"] = str(out.resolve())
        print(json.dumps(summary, ensure_ascii=False))
        try:
            session.close()
        except Exception:  # noqa: BLE001 - 收尾失败不影响已落库数据
            pass
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
