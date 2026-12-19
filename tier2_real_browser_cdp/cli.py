#!/usr/bin/env python
"""第二档 CLI 入口：真实浏览器 + 远程调试复用。

典型用法（三步）：
    # 1. 启动一个带调试端口的真实浏览器（持久 profile，登录一次长期有效）
    python tier2_real_browser_cdp/cli.py --action launch --param browser=edge --pretty

    # 2. 看看指纹到底是不是你日常那套
    python tier2_real_browser_cdp/cli.py --action fingerprint --pretty

    # 3. 直接操作（复用你已经登录的站点）
    python tier2_real_browser_cdp/cli.py --action navigate --param url=https://example.com
    python tier2_real_browser_cdp/cli.py --action text --param selector=h1
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.envelope import run_cli  # noqa: E402
from real_browser.actions import ACTIONS  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(
        run_cli(
            tier=2,
            tier_name="real-browser",
            tier_dir=Path(__file__).resolve().parent,
            actions=ACTIONS,
            summary="第二档：复用真实浏览器（Chrome/Edge + 远程调试端口，指纹与日常上网完全一致）",
        )
    )
