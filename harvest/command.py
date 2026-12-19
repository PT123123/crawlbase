"""serve 上的采集命令口 —— 手机点一下，这台电脑去跑 harvest。

静态 RSS 只能让手机「读已经采好的」；这一片补的是「让电脑现在再采一轮」。
`serve --allow-commands` 才存在，默认关：开了就等于把「拿你的登录态去打目标站点」
这个按钮交给同一 WiFi 里能连上这个端口的设备，所以：

- **要 token**。它存在 `state/command_token`，**故意不写进 `out/`**（那是被静态服务出去的
  目录，写了等于任何人 GET 一下就拿到）。配对页 `/pair` 由本模块动态渲染，不落脚本文件。
- **run 是异步的**。一轮采集要开调试浏览器、限速、几十秒起步；HTTP 长连接在手机上必然被
  超时掐掉，而且期间人没法知道进展。所以 run 只回「已受理」，真结果靠 `GET /command/status` 轮询。
- **一次只跑一个任务**。锁被占着就回 409，而不是排队列 —— 排队会让手机以为「点了没反应」，
  也会让人在电脑上看到一串莫名排队的一轮。
- **限速照旧**。这里只是把 `harvest run` 换个人按下，`Safety` 的 interval / daily_cap /
  cooling / needs_login 一条都不绕过（`force` 不在这个口上暴露：绕过限速是人的决定，
  不该由手机上一个按钮替人做）。
"""

from __future__ import annotations

import html
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from . import VERSION, HARVEST_PROTOCOL
from .runner import Runner

#: 命令路径表：POST 的三段动作 + 一个只读状态位。
ACTIONS = ("plan", "regen", "run")


