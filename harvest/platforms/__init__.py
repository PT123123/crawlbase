"""platforms 包 —— 适配器注册表。

发现规则：本目录下除 base/私有模块外的每个 .py，若暴露模块级变量
`PLATFORM`（BasePlatform 实例），就按 `PLATFORM.id` 注册。
新增平台 = 新建一个文件，不用改任何别处。
"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

from .base import BasePlatform, ScrapeContext, parse_iso8601  # noqa: F401 (re-export)

_PRIVATE_MODULES = {"base"}

_cache: dict[str, BasePlatform] | None = None


def discover(force: bool = False) -> dict[str, BasePlatform]:
    """扫描 platforms/ 目录，返回 {platform_id: 实例}。带缓存。"""
    global _cache
    if _cache is not None and not force:
        return _cache
    found: dict[str, BasePlatform] = {}
    pkg_dir = Path(__file__).resolve().parent
    for mod in pkgutil.iter_modules([str(pkg_dir)]):
        if mod.name.startswith("_") or mod.name in _PRIVATE_MODULES:
            continue
        try:
            module = importlib.import_module(f"{__name__}.{mod.name}")
        except Exception as exc:  # noqa: BLE001 —— 一个平台坏了不能拖累其他平台
            import sys
            print(f"[harvest] 平台模块 {mod.name} 导入失败：{exc}", file=sys.stderr)
            continue
        platform = getattr(module, "PLATFORM", None)
        if isinstance(platform, BasePlatform):
            if platform.id in found:
                import sys
                print(f"[harvest] 平台 id 重复：{platform.id}（{mod.name}），后者被忽略",
                      file=sys.stderr)
                continue
            found[platform.id] = platform
    _cache = found
    return found


def get(platform_id: str) -> BasePlatform:
    found = discover()
    if platform_id not in found:
        raise KeyError(f"没有叫 {platform_id!r} 的平台。可用：{', '.join(sorted(found)) or '（无）'}")
    return found[platform_id]


def available() -> list[str]:
    return sorted(discover())
