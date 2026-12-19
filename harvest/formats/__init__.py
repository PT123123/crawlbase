"""formats 包 —— 输出格式注册表（发现规则同 platforms）。"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

from .base import BaseFormat  # noqa: F401 (re-export)

_PRIVATE_MODULES = {"base", "opml"}

_cache: dict[str, BaseFormat] | None = None


def discover(force: bool = False) -> dict[str, BaseFormat]:
    global _cache
    if _cache is not None and not force:
        return _cache
    found: dict[str, BaseFormat] = {}
    pkg_dir = Path(__file__).resolve().parent
    for mod in pkgutil.iter_modules([str(pkg_dir)]):
        if mod.name.startswith("_") or mod.name in _PRIVATE_MODULES:
            continue
        try:
            module = importlib.import_module(f"{__name__}.{mod.name}")
        except Exception as exc:  # noqa: BLE001
            import sys
            print(f"[harvest] 格式模块 {mod.name} 导入失败：{exc}", file=sys.stderr)
            continue
        fmt = getattr(module, "FORMAT", None)
        if isinstance(fmt, BaseFormat):
            found[fmt.id] = fmt
    _cache = found
    return found


def get(format_id: str) -> BaseFormat:
    found = discover()
    if format_id not in found:
        raise KeyError(f"没有叫 {format_id!r} 的输出格式。可用：{', '.join(sorted(found)) or '（无）'}")
    return found[format_id]


def available() -> list[str]:
    return sorted(discover())
