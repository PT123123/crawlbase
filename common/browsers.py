"""浏览器探测（第二/三/四档共用）。

这里的取舍很明确：**优先使用系统里已经装好的真实浏览器**。

理由：
1. 指纹 —— 框架自带的 Chromium 与真实 Chrome/Edge 在版本号、编解码器、
   字体渲染、MediaCapabilities 上都存在可测差异；
2. 省事 —— 不必下载上百 MB，也不会因为 CDN 挂掉而卡住整条链路；
3. 第二档更是必须如此 —— 它的立身之本就是「这是用户的真浏览器」。
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .errors import CrawlError, MissingDependency

#: 代号 -> 可执行文件候选路径
CANDIDATES: dict[str, list[str]] = {
    "chrome": [
        r"{pf}\Google\Chrome\Application\chrome.exe",
        r"{pf86}\Google\Chrome\Application\chrome.exe",
        r"{la}\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        r"{pf86}\Microsoft\Edge\Application\msedge.exe",
        r"{pf}\Microsoft\Edge\Application\msedge.exe",
    ],
    "brave": [
        r"{pf}\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"{la}\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "vivaldi": [r"{la}\Vivaldi\Application\vivaldi.exe"],
    "opera": [r"{la}\Programs\Opera\opera.exe"],
    "chromium": [
        r"{la}\Chromium\Application\chrome.exe",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
    ],
}

#: Linux/macOS 上的补充路径
_EXTRA = {
    "chrome": ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
               "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "edge": ["/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable",
             "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
    "brave": ["/usr/bin/brave-browser", "/usr/bin/brave",
              "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"],
    "firefox": [r"{pf}\Mozilla Firefox\firefox.exe", "/usr/bin/firefox"],
}

#: 真实 profile 所在的「User Data」根目录
USER_DATA_DIRS: dict[str, list[str]] = {
    "chrome": [r"{la}\Google\Chrome\User Data"],
    "edge": [r"{la}\Microsoft\Edge\User Data"],
    "brave": [r"{la}\BraveSoftware\Brave-Browser\User Data"],
    "vivaldi": [r"{la}\Vivaldi\User Data"],
}

#: 偏好顺序：真实品牌浏览器优先，Chromium 兜底
DEFAULT_ORDER = ["chrome", "edge", "brave", "vivaldi", "opera", "chromium"]

#: 别名归一
_ALIASES = {
    "msedge": "edge", "microsoft-edge": "edge", "edge-chromium": "edge",
    "google-chrome": "chrome", "googlechrome": "chrome", "chrome-stable": "chrome",
    "brave-browser": "brave",
}


def _expand(p: str) -> str:
    return p.format(
        pf=os.environ.get("ProgramFiles", r"C:\Program Files"),
        pf86=os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        la=os.environ.get("LOCALAPPDATA", ""),
    )


def normalize_name(name: str | None) -> str | None:
    if not name:
        return None
    key = name.strip().lower()
    return _ALIASES.get(key, key)


def system_browsers() -> dict[str, str]:
    """返回 {代号: 可执行文件路径}，只含真实存在的。"""
    found: dict[str, str] = {}
    for name, paths in CANDIDATES.items():
        for raw in list(paths) + _EXTRA.get(name, []):
            p = _expand(raw)
            if Path(p).is_file():
                found[name] = p
                break
    return found


def find_system_browser(prefer: str | None = None) -> tuple[str, Path] | None:
    found = system_browsers()
    if not found:
        return None
    want = normalize_name(prefer)
    if want and want not in ("auto", None):
        if want in found:
            return want, Path(found[want])
        return None
    for name in DEFAULT_ORDER:
        if name in found:
            return name, Path(found[name])
    return None


def find_browser(prefer: str | None = None) -> tuple[str, Path]:
    """找浏览器，找不到就抛（第二档 launcher 用得到）。"""
    got = find_system_browser(prefer)
    if got:
        return got
    raise MissingDependency(
        f"本机没找到可用的 Chromium 系浏览器{'（偏好 ' + str(prefer) + '）' if prefer else ''}",
        hint="装一个 Chrome 或 Edge（第二档的 CDP 只支持 Chromium 系）。已探测："
             + json.dumps(system_browsers(), ensure_ascii=False),
    )


def real_user_data_dir(browser: str) -> Path | None:
    name = normalize_name(browser) or browser
    for p in USER_DATA_DIRS.get(name, []):
        cand = Path(_expand(p))
        if cand.is_dir():
            return cand
    return None


def playwright_bundled_chromium() -> Path | None:
    """Playwright 自己下载的 chromium 可执行文件（如果有）。"""
    roots: list[Path] = []
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env:
        roots.append(Path(env))
    la = os.environ.get("LOCALAPPDATA")
    if la:
        roots.append(Path(la) / "ms-playwright")
    roots.append(Path.home() / ".cache" / "ms-playwright")

    best: tuple[str, Path] | None = None
    for root in roots:
        if not root.is_dir():
            continue
        for d in root.iterdir():
            if not d.is_dir() or not d.name.startswith("chromium"):
                continue
            if d.name.startswith("chromium_headless_shell"):
                continue  # 只有 headless shell，用不上有头模式
            for exe in (d / "chrome-win" / "chrome.exe", d / "chrome-linux" / "chrome",
                        d / "chrome-mac" / "Chromium.app" / "Contents" / "MacOS" / "Chromium"):
                if exe.is_file() and (best is None or d.name > best[0]):
                    best = (d.name, exe)
    return best[1] if best else None


def playwright_launch_binary(prefer: str | None = None) -> dict:
    """给 Playwright / Patchright 的启动参数。

    优先 `channel`（'chrome'/'msedge'，Playwright 会去调系统里那个真实品牌浏览器，
    版本号和编解码器都天然对上）；其次是 `executable_path`（Brave 之类没有 channel 的）；
    最后才退到 Playwright 自带的 Chromium。
    """
    ch = playwright_channel(prefer)
    if ch:
        return {"channel": ch}
    got = find_system_browser(prefer)
    if got:
        return {"executable_path": str(got[1])}
    bundled = playwright_bundled_chromium()
    if bundled:
        return {"executable_path": str(bundled)}
    return {}


def resolve_executable(prefer: str | None = None, *, bundled_ok: bool = True,
                       explicit_path: str | None = None) -> tuple[str, str]:
    """最终决定用哪个二进制。返回 (来源说明, 路径)。

    优先级：显式指定 > 系统浏览器 > Playwright 自带 Chromium。
    """
    if explicit_path:
        p = Path(explicit_path)
        if not p.is_file():
            raise CrawlError(f"指定的浏览器路径不存在：{explicit_path}", code="BROWSER_NOT_FOUND")
        return "explicit", str(p)
    got = find_system_browser(prefer)
    if got:
        return f"system:{got[0]}", str(got[1])
    if bundled_ok:
        b = playwright_bundled_chromium()
        if b:
            return "playwright-bundled", str(b)
    raise MissingDependency(
        "没有可用的浏览器二进制",
        hint="装 Chrome/Edge；或跑 playwright install chromium"
             "（可设 PLAYWRIGHT_DOWNLOAD_HOST 指向国内镜像加速）",
    )


def playwright_channel(prefer: str | None = None) -> str | None:
    """Playwright 的 channel 参数：'chrome' / 'msedge' —— 拿到真实品牌浏览器。"""
    found = system_browsers()
    want = normalize_name(prefer)
    if want in ("chrome", "msedge"):
        key = "edge" if want == "msedge" else "chrome"
        return want if key in found else None
    if "chrome" in found:
        return "chrome"
    if "edge" in found:
        return "msedge"
    return None


def which(name: str) -> str | None:
    return shutil.which(name)
