#!/usr/bin/env python
"""crawlbase 薄封装 —— 从任意目录、用任意解释器调用五档能力栈。

为什么要这一层
--------------
``bridge.py`` 用环境变量 ``CRAWBASE_PYTHON`` 决定子进程用哪个解释器。本脚本把它指向
仓库自带的 ``.venv`` —— 于是即使调用方用的是系统 python（一个依赖都没装），
五档子进程依然跑在装好依赖的解释器里，不会报缺模块。

顺带把 ``--key value`` 翻译成 ``--param key=value``，让调用手感像普通 CLI。

用法
----
    python cb.py --where                          # 我解析到了哪个仓库 / 哪个解释器
    python cb.py --doctor                         # 环境体检：哪档现在能跑
    python cb.py --capabilities                   # 五档全部动作与参数（权威来源）
    python cb.py auto --url https://example.com   # 自动选档
    python cb.py 5 fetch --url https://example.com --impersonate chrome131
    python cb.py 3 grab --url https://example.com --engine patchright
    python cb.py 1 click_image --image login.png

仓库根的解析顺序：``$CRAWBASE_HOME`` → 脚本自身往上的各级目录 → 默认路径。
stdout / stderr / 退出码全部原样透传，不做任何加工。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

#: 仓库根候选：$CRAWBASE_HOME → 脚本各级父目录 → 本机的 ~/Desktop/crawlbase
DEFAULT_ROOT = Path.home() / "Desktop" / "crawlbase"

#: 调度器自己的开关，原样透传（不带值）
FLAGS = {
    "--pretty", "--allow-manual", "--capabilities", "--doctor",
    "--list-actions", "--dry-run", "-h", "--help", "--where",
}

#: 需要原样吃掉下一个参数的选项
PASSTHRU = {"--param", "--params", "--request", "--artifacts-dir", "--timeout", "--action"}


def emit(payload: dict, pretty: bool = False) -> None:
    """按 crawlbase 契约往 stdout 写一个 JSON 对象。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    sys.stdout.write(json.dumps(payload, ensure_ascii=False,
                                indent=2 if pretty else None,
                                separators=None if pretty else (",", ":")) + "\n")
    sys.stdout.flush()


def find_root() -> Path | None:
    """定位包含 bridge.py 的仓库根。"""
    candidates: list[Path] = []
    env = os.environ.get("CRAWBASE_HOME")
    if env:
        candidates.append(Path(env))
    here = Path(__file__).resolve()
    candidates.extend(here.parents)
    candidates.append(DEFAULT_ROOT)
    for cand in candidates:
        try:
            if (cand / "bridge.py").is_file() and (cand / "common").is_dir():
                return cand
        except OSError:
            continue
    return None


def venv_python(root: Path) -> str | None:
    """仓库自带虚拟环境的解释器；没有就返回 None。"""
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        cand = root / rel
        if cand.is_file():
            return str(cand)
    return None


def normalize(argv: list[str]) -> list[str]:
    """``--key value`` / ``--key=value`` → ``--param key=value``。

    认识的调度器开关与吃参数的选项原样放过；其余 ``--`` 开头的当成参数。
    """
    out: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in PASSTHRU:
            out.append(arg)
            if i + 1 < len(argv):
                out.append(argv[i + 1])
                i += 2
            else:
                i += 1
            continue
        if arg in FLAGS:
            out.append(arg)
            i += 1
            continue
        if arg.startswith("--") and "=" in arg:
            key, _, value = arg[2:].partition("=")
            out += ["--param", f"{key}={value}"]
            i += 1
            continue
        if arg.startswith("--") and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            out += ["--param", f"{arg[2:]}={argv[i + 1]}"]
            i += 2
            continue
        out.append(arg)
        i += 1
    return out


def main() -> int:
    argv = sys.argv[1:]
    root = find_root()
    if root is None:
        emit({
            "protocol": "crawlbase/1",
            "ok": False,
            "error": {
                "code": "MISSING_DEPENDENCY",
                "message": "找不到 crawlbase 仓库根（没有含 bridge.py + common/ 的目录）",
                "hint": "设置环境变量 CRAWBASE_HOME 指向仓库根，或确认 "
                        + str(DEFAULT_ROOT) + " 存在",
            },
        })
        return 3

    py = venv_python(root)
    if "--where" in argv:
        emit({
            "protocol": "crawlbase/1",
            "ok": True,
            "action": "where",
            "data": {
                "root": str(root),
                "python": py or sys.executable,
                "venv_found": bool(py),
                "invoked_with": sys.executable,
                "cwd": os.getcwd(),
            },
        }, pretty="--pretty" in argv)
        return 0

    if py is None:
        # 没有 venv 时仍然尝试往下走（可能系统 python 装齐了依赖），但把话说明白
        print("[cb] 未找到 .venv，回落到当前解释器；依赖可能不全。"
              "建议先跑 bootstrap.ps1", file=sys.stderr)

    cmd = [py or sys.executable, str(root / "bridge.py"), *normalize(argv)]
    env = {**os.environ, "CRAWBASE_PYTHON": py or sys.executable}
    proc = subprocess.run(cmd, cwd=str(root), env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
