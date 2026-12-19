"""RSS 静态服务 —— 把 out/ 目录以 HTTP 暴露给外部阅读器和手机扫码界面。

主体只读静态文件；带 `--allow-commands` 起服务时多一个采集命令口
（`/command/*`、`/pair`，见 `command.py`）。默认只绑 127.0.0.1；要给局域网用就走
`serve --host auto`（实际绑 0.0.0.0），二维码里的地址由 serve_base_url 决定。
绑到局域网时顺带发一份 mDNS 公告（见 `mdns.py`），手机就不必有人先知道这台机器的 IP。
再往公网暴露请自己加反代与鉴权 —— 这些产物含你订阅的私人内容。
"""

from __future__ import annotations

import functools
import json
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import mdns
from .command import ACTIONS, CommandSurface, envelope, write_json


def serve(out_dir: Path, *, host: str = "127.0.0.1", port: int = 8099,
          base_url: str = "", commands: CommandSurface | None = None,
          announce: bool = True) -> None:
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    handler = functools.partial(_QuietHandler, directory=str(out_dir), commands=commands)
    httpd = ThreadingHTTPServer((host, port), handler)
    advert, mdns_note = (None, "已关掉 mDNS 公告（--no-mdns）")
    if announce and mdns.worth_announcing(host):
        advert, mdns_note = mdns.advertise(port)
    for line in _banner(host, port, base_url, commands, mdns_note):
        print(f"[harvest] {line}", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if advert:
            advert.close()
        httpd.server_close()


def _banner(host: str, port: int, base_url: str,
            commands: CommandSurface | None, mdns_note: str) -> list[str]:
    """启动时把人该知道的地址说清楚（stdout 留给 JSON 信封，全走 stderr）。"""
    lines = [f"serving out/ at http://{host}:{port}/  (Ctrl+C 停止)"]
    if base_url and "127.0.0.1" not in base_url and "localhost" not in base_url:
        lines.append(f"手机扫码界面 {base_url}/subscribe.html")
        lines.append(f"OPML         {base_url}/feeds.opml")
    else:
        lines.append("基址是本机回环：手机扫不了。检查 feeds.json 的 serve_base_url 与本机 WiFi。")
    lines.append(mdns_note)
    if mdns_note.startswith("mDNS 已公告"):
        # 本机自己收发不过防火墙，所以「电脑上搜得到」证明不了手机搜得到 —— 这句话
        # 不提出来，人会把本地能搜到当成链路已通
        lines.append(f"手机搜不到就是入站被挡：管理员 PowerShell 里放行 {mdns.FIREWALL_HINT}")
    if commands:
        lines.append("命令口已开  配对页 " + f"{base_url or f'http://{host}:{port}'}/pair"
                     + "（token 同时写在 state/command_token）")
    return lines


class _QuietHandler(SimpleHTTPRequestHandler):
    """访问日志走 stderr，一行一个；不往 stdout 写任何东西。"""

    #: 没接命令口时的兜底：do_POST 一律 404，do_GET 不拦 /pair
    commands: CommandSurface | None = None

    def __init__(self, *args, directory=None, commands: CommandSurface | None = None, **kw):
        # commands 要在 super().__init__() 之前挂上：那里就已经开始回调 do_GET 了
        self.commands = commands
        super().__init__(*args, directory=directory, **kw)

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 —— 标准库签名
        sys.stderr.write("[serve] %s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self) -> None:  # noqa: N802 —— 标准库签名
        route = urlparse(self.path).path
        if route == "/pair" and self.commands:
            body = self.commands.pair_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if route == "/command/status" and self.commands:
            write_json(self, 200, _ok("status", self.commands.status()))
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802 —— 标准库签名
        route = urlparse(self.path).path
        if not route.startswith("/command/") or not self.commands:
            write_json(self, 404, _fail("NOT_FOUND", "这台电脑没开命令口（serve --allow-commands）"))
            return
        action = route[len("/command/"):]
        if action not in ACTIONS:
            write_json(self, 404, _fail("BAD_ACTION", f"没有这个命令：{action}"))
            return
        if not self.commands.authorized(self.headers.get("Authorization")):
            write_json(self, 401, _fail("NEEDS_TOKEN", "缺 token 或不对：去电脑上打开 /pair 扫码配对"))
            return

        try:
            if action == "plan":
                write_json(self, 200, _ok(action, self.commands.plan()))
            elif action == "regen":
                write_json(self, 200, _ok(action, self.commands.regen()))
            else:
                feed = _feed_in_body(self)
                code, body = self.commands.start_run(feed)
                write_json(self, code, body)
        except Exception as exc:  # noqa: BLE001 —— 一条命令崩掉不该把连接挂在这儿
            sys.stderr.write(f"[command] {action} 失败：{type(exc).__name__}: {exc}\n")
            write_json(self, 500, _fail("RUNTIME_ERROR", f"{type(exc).__name__}: {exc}"))


def _ok(action: str, payload: dict) -> dict:
    return envelope(payload, action=action)


def _fail(code: str, message: str, **extra) -> dict:
    return envelope({"error": {"code": code, "message": message}, **extra},
                    ok=False, action="command")


def _feed_in_body(handler) -> str | None:
    """run 的可选参数：只采这一条源。读不到或不像 JSON 就当没参数（全量一轮）。"""
    try:
        length = int(handler.headers.get("Content-Length") or 0)
        if length <= 0:
            return None
        raw = handler.rfile.read(length)
        value = json.loads(raw.decode("utf-8")).get("feed")
        return value.strip() if isinstance(value, str) and value.strip() else None
    except (ValueError, AttributeError):
        return None
