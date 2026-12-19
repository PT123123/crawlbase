"""对 search_cards 做严格标题级分类与统计（v2）。

只把“明确指向 手机/安卓 + 控制/自动化/Agent/ADB/低成本主机”的标题算相关，
避免「ESP32」本身把点灯、卫星、流体模拟等无关内容也算进来。
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

PHONE = re.compile(r"手机|安卓|android|平板|iphone|ios|app", re.I)
CONTROL = re.compile(r"控制|操作|接管|自动化|自动点击|点击器|脚本|远程|键鼠|鼠标|键盘|点击|挂机|rpa|agent|智能体|adb|shizuku|群控", re.I)
GEAR = re.compile(r"esp32|esp-32|单片机|开发板|hid|rp2040|树莓派|香橙派|radxa|luckfox|电视盒子|armbian|云手机|手机箱|机箱|n100|termux", re.I)
NEG = re.compile(r"点灯|避障|小车|温湿度|舵机|智能家居|流体|卫星|继电器|机械臂|打印机|摄像头|气象|风扇|灯带|米家|homeassistant", re.I)

CATS = [
    ("ESP32 / HID 路线", re.compile(r"esp32|esp-32|单片机|hid|rp2040|键鼠|模拟鼠标|模拟键盘|触摸屏", re.I)),
    ("安卓 Agent / 软件", re.compile(r"agent|智能体|operit|autoglm|mobilerun|mika|大模型|ai\s*(?:控制|操作|玩|接管|点)", re.I)),
    ("ADB / 远程控制", re.compile(r"adb|shizuku|scrcpy|远程控制|远程操作|远程调试|调试桥", re.I)),
    ("低成本主机 / 旧设备", re.compile(r"旧手机|树莓派|香橙派|radxa|luckfox|电视盒子|armbian|云手机|挂机|开发板|小主机|n100|termux|proot", re.I)),
    ("群控 / 成品盒子", re.compile(r"群控|手机箱|手机机箱|云控|多开", re.I)),
    ("自动化 / 点击脚本", re.compile(r"自动点击|点击器|自动化|脚本|rpa|按键精灵|自动签到", re.I)),
]


def classify(title: str) -> tuple[list[str], bool]:
    """返回 (命中分类, 是否严格相关)。"""
    if NEG.search(title) and not (PHONE.search(title) and CONTROL.search(title)):
        return [], False
    cats = [name for name, rx in CATS if rx.search(title)]
    strict = bool(cats) and bool(
        (PHONE.search(title) and CONTROL.search(title))
        or (GEAR.search(title) and PHONE.search(title) and CONTROL.search(title))
        or re.search(r"群控|手机箱|云手机|旧手机.*(?:服务器|挂机|改造)|手机\s*agent|安卓\s*agent", title, re.I)
    )
    return cats, strict


def main() -> int:
    db = sqlite3.connect(sys.argv[1] if len(sys.argv) > 1 else "安卓控制/data/xiaohongshu.sqlite3")
    rows = db.execute("select id,title,author,likes,comments,keywords,url from search_cards").fetchall()
    strict_n = 0
    by_cat: dict[str, int] = {}
    examples: dict[str, list] = {}
    strict_rows = []
    for cid, title, author, likes, comments, keywords, url in rows:
        title = title or ""
        cats, strict = classify(title)
        if strict:
            strict_n += 1
            strict_rows.append({"id": cid, "title": title, "author": author,
                                "likes": likes, "categories": cats, "url": url})
        for cat in cats:
            by_cat[cat] = by_cat.get(cat, 0) + 1
            examples.setdefault(cat, []).append(
                {"title": title, "author": author, "likes": likes, "url": url, "strict": strict})

    def like_num(x):
        try:
            return int(str(x["likes"]).replace("+", "").strip() or 0)
        except ValueError:
            return 0

    for cat in examples:
        examples[cat] = sorted(examples[cat], key=like_num, reverse=True)[:10]
    y = db.execute("select keywords,count(*) from search_cards group by keywords order by 2 desc").fetchall()
    out = {"total": len(rows), "strict_relevant": strict_n,
           "by_category": dict(sorted(by_cat.items(), key=lambda kv: -kv[1])),
           "top_examples": examples, "by_keyword": y,
           "strict_top": sorted(strict_rows, key=like_num, reverse=True)[:40]}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    Path("安卓控制/cards_summary.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
