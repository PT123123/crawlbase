"""能力注册表 —— 让其他 Agent 能先「问」再「调」。

`python bridge.py --capabilities` 会扫描各档目录下的 capability.json 汇总输出。
"""

from __future__ import annotations

import json
from pathlib import Path

#: 五档的目录名与代号，顺序即「拟人程度」降序
TIERS: list[tuple[int, str, str]] = [
    (1, "tier1_os_sim", "os-sim"),
    (2, "tier2_real_browser_cdp", "real-browser"),
    (3, "tier3_stealth_browser", "stealth-browser"),
    (4, "tier4_standard_automation", "standard-browser"),
    (5, "tier5_protocol", "protocol"),
]

REPO_ROOT = Path(__file__).resolve().parents[1]


def tier_dir(tier: int) -> Path:
    for num, dirname, _alias in TIERS:
        if num == tier:
            return REPO_ROOT / dirname
    raise KeyError(f"未知档位 {tier}")


def alias(tier: int) -> str:
    for num, _dirname, name in TIERS:
        if num == tier:
            return name
    raise KeyError(f"未知档位 {tier}")


def resolve_tier(token: str) -> int:
    """把 '3' / 'tier3' / 'stealth-browser' / 'stealth' 都解析成 3。"""
    t = token.strip().lower()
    if t.isdigit() and 1 <= int(t) <= 5:
        return int(t)
    for num, dirname, name in TIERS:
        if t in (name, dirname, dirname.split("_", 1)[1]):
            return num
    for num, _dirname, name in TIERS:
        if t and (name.startswith(t) or str(num) in t):
            return num
    raise KeyError(f"无法识别的档位 {token!r}，可选：1..5 或 {', '.join(a for _, _, a in TIERS)}")


def load_capability(tier: int) -> dict:
    f = tier_dir(tier) / "capability.json"
    if not f.is_file():
        return {"tier": tier, "_missing": str(f)}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"tier": tier, "_invalid_json": str(exc)}


def all_capabilities() -> list[dict]:
    return [load_capability(t) for t, _, _ in TIERS]


def cli_path(tier: int) -> Path:
    return tier_dir(tier) / "cli.py"


def available_locally(tier: int) -> dict:
    """粗粒度探测本机是否具备该档的核心依赖（不启动浏览器，快）。"""
    import importlib.util
    import shutil

    probes: dict[int, list[tuple[str, str]]] = {
        1: [("ctypes", "module"), ("pyautogui", "module"), ("PIL", "module")],
        2: [("websocket", "module"), ("playwright", "module")],
        3: [("nodriver", "module"), ("patchright", "module"), ("seleniumbase", "module")],
        4: [("playwright", "module"), ("selenium", "module")],
        5: [("curl_cffi", "module"), ("requests", "module")],
    }
    out: dict = {}
    for name, _ in probes.get(tier, []):
        out[name] = importlib.util.find_spec(name) is not None
    if tier in (2, 3, 4):
        out["browsers"] = {
            exe: bool(shutil.which(exe) or _exists(p))
            for exe, p in _browser_paths().items()
        }
    return out


def _exists(p: str) -> bool:
    from pathlib import Path as _P

    return _P(p).is_file()


def _browser_paths() -> dict[str, str]:
    import os

    la = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    return {
        "chrome": fr"{pf}\Google\Chrome\Application\chrome.exe",
        "chrome-x86": fr"{pf86}\Google\Chrome\Application\chrome.exe",
        "edge": fr"{pf86}\Microsoft\Edge\Application\msedge.exe",
        "edge64": fr"{pf}\Microsoft\Edge\Application\msedge.exe",
        "firefox": fr"{pf}\Mozilla Firefox\firefox.exe",
        "brave": fr"{pf}\BraveSoftware\Brave-Browser\Application\brave.exe",
        "chrome-local": fr"{la}\Google\Chrome\Application\chrome.exe",
    }
