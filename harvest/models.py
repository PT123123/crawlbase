"""跨平台统一的条目模型 —— 平台适配器的产出、输出格式器的输入。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class FeedItem:
    """一条可进 RSS 的内容。字段尽量冗余，让格式器不必回头理解平台语义。"""

    guid: str                    # 全局唯一且稳定（通常是平台内容 ID 或规范化 URL）
    url: str                     # 人看的链接
    title: str = ""
    author: str = ""
    published_at: float | None = None   # epoch 秒；拿不到时间就 None（格式器会兜底）
    content_html: str = ""
    content_text: str = ""
    image_url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)   # 平台私有字段（点赞数等），RSS 不直接用

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FeedItem":
        known = {f for f in cls.__dataclass_fields__}  # noqa: C416 —— 兼容老状态文件多出的键
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class PlatformResult:
    """平台一次采集的结果：条目 + 给运行器看的元信息。"""

    items: list[FeedItem]
    meta: dict[str, Any] = field(default_factory=dict)
    #: meta 约定键：
    #:   challenge=True  —— 页面像是被拦/验证码/风控墙（触发熔断）
    #:   notes=[...]     —— 供排障的人类可读说明


class LoginRequired(RuntimeError):
    """登录态缺失。运行器会把它标成 needs_login，绝不重试轰炸。"""


class ChallengeDetected(RuntimeError):
    """页面出现风控/验证特征。运行器会熔断冷却，而不是继续请求。"""
