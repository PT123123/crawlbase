#!/usr/bin/env python
"""第四档 CLI 入口：标准浏览器自动化（Playwright / Selenium / Puppeteer）。

典型用法：
    python tier4_standard_automation/cli.py --action engines --pretty

    # 无头抓一个 JS 渲染页面
    python tier4_standard_automation/cli.py --action grab \\
        --param url=https://example.com --param links=true

    # 批量
    python tier4_standard_automation/cli.py --action batch \\
        --params '{"urls":["https://a.com","https://b.com"],"html":true,"text":false}'
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.envelope import run_cli  # noqa: E402
from standard.actions import ACTIONS  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(
        run_cli(
            tier=4,
            tier_name="standard-browser",
            tier_dir=Path(__file__).resolve().parent,
            actions=ACTIONS,
            summary="第四档：标准浏览器自动化（Playwright / Selenium / Puppeteer，默认无头、不做伪装）",
        )
    )