def load_or_create_token(state_dir: Path) -> str:
    """token 持久化在 `state/command_token`：重启 serve 不用重新扫码配对。

    文件必须落在 `out/` 之外 —— 那个目录整个被 HTTP 暴露着。
    """
    path = Path(state_dir) / "command_token"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    if existing:
        return existing
    token = secrets.token_urlsafe(12)
    path.write_text(token, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass  # Windows 上这基本是装饰，失败不影响正确性
    return token


def envelope(payload: dict, *, ok: bool = True, action: str = "") -> dict:
    """与 CLI 的 stdout 同一个 `harvest/1` 信封形状（那边写进程输出，这里写 HTTP body）。"""
    body = {"protocol": HARVEST_PROTOCOL, "ok": ok, "action": action,
            "data": payload, "meta": {"version": VERSION}}
    if not ok:
        body["error"] = payload.pop("error", {"code": "RUNTIME_ERROR", "message": "unknown"})
    return body


@dataclass
class CommandSurface:
    """一组命令的入口与唯一的在跑任务。

    `runner` 由 `serve` 那侧传进来，与 CLI 用的是同一个实例：state 文件本身按 feed 落盘，
    两个入口同时活着也不会互相踩，只要这里保证「同一时刻只有一个任务」。
    """

    runner: Runner
    token: str
    base_url: str
    log: Callable[[str], None] = print  # 由 serve 那侧换成写 stderr

    _job_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _current: dict | None = field(default=None, repr=False)
    _last: dict | None = field(default=None, repr=False)

    # ---- 鉴权 ----

    def authorized(self, authorization: str | None) -> bool:
        """只认完整的 `Authorization: Bearer <token>`；常数时间比较，不给计时侧信道留口子。

        少了 `Bearer ` 前缀就回 401 而不是将就通过：将来换 HTTP 客户端时，
        「明明带了 key 却说没权限」比「拼错了也照样能用」好查。
        """
        prefix = "Bearer "
        raw = authorization or ""
        if not raw.startswith(prefix):
            return False
        given = raw[len(prefix):].strip()
        return bool(given) and secrets.compare_digest(given, self.token)

    # ---- 命令 ----

    def plan(self) -> dict:
        """不碰网络：这轮谁会跑、谁被跳过、为什么。"""
        return {"plan": self.runner.plan()}

    def regen(self) -> dict:
        """离线重出 RSS / OPML / 索引：电脑上刚改过标题、基址时用。"""
        outputs = {}
        for feed in self.runner.cfg.feeds:
            outputs[feed.id] = str(self.runner.write_feed_output(feed))
        return {"outputs": outputs, **self.runner.refresh_index()}

    def start_run(self, feed_id: str | None) -> tuple[int, dict]:
        """起一个后台任务跑一轮；返回 (HTTP 状态码, 信封)。"""
        if feed_id and not any(f.id == feed_id for f in self.runner.cfg.feeds):
            # 当场拒掉，不留给线程：手机点了「只采这一条」却什么也没发生，
            # 只会在 status 里看到一个没人看得懂的 KeyError 尾巴。
            return 400, envelope({"error": {
                "code": "BAD_FEED",
                "message": f"配置里没有这条 feed：{feed_id}",
            }, "feeds": [f.id for f in self.runner.cfg.feeds]}, ok=False, action="run")
        if not self._job_lock.acquire(blocking=False):
            with self._state_lock:
                current = dict(self._current or {})
            return 409, envelope({"error": {
                "code": "BUSY",
                "message": "已经有一轮在跑了，等它结束再来",
            }, "current": current}, ok=False, action="run")

        job = {"action": "run", "feed": feed_id, "started_at": time.time()}
        with self._state_lock:
            self._current = job
        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        return 202, envelope({"accepted": True, "job": job,
                             "next": "轮询 /command/status 看结果"}, action="run")

    def _run_job(self, job: dict) -> None:
        feed_id = job.get("feed")
        ids = [feed_id] if feed_id else None
        record = dict(job)
        try:
            data = self.runner.run(ids)
            rows = data.get("feeds", [])
            record.update({
                "ok": True,
                "seconds": data.get("seconds"),
                "ran": sum(1 for r in rows if r.get("status") == "ok"),
                "skipped": sum(1 for r in rows if r.get("status") == "skipped"),
                "needs_login": sum(1 for r in rows if r.get("status") == "needs_login"),
                "errors": sum(1 for r in rows
                              if r.get("status") in ("error", "blocked", "suspended")),
                "new_items": sum(int(r.get("new_items") or 0) for r in rows),
                "feeds": rows,
            })
        except Exception as exc:  # noqa: BLE001 —— 线程里漏出去就没人收了，必须落进状态
            self.log(f"[command] run 任务异常：{type(exc).__name__}: {exc}")
            record.update({"ok": False,
                           "error": {"code": "RUNTIME_ERROR",
                                     "message": f"{type(exc).__name__}: {exc}"}})
        finally:
            record["finished_at"] = time.time()
            with self._state_lock:
                self._last = record
                self._current = None
            self._job_lock.release()

    def status(self) -> dict:
        with self._state_lock:
            return {"running": self._current is not None,
                    "current": self._current,
                    "last": self._last}

    # ---- 配对页 ----

    def pair_html(self) -> str:
        """扫码配对页：动态渲染，不写进 `out/`。

        深链形状与订阅页一致（`myfeed://relay-sync?base=…`），只多一个 `tok`。
        两处都得百分号编码：App 侧按 `?` 和 `&` 切查询串，`base` 里那个 `http://`
        不编码会把深链腰斩；二维码图片走的是 qrserver 的 `data=` 参数，不编码的话
        `&tok=…` 会被它当成自己那侧的参数，扫出来的码少了后半截还看上去一切正常。
        """
        link = (
            "myfeed://relay-sync?base=" + quote(self.base_url, safe="")
            + "&tok=" + quote(self.token, safe="")
        )
        return _PAIR_PAGE.format(
            link=html.escape(link, quote=True),
            qr=quote(link, safe=""),
            base=html.escape(self.base_url, quote=True),
        )


_PAIR_PAGE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>命令配对</title>
<style>
 body {{ font-family: sans-serif; line-height: 1.6; padding: 24px; max-width: 44rem; }}
 code {{ background: #f2f2f2; padding: 2px 6px; border-radius: 4px; }}
 .warn {{ border-left: 4px solid #e0a000; padding: 8px 12px; background: #fff8e6; }}
</style></head>
<body>
<h1>让手机能命令这台电脑采一轮</h1>
<p>用 App 里「电脑端采集」页的<b>扫一扫</b>扫下面的码，手机会记住这台电脑的地址和配对钥匙。</p>
<p><img src="https://api.qrserver.com/v1/create-qr-code/?size=280x280&data={qr}" alt="配对二维码"
     width="280" height="280"></p>
<p>手机自己打开本页时，点 <a href="{link}">这里</a> 也能配对，不必扫码。</p>
<p>地址：<code>{base}</code></p>
<p>这一页故意不印 token：App 那边没有手填 token 的入口（抄一长串随机字符换不来安全性，
只会换来一次「我抄错了」），把它摊在页面上则等于任何能打开本页的设备都拿到了钥匙。</p>
<div class="warn">扫码就是授权：谁扫到这个码，谁就能让这台电脑拿你的登录态去打一轮。
所以 <code>--allow-commands</code> 只在自家 WiFi 开，别把端口转到公网；
用完可以在电脑上删 <code>state/command_token</code> 再重启 serve，旧配对立刻失效。</div>
</body></html>"""


def write_json(handler: BaseHTTPRequestHandler, code: int, body: dict) -> None:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(payload)
