"""harvest 命令行入口：`python -m harvest <命令> ...`

输出契约与仓库其他部分一致：stdout 恒为一个 JSON 对象（harvest/1 信封），
人类可读日志全走 stderr。退出码：0 成功 / 1 运行失败 / 2 参数不合法 /
3 环境缺失 / 5 疑似被目标拦截（熔断已触发）。
"""

from __future__ import annotations

import argparse
import json
import sys

from . import VERSION, HARVEST_PROTOCOL
from .config import ConfigError, load_config
from .runner import Runner


def _emit(payload: dict, *, ok: bool = True, action: str = "", pretty: bool = False,
          exit_code: int = 0) -> int:
    envelope = {"protocol": HARVEST_PROTOCOL, "ok": ok, "action": action,
                "data": payload, "meta": {"version": VERSION}}
    if not ok:
        envelope["error"] = payload.pop("error", {"code": "RUNTIME_ERROR", "message": "unknown"})
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False, indent=2 if pretty else None,
                                separators=None if pretty else (",", ":")) + "\n")
    sys.stdout.flush()
    return exit_code


def _load(cfg_path: str | None):
    cfg = load_config(cfg_path)
    return cfg, Runner(cfg)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m harvest",
                                description="crawlbase 采集子系统：平台适配 → RSS 输出（保号优先，只走第 2 档）")
    p.add_argument("--config", help="feeds 配置路径（默认 harvest/config/feeds.json，可用 HARVEST_CONFIG 覆盖）")
    p.add_argument("--pretty", action="store_true", help="美化 stdout 的 JSON")
    p.add_argument("--version", action="store_true")
    sub = p.add_subparsers(dest="command")

    sub.add_parser("list", help="列出配置里的 feeds 与当前状态")

    sp = sub.add_parser("plan", help="不碰网络，只算哪些 feed 会跑/为什么跳过")
    sp.add_argument("--feed", action="append", help="只看指定 feed（可重复）")
    sp.add_argument("--force", action="store_true", help="忽略限速与冷却来算")

    sp = sub.add_parser("run", help="执行一轮采集（自动跳过未到期/未登录/冷却中的 feed）")
    sp.add_argument("--feed", action="append", help="只跑指定 feed（可重复）")
    sp.add_argument("--force", action="store_true", help="忽略限速与冷却（不豁免停机与登录缺失）")
    sp.add_argument("--shutdown", action="store_true", help="跑完顺手关掉调试浏览器")

    sp = sub.add_parser("login", help="打开登录页等人登录，cookie 一出现就收工")
    sp.add_argument("--feed", required=True)
    sp.add_argument("--timeout", type=float, default=900, help="最长等待秒数，默认 900")

    sp = sub.add_parser("check", help="只检查登录态（读 cookie，不做页面导航）")
    sp.add_argument("--feed", action="append")

    sp = sub.add_parser("reset", help="解除被拦停机/冷却（人工确认未被风控后再用）")
    sp.add_argument("--feed", required=True)

    sp = sub.add_parser("serve", help="把 out/ 目录以 HTTP 提供（RSS 给外部阅读器，手机扫码也走它）")
    sp.add_argument("--host", default="auto",
                    help="auto/lan=serve_base_url 指向的地址就绑 0.0.0.0 供局域网访问；"
                         "也可直接写 127.0.0.1 或 0.0.0.0")
    sp.add_argument("--port", type=int, default=None)
    sp.add_argument("--base-url", help="本次对外的基址，覆盖 feeds.json 的 serve_base_url"
                                       "（改了会顺手 regen 一次，二维码里的地址才跟着变）")
    sp.add_argument("--allow-commands", action="store_true",
                    help="开采集命令口：手机能在这台电脑上按 plan / regen / run。"
                         "要 token（state/command_token，配对页 /pair），只在自家 WiFi 开")
    sp.add_argument("--command-token", help="固定命令口 token（默认用 state/command_token 里那份）")
    sp.add_argument("--no-mdns", action="store_true",
                    help="不发 mDNS 公告（手机就得手填 IP 或扫码）；"
                         "5353 上还有别的东西在抢、或根本不想让这台机器在局域网里被搜到时用")

    sp = sub.add_parser("discover", help="自动发现订阅目标：读登录账号与其关注列表")
    sp.add_argument("--platform", default="zhihu", help="平台 id（需支持 whoami/followees）")
    sp.add_argument("--source", choices=["self", "followees", "both"], default="both")
    sp.add_argument("--limit", type=int, default=20, help="关注列表最多取几个")
    sp.add_argument("--apply", action="store_true",
                    help="写进 feeds.json（默认只打印候选，不落盘）")

    sp = sub.add_parser("regen", help="只重新生成 RSS/索引/OPML 与手机侧三页（不采集，离线）")
    sp.add_argument("--base-url", help="本次对外的基址，覆盖 feeds.json 的 serve_base_url")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    pretty = getattr(args, "pretty", False)

    if getattr(args, "version", False):
        return _emit({"version": VERSION}, action="version", pretty=pretty)

    if not args.command:
        build_parser().print_help()
        return 2

    try:
        cfg, runner = _load(args.config)
    except ConfigError as exc:
        return _emit({"error": {"code": "BAD_CONFIG", "message": str(exc)}},
                     ok=False, action=args.command, pretty=pretty, exit_code=2)

    if args.command == "list":
        rows = []
        for f in cfg.feeds:
            st = runner._safety(f).load(f.id)
            rows.append({"id": f.id, "platform": f.platform, "format": f.format,
                         "enabled": f.enabled, "title": f.channel_title(),
                         "target": f.target, "last_status": st.last_status,
                         "last_success_at": st.last_success_at,
                         "needs_login": st.needs_login, "known_items": len(st.items)})
        return _emit({"feeds": rows, "platforms": _platform_list(), "formats": _format_list()},
                     action="list", pretty=pretty)

    if args.command == "plan":
        return _emit({"plan": runner.plan(args.feed, force=args.force)},
                     action="plan", pretty=pretty)

    if args.command == "run":
        data = runner.run(args.feed, force=args.force, shutdown_after=args.shutdown)
        blocked = any(r.get("status") in ("blocked", "suspended") for r in data["feeds"])
        return _emit(data, action="run", pretty=pretty, exit_code=5 if blocked else 0)

    if args.command == "login":
        data = runner.login(args.feed, timeout_s=args.timeout)
        return _emit(data, action="login", pretty=pretty,
                     exit_code=0 if data.get("logged_in") else 1)

    if args.command == "check":
        return _emit({"checks": runner.check(args.feed)}, action="check", pretty=pretty)

    if args.command == "reset":
        feed = runner._feed(args.feed)
        safety = runner._safety(feed)
        st = safety.load(feed.id)
        safety.reset_block(st)
        return _emit({"feed": feed.id, "reset": True, "last_status": st.last_status},
                     action="reset", pretty=pretty)

    if args.command == "serve":
        from .netinfo import resolve_host
        from .serve import serve
        if args.base_url:
            cfg.serve_base_url = args.base_url
        host = resolve_host(args.host, cfg.serve_base_url)
        port = args.port or cfg.serve_port
        base_url = runner.base_url()
        # 基址随本机 IP 变，所以出服务前先把 OPML 与二维码刷成新地址
        data = {"bind": f"http://{host}:{port}/", "base_url": base_url,
                "subscribe": f"{base_url}/subscribe.html", "index": runner.refresh_index()}
        surface = None
        if args.allow_commands:
            from .command import CommandSurface, load_or_create_token
            token = args.command_token or load_or_create_token(cfg.state_dir)
            surface = CommandSurface(runner=runner, token=token, base_url=base_url,
                                     log=lambda msg: print(msg, file=sys.stderr))
            data["commands"] = {"pair": f"{base_url}/pair",
                                "token_source": "cli" if args.command_token
                                else "state/command_token"}
        rc = _emit(data, action="serve", pretty=pretty)
        serve(cfg.out_dir, host=host, port=port, base_url=base_url, commands=surface,
              announce=not args.no_mdns)
        return rc

    if args.command == "discover":
        from .discover import run_discovery
        from .models import ChallengeDetected, LoginRequired
        try:
            data = run_discovery(cfg, platform_id=args.platform, source=args.source,
                                 limit=args.limit, apply=args.apply,
                                 bridge=runner.bridge, log=runner.log)
        except LoginRequired as exc:
            return _emit({"error": {"code": "NEEDS_LOGIN", "message": str(exc),
                                    "hint": "python -m harvest login --feed <feed>"}},
                         ok=False, action="discover", pretty=pretty, exit_code=3)
        except ChallengeDetected as exc:
            return _emit({"error": {"code": "BLOCKED", "message": str(exc)}},
                         ok=False, action="discover", pretty=pretty, exit_code=5)
        except (KeyError, ValueError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            return _emit({"error": {"code": "BAD_ARGUMENT", "message": str(msg)}},
                         ok=False, action="discover", pretty=pretty, exit_code=2)
        if data.get("written"):
            # 配置换了就得重出 OPML，否则外部阅读器导入的还是旧清单
            fresh_cfg, fresh_runner = _load(args.config)
            for f in fresh_cfg.feeds:
                if f.enabled:
                    fresh_runner.write_feed_output(f)
            data["index"] = fresh_runner.refresh_index()
            data["next"] = "python -m harvest run"
        return _emit(data, action="discover", pretty=pretty)

    if args.command == "regen":
        if args.base_url:
            cfg.serve_base_url = args.base_url
        outputs = {}
        for f in cfg.feeds:
            outputs[f.id] = str(runner.write_feed_output(f))
        idx = runner.refresh_index()
        return _emit({"outputs": outputs, **idx}, action="regen", pretty=pretty)

    build_parser().print_help()
    return 2


def _platform_list() -> list[dict]:
    from . import platforms
    out = []
    for pid in platforms.available():
        p = platforms.get(pid)
        out.append({"id": pid, "name": p.name, "domains": p.domains,
                    "target_types": list(p.supported_target_types),
                    "login_cookies": list(p.login_cookie_names)})
    return out


def _format_list() -> list[str]:
    from . import formats
    return formats.available()
