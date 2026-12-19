# -*- coding: utf-8 -*-
"""批量深读：按关键词逐个跑 xiaohongshu research，遇到拦截立即停。

用法：.venv/Scripts/python.exe 安卓控制/deep_read_batch.py
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "安卓控制" / "data" / "xiaohongshu.sqlite3"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

KEYWORDS = [
    "Mac mini 二手 用途",
    "NAS 机箱 二手",
    "小主机 内存 32G",
    "服务器 功耗 实测",
    "电视盒子 刷机",
]


def run(kw: str) -> dict:
    cmd = [str(PY), "-m", "xiaohongshu", "--db", str(DB), "research", kw,
           "--notes", "5", "--comments", "12", "--scrolls", "1"]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = p.stdout.strip()
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {"ok": False, "stdout": out[-600:], "stderr": (p.stderr or "")[-600:], "code": p.returncode}


def main() -> int:
    log = []
    for i, kw in enumerate(KEYWORDS, 1):
        started = datetime.now().strftime("%H:%M:%S")
        res = run(kw)
        data = res.get("data") or {}
        notes = data.get("notes") or []
        ok = bool(res.get("ok"))
        code = (res.get("error") or {}).get("code", "")
        entry = {"kw": kw, "ok": ok, "code": code, "notes": len(notes),
                 "comments": sum(len(n.get("comments") or []) for n in notes), "at": started}
        log.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        if not ok and code in ("BLOCKED", "NEEDS_LOGIN", "EMPTY_DATA"):
            print(json.dumps({"stopped": "blocked", "at": kw}, ensure_ascii=False), flush=True)
            break
        if i < len(KEYWORDS):
            time.sleep(random.uniform(25, 45))
    print(json.dumps({"done": len(log), "total": len(KEYWORDS),
                      "notes": sum(e["notes"] for e in log),
                      "comments": sum(e["comments"] for e in log)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
