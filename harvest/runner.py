"""运行器 —— 把 配置 × 安全策略 × 平台适配器 × 输出格式 串成一次采集。

CLI 只是薄壳；所有编排逻辑都在这里，方便离线测试与复用。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from . import formats, platforms
from .bridge_client import BridgeClient, BridgeError
from .config import HarvestConfig, FeedConfig
from .netinfo import LOOPBACK, resolve_base_url
from .safety import Limits, Safety
from .formats.opml import export_opml
from .formats.portal import render_pages
from .models import ChallengeDetected, LoginRequired, PlatformResult  # noqa: F401

#: LoginRequired 在状态里的叫法（对外展示用）
STATUS_NEEDS_LOGIN = "needs_login"


def _stderr_log(msg: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    sys.stderr.write(f"[harvest {stamp}] {msg}\n")
    sys.stderr.flush()


class Runner:
    def __init__(self, cfg: HarvestConfig, *, log=None, bridge: BridgeClient | None = None):
        self.cfg = cfg
        self.log = log or _stderr_log
        self.bridge = bridge or BridgeClient()

    # ---- 组装 ----

    def _safety(self, feed: FeedConfig) -> Safety:
        return Safety(Limits.from_dict(self.cfg.limits_for(feed)), self.cfg.state_dir)

    def _context(self, feed: FeedConfig, limits: Limits):
        from .platforms.base import ScrapeContext
        return ScrapeContext(self.bridge, port=self.cfg.port, browser=self.cfg.browser,
                             step_delay=limits.step_delay_s, log=self.log)

    def _feed(self, feed_id: str) -> FeedConfig:
        for f in self.cfg.feeds:
            if f.id == feed_id:
                return f
        raise KeyError(f"配置里没有 feed {feed_id!r}。现有：{[f.id for f in self.cfg.feeds]}")

    # ---- 采集主流程 ----

    def plan(self, feed_ids: list[str] | None = None, *, force: bool = False) -> list[dict]:
        """只算「哪些会跑/为什么跳过」，不碰浏览器不碰网络。"""
        out = []
        for feed in self._select(feed_ids):
            safety = self._safety(feed)
            st = safety.load(feed.id)
            due, reason = safety.should_run(st, enabled=feed.enabled, force=force)
            out.append({"feed": feed.id, "platform": feed.platform, "enabled": feed.enabled,
                        "would_run": due, "reason": reason,
                        "last_status": st.last_status,
                        "known_items": len(st.items)})
        return out

    def run(self, feed_ids: list[str] | None = None, *, force: bool = False,
            shutdown_after: bool = False) -> dict:
        started = time.time()
        results = [dict(r) for r in self.plan(feed_ids, force=force)]
        for r in results:
            if not r["would_run"]:
                r["status"] = "skipped"
                self.log(f"[{r['feed']}] 跳过：{r['reason']}")
                continue
            self.log(f"[{r['feed']}] 开始采集：{r['reason']}")
            r.update(self._run_one(self._feed(r["feed"]), force=force))

        self.refresh_index()
        if shutdown_after:
            try:
                self.bridge.shutdown(port=self.cfg.port)
                self.log("已关闭调试浏览器")
            except BridgeError as exc:
                self.log(f"关闭浏览器失败（不致命）：{exc}")
        return {
            "feeds": results,
            "seconds": round(time.time() - started, 1),
        }

    def _run_one(self, feed: FeedConfig, *, force: bool = False) -> dict:
        safety = self._safety(feed)
        limits = Limits.from_dict(self.cfg.limits_for(feed))
        st = safety.load(feed.id)
        safety.record_run_start(st)
        try:
            platform = platforms.get(feed.platform)
        except KeyError as exc:
            safety.record_error(st, str(exc))
            return {"status": "error", "error": str(exc)}

        ctx = self._context(feed, limits)
        try:
            ctx.ensure_browser()
            logged_in = platform.check_login(ctx)
            safety.record_login(st, logged_in)
            if not logged_in:
                self.log(f"[{feed.id}] 缺少登录 cookie → 标记 needs_login，跳过采集（不重试）")
                return {"status": STATUS_NEEDS_LOGIN,
                        "hint": f"先跑：python -m harvest login --feed {feed.id}"}

            result = platform.fetch(ctx, feed.target, max_items=limits.max_items_per_run)
            added = safety.merge_items(st, result.items)
            safety.record_success(st, new_items=added)
            path = self.write_feed_output(feed, safety=safety, st=st)
            self.log(f"[{feed.id}] 成功：新增 {added} 条，共 {len(st.items)} 条 → {path.name}")
            return {"status": "ok", "new_items": added, "total_items": len(st.items),
                    "output": str(path), "meta": result.meta}
        except LoginRequired as exc:
            safety.record_login(st, False)
            self.log(f"[{feed.id}] 登录态失效：{exc}")
            return {"status": STATUS_NEEDS_LOGIN, "error": str(exc),
                    "hint": f"重新登录：python -m harvest login --feed {feed.id}"}
        except ChallengeDetected as exc:
            status = safety.record_block(st)
            self.log(f"[{feed.id}] 疑似被拦 → {status}：{exc}")
            return {"status": status, "error": str(exc),
                    "hint": "已进入冷却/停机；确认没被风控后可 `python -m harvest reset --feed ...`"}
        except BridgeError as exc:
            if exc.is_blocking:
                status = safety.record_block(st)
                self.log(f"[{feed.id}] bridge 报告被拦 → {status}：{exc}")
                return {"status": status, "error": f"{exc.code}: {exc}"}
            safety.record_error(st, f"{exc.code}: {exc}")
            self.log(f"[{feed.id}] bridge 错误：{exc.code}: {exc}")
            return {"status": "error", "error": f"{exc.code}: {exc}",
                    "hint": exc.hint}
        except Exception as exc:  # noqa: BLE001 —— 任何异常都要落状态，不能让一次失败留在内存里
            safety.record_error(st, f"{type(exc).__name__}: {exc}")
            self.log(f"[{feed.id}] 采集失败：{type(exc).__name__}: {exc}")
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    # ---- 登录与检查 ----

    def login(self, feed_id: str, *, timeout_s: float = 900.0) -> dict:
        """打开该平台的登录页，等人扫码/输密码；cookie 一出现就收工。"""
        feed = self._feed(feed_id)
        platform = platforms.get(feed.platform)
        limits = Limits.from_dict(self.cfg.limits_for(feed))
        safety = self._safety(feed)
        st = safety.load(feed.id)

        status = self.bridge.status(port=self.cfg.port)
        if not status.get("debug_port_open"):
            self.log(f"启动真实浏览器并打开登录页 {platform.login_url}")
            self.bridge.launch(port=self.cfg.port, browser=self.cfg.browser,
                               profile_mode="persistent", url=platform.login_url)
        else:
            # 开新标签页去登录页，不打扰已有标签
            self.bridge.call(2, "open", {"url": platform.login_url}, timeout_s=45)
        time.sleep(2.0)
        self.log(f"请在浏览器里完成 {platform.name} 登录；我会每 10 秒看一次 cookie，"
                 f"最长等 {int(timeout_s / 60)} 分钟……")
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            logged = platform.check_login(self._context(feed, limits))
            safety.record_login(st, logged)
            if logged:
                self.log(f"[{feed.id}] 登录成功（{', '.join(platform.login_cookie_names)} 已就位）")
                return {"feed": feed.id, "logged_in": True, "waited_s": round(timeout_s - (deadline - time.time()), 1)}
            time.sleep(10.0)
        return {"feed": feed.id, "logged_in": False, "timeout_s": timeout_s,
                "hint": "没等到登录。可以加长：python -m harvest login --feed ... --timeout 1800"}

    def check(self, feed_ids: list[str] | None = None) -> list[dict]:
        """只看登录态（读 cookie），不做任何页面导航。"""
        out = []
        for feed in self._select(feed_ids):
            platform = platforms.get(feed.platform)
            limits = Limits.from_dict(self.cfg.limits_for(feed))
            ctx = self._context(feed, limits)
            ctx.ensure_browser()
            logged = platform.check_login(ctx)
            safety = self._safety(feed)
            st = safety.load(feed.id)
            safety.record_login(st, logged)
            out.append({"feed": feed.id, "platform": platform.id,
                        "logged_in": logged, "login_cookies": list(platform.login_cookie_names)})
        return out

    # ---- 输出 ----

    def base_url(self) -> str:
        """产物里对外的基址（RSS 的 atom:link、OPML 的 xmlUrl、二维码都从它拼）。"""
        return resolve_base_url(self.cfg)

    def write_feed_output(self, feed: FeedConfig, *, safety: Safety | None = None,
                          st=None) -> Path:
        safety = safety or self._safety(feed)
        st = st or safety.load(feed.id)
        fmt = formats.get(feed.format)
        items = safety.items_sorted(st)[: Limits.from_dict(self.cfg.limits_for(feed)).keep_items]
        feed_url = f"{self.base_url()}/{feed.id}{fmt.file_ext}"
        return fmt.write(self.cfg.out_dir, feed_id=feed.id,
                         feed_cfg={"id": feed.id, "title": feed.channel_title(),
                                   "link": feed.link, "description": feed.description},
                         items=items, feed_url=feed_url)

    def refresh_index(self) -> dict:
        """重写 out/ 的产物：index.html、feeds.opml，以及手机侧三页（离线，不产生网络请求）。"""
        out_dir = Path(self.cfg.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        base_url = self.base_url()
        rows = []
        for feed in self.cfg.feeds:
            safety = self._safety(feed)
            st = safety.load(feed.id)
            fmt = formats.get(feed.format)
            keep = Limits.from_dict(self.cfg.limits_for(feed)).keep_items
            _will_run, reason = safety.should_run(st, enabled=feed.enabled)
            rows.append({"id": feed.id, "title": feed.channel_title(),
                         "platform": feed.platform, "format": feed.format,
                         "enabled": feed.enabled, "last_status": st.last_status,
                         "status": st.last_status, "reason": reason,
                         "needs_login": st.needs_login,
                         "last_success_at": st.last_success_at,
                         "items": len(st.items),
                         "ready": feed.enabled and (out_dir / f"{feed.id}{fmt.file_ext}").is_file(),
                         "url": f"{base_url}/{feed.id}{fmt.file_ext}",
                         "feed_items": [it.to_dict() for it in safety.items_sorted(st)[:keep]]})
        opml_rows = []
        for f in self.cfg.feeds:
            # OPML 是「导进来就订阅」的入口：关掉的、还没采出文件的都别写，
            # 否则外部阅读器导进来就是一条永久 404。
            if f.enabled and (out_dir / f"{f.id}{formats.get(f.format).file_ext}").is_file():
                opml_rows.append({"id": f.id, "title": f.channel_title(), "link": f.link})
        # OPML 里写**相对**地址（xmlUrl="zhihu-xxx.xml"），不写任何具体主机：
        # 消费侧的 myFeed 会按用户填的 PC 地址重基（见 myfeed/feedreader/data/RelayRules.kt
        # 的 rebaseUrl，相对写法走 join 那条分支），PC 本机浏览器导入则按 OPML 自身地址解析。
        # 反过来把局域网 IP 写死进 OPML 才是真 bug —— 那边填 mDNS 名、这边 DHCP 换 IP 都会错。
        (out_dir / "feeds.opml").write_text(
            export_opml(opml_rows, base_url=""),
            encoding="utf-8")
        (out_dir / "index.html").write_text(_render_index(rows), encoding="utf-8")

        pages = render_pages(base_url=base_url, feeds=rows, warnings=_base_warnings(base_url, rows))
        written = {}
        for name, content in pages.items():
            (out_dir / name).write_text(content, encoding="utf-8")
            written[name] = str(out_dir / name)
        return {"index": str(out_dir / "index.html"), "opml": str(out_dir / "feeds.opml"),
                "base_url": base_url, "pages": written,
                "subscribe": str(out_dir / "subscribe.html")}

    def _select(self, feed_ids: list[str] | None) -> list[FeedConfig]:
        if not feed_ids:
            return list(self.cfg.feeds)
        return [self._feed(fid) for fid in feed_ids]


def _base_warnings(base_url: str, rows: list[dict]) -> list[str]:
    """界面顶部的黄条：把「扫了也没用」的情况先说破。"""
    from .formats.portal import qr_svg
    warnings = []
    if LOOPBACK in base_url or "localhost" in base_url:
        warnings.append(f"对外基址是回环地址（{base_url}），手机扫码打不开。"
                        "把 feeds.json 的 serve_base_url 留 auto 并确认本机连着 WiFi，"
                        "或直接写这台电脑的局域网 IP。")
    if not qr_svg("probe"):
        warnings.append("没装 qrcode，二维码已降级成文字地址："
                        "python -m pip install qrcode（SVG 生成不需要 Pillow）。")
    if rows and not any(r["ready"] for r in rows):
        warnings.append("还没有就绪的源：enabled 为 true 且 out/ 里有对应 XML 文件之后才会出二维码。")
    return warnings


def _render_index(rows: list[dict]) -> str:
    import html
    trs = []
    for r in rows:
        badge = "✅" if r["last_status"] == "ok" else ("🔒" if r["last_status"] == "needs_login" else "⏸")
        trs.append(
            f"<tr><td>{html.escape(r['title'])}</td>"
            f"<td>{html.escape(r['platform'])}</td>"
            f"<td>{badge} {html.escape(r['last_status'])}</td>"
            f"<td>{r['items']}</td>"
            f"<td><a href=\"{html.escape(r['url'])}\">{html.escape(r['id'])}.xml</a></td></tr>")
    return ("<!doctype html><meta charset=\"utf-8\"><title>crawlbase harvest</title>"
            "<style>body{font-family:system-ui;max-width:760px;margin:40px auto;color:#222}"
            "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;"
            "padding:8px;text-align:left}h1{font-size:20px}</style>"
            "<h1>crawlbase harvest — RSS 订阅</h1>"
            "<p>OPML 一键导入：<a href=\"feeds.opml\">feeds.opml</a></p>"
            "<table><tr><th>订阅</th><th>平台</th><th>状态</th><th>条数</th><th>RSS</th></tr>"
            + "".join(trs) + "</table>")
