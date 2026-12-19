"""平台适配器基类与采集上下文。

新平台接入方式：在 platforms/ 下新建模块，定义一个 BasePlatform 子类并以
`PLATFORM = MyPlatform()` 结尾，运行器会自动发现（见 registry.py）。
"""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from typing import Callable

from ..bridge_client import BridgeClient, BridgeError
from ..models import FeedItem, PlatformResult


class ScrapeContext:
    """一次采集会话的环境：bridge 客户端、人类节奏停顿、日志。"""

    def __init__(self, bridge: BridgeClient, *, port: int = 9222, browser: str = "auto",
                 step_delay: tuple[float, float] = (3.0, 8.0), log: Callable[[str], None] | None = None):
        self.bridge = bridge
        self.port = port
        self.browser = browser
        self.step_delay = step_delay
        self.log = log or (lambda msg: None)
        self._launched = False

    def sleep(self, lo: float | None = None, hi: float | None = None) -> float:
        seconds = random.uniform(
            self.step_delay[0] if lo is None else lo,
            self.step_delay[1] if hi is None else hi,
        )
        time.sleep(seconds)
        return seconds

    def ensure_browser(self) -> dict:
        """确认调试浏览器在线，不在则按 persistent profile 启动（首次需人工登录）。"""
        status = self.bridge.status(port=self.port)
        if status.get("debug_port_open"):
            self._launched = True
            return status
        self.log(f"调试端口 {self.port} 未开，启动真实浏览器（browser={self.browser}）")
        data = self.bridge.launch(port=self.port, browser=self.browser, profile_mode="persistent")
        self._launched = True
        # 刚启动给页面一点稳定时间，像人刚坐下打开电脑
        self.sleep(2.0, 4.0)
        return data


class BasePlatform(ABC):
    """一个站点一个适配器。子类只关心「怎么取、怎么解析」，节奏与安全由运行器管。"""

    id: str = "base"                  # feeds.json 里的 platform 字段
    name: str = "Base"
    domains: list[str] = []           # 用于 cookie 过滤与归属判断
    login_cookie_names: tuple[str, ...] = ()   # 这些 cookie 存在即视为已登录
    login_url: str = ""
    supported_target_types: tuple[str, ...] = ("user",)

    # ---- 登录态 ----

    def cookie_urls(self) -> list[str]:
        return [f"https://{d}" for d in self.domains]

    def check_login(self, ctx: ScrapeContext) -> bool:
        """只读 cookie（不看值），判断登录态。不发页面请求。"""
        cookies = ctx.bridge.cookies(port=ctx.port, urls=self.cookie_urls(), include_values=False)
        names = {c.get("name") for c in cookies if c.get("value")}
        hit = [n for n in self.login_cookie_names if n in names]
        ctx.log(f"[{self.id}] 登录态 cookie 命中：{hit or '无'}（共 {len(cookies)} 枚）")
        return bool(hit)

    # ---- 采集 ----

    @abstractmethod
    def profile_url(self, target: dict) -> str:
        """把 feeds.json 里的 target 翻译成页面 URL。"""

    @abstractmethod
    def fetch(self, ctx: ScrapeContext, target: dict, *, max_items: int = 20) -> PlatformResult:
        """执行一次采集。实现要求：
        - 单次导航一页为主，滚动次数保守（由 target/limits 控制）；
        - 发现风控特征时抛 ChallengeDetected，别自己吞掉；
        - 登录墙时抛 LoginRequired。
        """

    # ---- 给子类的工具 ----

    @staticmethod
    def run_sequence(ctx: ScrapeContext, steps: list[dict], *, timeout_s: float = 90.0) -> list[dict]:
        try:
            return ctx.bridge.sequence(steps, port=ctx.port, timeout_s=timeout_s)
        except BridgeError as exc:
            if exc.is_blocking:
                from ..models import ChallengeDetected
                raise ChallengeDetected(f"bridge 报告被拦：{exc}") from exc
            raise

    @staticmethod
    def validate_target(target: dict) -> None:
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError(f"target 必须是形如 {{\"type\": \"user\", \"id\": \"...\"}} 的对象，收到 {target!r}")


def parse_iso8601(value: str | None) -> float | None:
    """'2026-09-25T08:30:00.000Z' → epoch 秒。解析失败返回 None，不让时间字段弄崩采集。"""
    if not value:
        return None
    try:
        from datetime import datetime, timezone
        v = value.strip().replace("Z", "+00:00")
        return datetime.fromisoformat(v).timestamp()
    except (ValueError, TypeError):
        return None


__all__ = ["BasePlatform", "ScrapeContext", "FeedItem", "PlatformResult", "parse_iso8601"]
