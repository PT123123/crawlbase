"""自动发现订阅目标 —— 登录态一到位，账号 id 和关注列表都不用人手抄。

为什么需要它：feeds.json 要人手填 `target.id`，而知乎的 url_token 恰恰是最难查的那串
字符（只出现在个人主页 URL 里）。浏览器里既然已经有登录态，「我是谁」就是
`/api/v4/me` 的一个字段、「我关注了谁」就是一个 followees 接口 —— 配置于是变成纯机械活。

分工（前一半离线可测，后一半才碰浏览器）：
- `feed_id_for` / `person_to_feed` / `merge_feeds`：候选人 → 能写进 feeds.json 的条目；
- `discover`：向平台适配器要候选人；
- `apply_to_config`：合并后原子写回配置文件。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import platforms
from .bridge_client import BridgeClient
from .config import ConfigError, load_config
from .models import LoginRequired
from .platforms.base import ScrapeContext
from .safety import Limits

#: 发现来源。self=只订自己，followees=订我关注的人，both=两者都要
SOURCE_SELF = "self"
SOURCE_FOLLOWEES = "followees"
SOURCE_BOTH = "both"
SOURCES = (SOURCE_SELF, SOURCE_FOLLOWEES, SOURCE_BOTH)

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def feed_id_for(platform_id: str, target_id: str) -> str:
    """稳定且能直接当文件名的 feed id。

    id 由 target 推导，所以同一个人反复 discover 只会更新同一条，不会越跑越多份。
    config 侧要求 id 只含字母/数字/点/横线/下划线，这里负责把别的字符换成横线。
    """
    slug = _UNSAFE.sub("-", str(target_id)).strip("-.")
    if not slug:
        slug = hashlib.sha1(str(target_id).encode("utf-8")).hexdigest()[:12]
    return f"{platform_id}-{slug}"[:80]


def person_to_feed(platform, person: dict) -> dict:
    """一个人 → 一条 feeds 条目（纯字典，不依赖 config 对象）。"""
    token = str(person.get("url_token") or "").strip()
    if not token:
        raise ValueError(f"发现结果里没有 url_token：{person!r}")
    name = str(person.get("name") or token).strip()
    via = str(person.get("discovered_via") or "")
    desc = {
        SOURCE_SELF: f"{name} 的{platform.name}回答更新（我自己）",
        SOURCE_FOLLOWEES: f"{name} 的{platform.name}回答更新（我关注的人）",
    }.get(via, f"{name} 的{platform.name}更新")
    return {
        "id": feed_id_for(platform.id, token),
        "platform": platform.id,
        "target": {"type": "user", "id": token},
        "format": "rss",
        "enabled": True,
        "title": f"{platform.name} · {name}",
        "link": platform.profile_url({"type": "user", "id": token}),
        "description": desc,
    }


def feeds_from_people(platform, people: list[dict]) -> list[dict]:
    return [person_to_feed(platform, p) for p in people]


def _key(feed: dict) -> tuple[str, str]:
    """同一个人就是同一个 feed：只认平台 + target.id，标题随时会被用户改掉。"""
    target = feed.get("target") or {}
    return str(feed.get("platform") or ""), str(target.get("id") or "")


def merge_feeds(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], int, int]:
    """把发现到的条目并进现有 feeds，返回 (新列表, 新增数, 更新数)。

    撞上同一个人时只补机器该管的字段（target/link/description），
    用户自己起过的标题保留；用户手动关掉过的订阅也不再擅自打开 ——
    「不想订这个人」是他在配置文件里表达的唯一途径。
    """
    out = [dict(f) for f in existing]
    index: dict[tuple[str, str], int] = {}
    for i, f in enumerate(out):
        index.setdefault(_key(f), i)

    added = updated = 0
    for feed in incoming:
        at = index.get(_key(feed))
        if at is None:
            index[_key(feed)] = len(out)
            out.append(dict(feed))
            added += 1
            continue
        cur = out[at]
        user_title = str(cur.get("title") or "")
        cur.update({k: feed[k] for k in ("target", "link", "description") if k in feed})
        if user_title and user_title != feed.get("title"):
            cur["title"] = user_title
        cur["enabled"] = cur.get("enabled", True) is not False
        updated += 1
    return out, added, updated


def unique_people(people: list[dict]) -> list[dict]:
    """按 url_token 去重，保序（自己排在前，来源标记才不会被覆盖）。"""
    seen: set[str] = set()
    out: list[dict] = []
    for p in people:
        token = str(p.get("url_token") or "")
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(p)
    return out


def discover(platform, ctx: ScrapeContext, *, source: str = SOURCE_BOTH,
             limit: int = 20) -> list[dict]:
    """向平台要候选人清单，每项都带 `discovered_via`。

    whoami 是必经的一步：followees 接口也要拿自己的 url_token 才能查。
    未登录在这里就抛 LoginRequired，别让上层拿一堆空列表当「他没关注谁」。
    """
    if source not in SOURCES:
        raise ValueError(f"--source 只能是 {SOURCES}，收到 {source!r}")
    if not (hasattr(platform, "whoami") and hasattr(platform, "followees")):
        raise ValueError(f"{platform.id} 还没实现自动发现（需要 whoami / followees）")

    ctx.ensure_browser()
    if not platform.check_login(ctx):
        raise LoginRequired(f"{platform.name} 未登录，先跑：python -m harvest login --feed <该平台的 feed>")

    me = platform.whoami(ctx)
    if not me:
        raise LoginRequired(f"{platform.name} 登录页拿不到自己的账号信息，cookie 可能已过期")
    me["discovered_via"] = SOURCE_SELF

    people: list[dict] = []
    if source in (SOURCE_SELF, SOURCE_BOTH):
        people.append(me)
    if source in (SOURCE_FOLLOWEES, SOURCE_BOTH):
        for p in platform.followees(ctx, me["url_token"], limit=limit):
            p["discovered_via"] = SOURCE_FOLLOWEES
            people.append(p)
    return unique_people(people)


def apply_to_config(cfg_path: str | Path, incoming: list[dict], *,
                    log=None) -> dict:
    """合并进 feeds.json 并原子写回。

    写之前先用真正的校验器读一遍临时文件 —— 配置坏掉会让后面每个命令都退出码 2，
    宁可在这里拒绝落盘。
    """
    path = Path(cfg_path)
    if not path.is_file():
        raise ConfigError(f"配置文件不存在：{path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} 顶层必须是对象")

    existing = raw.get("feeds") if isinstance(raw.get("feeds"), list) else []
    merged, added, updated = merge_feeds(existing, incoming)
    probe = path.with_suffix(".probe.json")
    probe.write_text(json.dumps({**raw, "feeds": merged}, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    try:
        load_config(probe)      # 校验：占位符、重复 id、非法字符都会在这里炸出来
    finally:
        try:
            os.remove(probe)
        except OSError:
            pass

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({**raw, "feeds": merged}, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    if log:
        log(f"[discover] 已写入 {path}：新增 {added} 条，更新 {updated} 条")
    return {"path": str(path), "added": added, "updated": updated,
            "total": len(merged), "at": time.time()}


def run_discovery(cfg, *, platform_id: str = "zhihu", source: str = SOURCE_BOTH,
                  limit: int = 20, apply: bool = False,
                  bridge: BridgeClient | None = None, log=None) -> dict:
    """CLI 的厚壳：组装上下文 → 发现 → 转条目 → 可选落盘。

    返回里没有采集结果：发现只负责让 feeds.json 变成能跑的样子。
    """
    platform = platforms.get(platform_id)
    limits = Limits.from_dict(cfg.limits)
    ctx = ScrapeContext(bridge or BridgeClient(), port=cfg.port, browser=cfg.browser,
                        step_delay=limits.step_delay_s, log=log or (lambda m: None))

    people = discover(platform, ctx, source=source, limit=limit)
    feeds = feeds_from_people(platform, people)
    result = {
        "platform": platform.id,
        "source": source,
        "self": next((p["url_token"] for p in people if p.get("discovered_via") == SOURCE_SELF), None),
        "people": [{"url_token": p["url_token"], "name": p.get("name"),
                    "via": p.get("discovered_via")} for p in people],
        "feeds": [{"id": f["id"], "title": f["title"], "target": f["target"]} for f in feeds],
    }
    if apply:
        result["written"] = apply_to_config(cfg.path, feeds, log=log)
    else:
        result["written"] = None
        result["hint"] = "确认无误后加 --apply 写进 feeds.json"
    return result
