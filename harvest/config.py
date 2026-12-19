"""feeds.json 的加载与校验。

路径解析优先级：CLI --xxx > 环境变量 HARVEST_* > 仓库默认值。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PKG_ROOT.parent

DEFAULT_CONFIG_PATH = PKG_ROOT / "config" / "feeds.json"
DEFAULT_STATE_DIR = PKG_ROOT / "state"
DEFAULT_OUT_DIR = PKG_ROOT / "out"

#: 采集只允许第 2 档：真人浏览器 + 真人登录态，指纹与日常上网完全一致。
#: 这是保号红线 —— 想加别的档位必须同时改这里的白名单和文档。
ALLOWED_TIERS = (2,)

ALLOWED_FORMATS = ("rss",)


class ConfigError(ValueError):
    """feeds.json 不合法。message 里直接说清哪一条怎么改。"""


@dataclass
class FeedConfig:
    id: str
    platform: str
    target: dict
    format: str = "rss"
    tier: int = 2
    enabled: bool = True
    title: str = ""
    link: str = ""
    description: str = ""
    limits: dict = field(default_factory=dict)   # 覆盖全局 limits 的字段

    def channel_title(self) -> str:
        return self.title or self.id


@dataclass
class HarvestConfig:
    path: Path
    browser: str = "auto"
    port: int = 9222
    state_dir: Path = DEFAULT_STATE_DIR
    out_dir: Path = DEFAULT_OUT_DIR
    serve_port: int = 8099
    #: 对外基址：auto=自动探测局域网 IPv4；也可写 192.168.1.23 或 http://host:port
    serve_base_url: str = "auto"
    limits: dict = field(default_factory=dict)
    feeds: list[FeedConfig] = field(default_factory=list)

    def limits_for(self, feed: FeedConfig) -> dict:
        merged = {**self.limits, **feed.limits}
        return merged


def _resolve(p: str | Path | None, env_key: str, default: Path) -> Path:
    if p:
        return Path(p)
    env = os.environ.get(env_key)
    if env:
        return Path(env)
    return default


def load_config(path: str | Path | None = None, *,
                state_dir: str | Path | None = None,
                out_dir: str | Path | None = None) -> HarvestConfig:
    cfg_path = _resolve(path, "HARVEST_CONFIG", DEFAULT_CONFIG_PATH)
    if not cfg_path.is_file():
        raise ConfigError(
            f"配置文件不存在：{cfg_path}\n"
            f"请从 config/feeds.example.json 复制一份并填入目标。")
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{cfg_path} 不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{cfg_path} 顶层必须是对象")

    cfg = HarvestConfig(
        path=cfg_path,
        browser=str(raw.get("browser") or "auto"),
        port=int(raw.get("port") or 9222),
        state_dir=_resolve(state_dir, "HARVEST_STATE_DIR", DEFAULT_STATE_DIR),
        out_dir=_resolve(out_dir, "HARVEST_OUT_DIR", DEFAULT_OUT_DIR),
        serve_port=int(raw.get("serve_port") or 8099),
        # 优先级与路径那套一致：CLI --base-url > 环境变量 > feeds.json > 默认 auto
        serve_base_url=str(os.environ.get("HARVEST_BASE_URL")
                           or raw.get("serve_base_url") or "auto"),
        limits=dict(raw.get("limits") or {}),
        feeds=[],
    )

    feeds_raw = raw.get("feeds")
    if not isinstance(feeds_raw, list) or not feeds_raw:
        raise ConfigError("feeds 必须是非空数组（至少配一个 feed）")

    seen_ids: set[str] = set()
    for i, f in enumerate(feeds_raw):
        where = f"feeds[{i}]"
        if not isinstance(f, dict):
            raise ConfigError(f"{where} 必须是对象")
        fid = str(f.get("id") or "").strip()
        if not fid:
            raise ConfigError(f"{where}.id 缺失（要给 feed 起个唯一、稳定的英文名）")
        if fid in seen_ids:
            raise ConfigError(f"{where}.id={fid!r} 与前面的 feed 重复")
        seen_ids.add(fid)
        if fid != _safe_filename(fid):
            raise ConfigError(f"{where}.id={fid!r} 只允许字母/数字/点/横线/下划线（要用作文件名）")

        platform = str(f.get("platform") or "").strip()
        if not platform:
            raise ConfigError(f"{where}.platform 缺失")

        fmt = str(f.get("format") or "rss").strip()
        if fmt not in ALLOWED_FORMATS:
            raise ConfigError(f"{where}.format={fmt!r} 暂不支持（当前支持：{ALLOWED_FORMATS}）")

        tier = int(f.get("tier") or 2)
        if tier not in ALLOWED_TIERS:
            raise ConfigError(
                f"{where}.tier={tier} 不允许：保号模式下采集只能走第 2 档（真人浏览器），"
                f"允许的档位是 {ALLOWED_TIERS}")

        target = f.get("target")
        if not isinstance(target, dict) or not str(target.get("id") or "").strip():
            raise ConfigError(
                f"{where}.target 必须是 {{\"type\": \"user\", \"id\": \"...\"}}，"
                "id 是平台主页 URL 里的用户标识（见 README 的取法）")

        enabled = f.get("enabled")
        if enabled is None:
            # target.id 还是占位符时自动视为未启用，避免拿假 ID 去请求真实站点
            enabled = not _looks_placeholder(str(target.get("id")))

        cfg.feeds.append(FeedConfig(
            id=fid, platform=platform, target=dict(target), format=fmt, tier=tier,
            enabled=bool(enabled),
            title=str(f.get("title") or ""), link=str(f.get("link") or ""),
            description=str(f.get("description") or ""),
            limits=dict(f.get("limits") or {}),
        ))
    return cfg


_PLACEHOLDER_MARKS = ("xxx", "your", "here", "todo", "placeholder", "…", "...")


def _looks_placeholder(value: str) -> bool:
    v = value.lower()
    return any(m in v for m in _PLACEHOLDER_MARKS)


def _safe_filename(name: str) -> str:
    import re
    return name if re.fullmatch(r"[A-Za-z0-9_.-]+", name) else ""
