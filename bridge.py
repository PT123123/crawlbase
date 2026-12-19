#!/usr/bin/env python
"""crawlbase 统一调度器 —— 其他 Agent 的单一入口。

用法：

    # 1) 看有哪些档、每档能干什么
    python bridge.py --capabilities

    # 2) 环境体检：哪档现在真的能跑
    python bridge.py --doctor

    # 3) 按档调用（档位名支持 1..5 或别名）
    python bridge.py 5 fetch --param url=https://example.com
    python bridge.py tier3 grab --param url=https://example.com --pretty
    python bridge.py stealth-browser fingerprint
    python bridge.py 4 grab --request req.json

    # 4) 自动选档：按「先贵后便宜」2 → 3 → 4 → 5 试，第一个真拿到内容的档胜出
    #    第 2 档会开一个真浏览器窗口（用完 auto 自己关）；带真人账号的目标建议直接点名 2
    python bridge.py auto --param url=https://example.com

所有档的 stdout 都是同一个 JSON 信封（见 common/envelope.py），退出码语义也一致：

    0 成功 | 1 运行失败 | 2 请求不合法 | 3 缺依赖/缺浏览器 | 4 不支持的动作 | 5 被目标站点拦截
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))

from common.registry import TIERS, all_capabilities, available_locally, cli_path, resolve_tier  # noqa: E402

#: auto 模式的尝试顺序与各自的默认动作
#: 「先贵后便宜」：先最像人的第 2 档（真浏览器），拿不到内容再逐级往便宜的档降。
#: 一次尝试 = (档位, [(动作, 默认参数), ...]) —— 同一档可能要多个动作，
#: 比如第 2 档得先 launch 才有会话；前面的动作失败就整档跳过。
_AUTO_CHAIN: list[tuple[int, list[tuple[str, dict]]]] = [
    (2, [
        ("launch", {"reuse": True}),
        ("sequence", {"steps": [
            {"do": "navigate", "wait_until": "networkidle"},
            {"do": "text"},
        ]}),
    ]),
    (3, [("grab", {})]),
    (4, [("grab", {"screenshot": False, "save_html": False, "save_text": False, "preview_chars": 500})]),
    (5, [("fetch", {"save_body": False, "max_text": 200})]),
]
#: 第 1 档是真 OS 输入（会抢用户的鼠标键盘），加 --allow-manual 才纳入，放链尾兜底
_AUTO_MANUAL: list[tuple[int, list[tuple[str, dict]]]] = [
    (1, [("screen_info", {})]),
]


def _dump(obj: dict, pretty: bool) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2 if pretty else None,
                                separators=None if pretty else (",", ":")) + "\n")
    sys.stdout.flush()


def _run_argv(argv: list[str]) -> tuple[int, str, str]:
    """跑一条命令，返回 (退出码, stdout, stderr)。"""
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(REPO_ROOT))
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _python() -> str:
    return os.environ.get("CRAWBASE_PYTHON") or sys.executable


def cmd_capabilities(pretty: bool) -> int:
    caps = all_capabilities()
    _dump({
        "protocol": "crawlbase/1",
        "ok": True,
        "action": "capabilities",
        "data": {
            "tiers": caps,
            "routing": {
                "1": "os-sim：真 OS 输入。最强隐蔽、最慢、最脆。高价值少量目标 / 最后兜底。",
                "2": "real-browser：复用你的真浏览器。指纹 100% 一致、需手动维护窗口、不能批量。",
                "3": "stealth-browser：打补丁的自动化浏览器。能自动部署、中等规模、中等隐蔽。",
                "4": "standard-browser：标准自动化。开发最快、最容易被识别。反爬弱 / 内部系统。",
                "5": "protocol：纯 HTTP + TLS 指纹伪装。最快最省。公开接口 / 大规模 / 无 JS 渲染。",
            },
            "how_to_call": "python bridge.py <档位> <动作> [--param k=v] [--request file.json]",
        },
        "meta": {"elapsed_ms": 0},
    }, pretty)
    return 0


def cmd_doctor(pretty: bool) -> int:
    rows = []
    for tier, dirname, alias in TIERS:
        probes = available_locally(tier)
        ready = _judge_ready(tier, probes)
        rows.append({
            "tier": tier, "alias": alias, "dir": dirname,
            "ready": ready, "probes": probes,
            "cli": str(cli_path(tier)),
        })
    _dump({
        "protocol": "crawlbase/1",
        "ok": True,
        "action": "doctor",
        "data": {
            "python": sys.version.split()[0],
            "executable": _python(),
            "tiers": rows,
            "summary": {r["alias"]: ("ready" if r["ready"] else "not-ready") for r in rows},
        },
        "meta": {"elapsed_ms": 0},
    }, pretty)
    return 0


def _judge_ready(tier: int, probes: dict) -> bool:
    if tier == 1:
        return bool(probes.get("ctypes") and probes.get("PIL"))
    if tier == 2:
        return bool(probes.get("websocket") and any((probes.get("browsers") or {}).values()))
    if tier == 3:
        return bool(probes.get("nodriver") or probes.get("patchright") or probes.get("seleniumbase"))
    if tier == 4:
        return bool(probes.get("playwright") or probes.get("selenium"))
    if tier == 5:
        return bool(probes.get("curl_cffi") or probes.get("requests"))
    return False


def _auto_content_ok(payload: dict) -> bool:
    """auto 要的是「拿到网页内容」—— sequence 跑通但正文为空，也算这档没拿到。"""
    results = (payload.get("data") or {}).get("results")
    if not isinstance(results, list) or not results:
        return True                      # 抓取类动作没有 results，靠 ok 判断即可
    last = results[-1] or {}
    if last.get("do") != "text":
        return True
    return int((last.get("data") or {}).get("chars") or 0) > 0


def _auto_close_browser() -> None:
    """auto 自己起的浏览器用完就关，别在用户桌面上留个窗口。"""
    try:
        _run_argv([_python(), str(cli_path(2)), "--action", "shutdown",
                   "--params", "{}"])
    except Exception:  # noqa: BLE001
        pass


def cmd_auto(rest: list[str], pretty: bool, allow_manual: bool) -> int:
    """按「先贵后便宜」的顺序试：2 → 3 → 4 → 5，第一个真拿到内容的档胜出。

    注意：
    - 第 2 档要开一个真浏览器窗口；auto 用完会自己把它关掉（复用已开的浏览器时不动它）。
    - auto 只负责「换个档再试」，不做内容质量与风控判断 ——
      判断交给调用方（看 data 里的 suspicion / challenge 字段）。
    - 带真人账号的目标建议直接点名 `2`，别指望 auto 替你决定「像不像人」。
    """
    base_params: dict = {}
    forwarded: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] in ("--param", "--params", "--artifacts-dir", "--timeout"):
            forwarded += rest[i:i + 2]
            if rest[i] == "--param" and i + 1 < len(rest):
                k, _, v = rest[i + 1].partition("=")
                try:
                    base_params[k] = json.loads(v)
                except json.JSONDecodeError:
                    base_params[k] = v
            i += 2
            continue
        forwarded.append(rest[i])
        i += 1

    url = base_params.get("url")
    if not url:
        _dump({"protocol": "crawlbase/1", "ok": False,
               "error": {"code": "BAD_REQUEST",
                         "message": "auto 模式需要 --param url=...",
                         "hint": "例：python bridge.py auto --param url=https://example.com"}}, pretty)
        return 2

    chain = list(_AUTO_CHAIN) + (list(_AUTO_MANUAL) if allow_manual else [])
    attempts: list[dict] = []
    opened_by_us = False
    winner: tuple[int, dict] | None = None

    try:
        for tier, steps in chain:
            tier_payload: dict | None = None
            broken = False
            for action, defaults in steps:
                params = {**defaults, **{k: v for k, v in base_params.items() if k not in defaults}}
                if action == "launch":
                    params.pop("url", None)   # URL 交给后面的 navigate，别开两次
                argv = [_python(), str(cli_path(tier)), "--action", action,
                        "--params", json.dumps(params, ensure_ascii=False)]
                if "--pretty" in rest:
                    argv.append("--pretty")
                if "--artifacts-dir" in rest:
                    argv += ["--artifacts-dir", rest[rest.index("--artifacts-dir") + 1]]
                code, out, err = _run_argv(argv)
                try:
                    payload = json.loads(out)
                except (json.JSONDecodeError, ValueError):
                    payload = None
                ok = bool(payload and payload.get("ok"))
                attempts.append({
                    "tier": tier, "action": action, "exit_code": code, "ok": ok,
                    "error": (payload or {}).get("error", {}).get("code") if payload else (err[-400:] or None),
                })
                if action == "launch" and ok:
                    opened_by_us = bool((payload.get("data") or {}).get("launched"))
                if not ok:
                    broken = True
                    break
                tier_payload = payload
            if broken or tier_payload is None:
                continue
            if not _auto_content_ok(tier_payload):
                attempts.append({"tier": tier, "action": "content", "exit_code": 0,
                                 "ok": False, "error": "EMPTY_CONTENT"})
                continue
            winner = (tier, tier_payload)
            break
    finally:
        if opened_by_us:
            _auto_close_browser()

    if winner is None:
        _dump({
            "protocol": "crawlbase/1", "ok": False, "tier": None, "action": "auto",
            "error": {
                "code": "RUNTIME_ERROR",
                "message": "auto 链上的档位都没能完成任务",
                "hint": "看 auto_attempts 里每档失败的原因；被挑战页挡住时通常需要代理，"
                        "或加 --allow-manual 让第 1 档（真 OS 输入）兜底",
            },
            "meta": {"auto_attempts": attempts},
        }, pretty)
        return 1

    tier, payload = winner
    payload["meta"] = {**(payload.get("meta") or {}),
                       "auto_attempts": attempts, "chosen_tier": tier}
    _dump(payload, pretty)
    return 0


def main() -> int:
    argv = sys.argv[1:]
    parser = argparse.ArgumentParser(
        prog="bridge.py",
        description="crawlbase 五档统一调度器",
        add_help=True,
    )
    parser.add_argument("--capabilities", action="store_true", help="输出全部五档的能力清单")
    parser.add_argument("--doctor", action="store_true", help="环境体检：哪档现在能跑")
    parser.add_argument("--allow-manual", action="store_true",
                        help="auto 链都失败时再让第 1 档（真 OS 输入，会抢用户键鼠）兜底")
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("tier", nargs="?", help="1..5 或 os-sim|real-browser|stealth-browser|standard-browser|protocol|auto")
    parser.add_argument("rest", nargs=argparse.REMAINDER, help="转发给该档 cli.py 的参数")
    args = parser.parse_args(argv)

    if args.capabilities:
        return cmd_capabilities(args.pretty)
    if args.doctor:
        return cmd_doctor(args.pretty)
    if not args.tier:
        parser.print_help()
        return 2

    if args.tier.lower() == "auto":
        return cmd_auto([a for a in args.rest if a != "--pretty"], args.pretty, args.allow_manual)

    try:
        tier = resolve_tier(args.tier)
    except KeyError as exc:
        _dump({"protocol": "crawlbase/1", "ok": False,
               "error": {"code": "BAD_REQUEST", "message": str(exc)}}, args.pretty)
        return 2

    cli = cli_path(tier)
    if not cli.is_file():
        _dump({"protocol": "crawlbase/1", "ok": False, "tier": tier,
               "error": {"code": "MISSING_DEPENDENCY",
                         "message": f"第 {tier} 档的 cli.py 不存在",
                         "hint": str(cli)}}, args.pretty)
        return 3

    forwarded = list(args.rest)
    # 支持 `bridge.py 4 grab --param url=...` 这种「档位 动作 参数」写法：
    # 第一个非选项位置参数就是 action，翻译成 --action。
    if forwarded and not forwarded[0].startswith("-"):
        forwarded = ["--action", forwarded[0], *forwarded[1:]]
    if args.pretty and "--pretty" not in forwarded:
        forwarded.append("--pretty")
    argv = [_python(), str(cli), *forwarded]
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    # 直接透传 stdio：stdin 要留给 --request -，stdout 要保持纯净
    proc = subprocess.run(argv, cwd=str(REPO_ROOT), env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
