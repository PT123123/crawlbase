#!/usr/bin/env python
"""第一档 CLI 入口：操作系统级输入模拟。

示例：
    # 看一下本机能不能跑、屏幕多大、当前前台窗口
    python tier1_os_sim/cli.py --action health --pretty

    # 截图
    python tier1_os_sim/cli.py --action screenshot

    # 在屏幕上找图片并点击（一条龙）
    python tier1_os_sim/cli.py --action click_image --param image=btn.png --param timeout_s=8

    # 一串动作一次完成（推荐给其他 Agent 用）
    python tier1_os_sim/cli.py --action sequence --request steps.json
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.envelope import run_cli  # noqa: E402
from os_sim.actions import ACTIONS  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(
        run_cli(
            tier=1,
            tier_name="os-sim",
            tier_dir=Path(__file__).resolve().parent,
            actions=ACTIONS,
            summary="第一档：OS 级鼠标/键盘/截图模拟（真 SendInput 事件 + 人类化轨迹）",
        )
    )
