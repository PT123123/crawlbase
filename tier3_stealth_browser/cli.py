#!/usr/bin/env python
"""第三档 CLI 入口：深度伪装的自动化浏览器。

典型用法：
    # 看看本机有哪些引擎可用
    python tier3_stealth_browser/cli.py --action engines --pretty

    # 一条命令完成抓取（自动选引擎、自动用系统 Edge/Chrome）
    python tier3_stealth_browser/cli.py --action grab \
        --param url=https://example.com --param engine=patchright

    # 指纹自检：到底藏得干不干净
    python tier3_stealth_browser/cli.py --action fingerprint --param engine=nodriver
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.envelope import run_cli  # noqa: E402
from stealth.actions import ACTIONS  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(
        run_cli(
            tier=3,
            tier_name="stealth-browser",
            tier_dir=Path(__file__).resolve().parent,
            actions=ACTIONS,
            summary="第三档：深度伪装浏览器（patchright / nodriver / seleniumbase / camoufox）",
        )
    )
