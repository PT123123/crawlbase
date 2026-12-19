#!/usr/bin/env python
"""第五档 CLI 入口：协议级抓取。

示例：
    python tier5_protocol/cli.py --action fetch --param url=https://example.com --pretty
    python tier5_protocol/cli.py --action fetch --request req.json
    echo '{"action":"fetch","params":{"url":"https://httpbin.org/get"}}' | python tier5_protocol/cli.py --request -
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.envelope import run_cli  # noqa: E402
from protocol import actions  # noqa: E402

ACTIONS = {
    "fetch": actions.act_fetch,
    "fetch_batch": actions.act_fetch_batch,
    "probe": actions.act_probe,
    "impersonate_targets": actions.act_impersonate_targets,
    "session_open": actions.act_session_open,
    "session_close": actions.act_session_close,
    "session_list": actions.act_session_list,
    "session_show": actions.act_session_show,
}

if __name__ == "__main__":
    raise SystemExit(
        run_cli(
            tier=5,
            tier_name="protocol",
            tier_dir=Path(__file__).resolve().parent,
            actions=ACTIONS,
            summary="第五档：协议级抓取（curl_cffi / tls_client / requests / httpx）",
        )
    )
