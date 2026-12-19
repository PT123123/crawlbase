"""第四档的引擎层：三个「标准、不伪装」后端。

| 引擎 | 依赖 | 说明 |
| --- | --- | --- |
| `playwright`（默认） | playwright | 开发效率最高，自动等待最省心 |
| `selenium` | selenium (+Selenium Manager 自动配 driver) | 生态最广，老项目迁移友好 |
| `puppeteer` | Node + puppeteer | 需要 Node 侧生态时用 |

第四档**刻意不做伪装**：headless 默认开、启动参数保留框架默认值、不注入任何补丁。
它服务的是「反爬弱的站点 / 内部系统 / 快速原型」——要伪装请用第三档。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from common.browsers import (
    find_system_browser,
    normalize_name,
    playwright_launch_binary,
)
from common.errors import BadRequest, CrawlError, MissingDependency
from common.pwfamily import PlaywrightFamilySession
from common.registry import REPO_ROOT
from common.selenium_core import SeleniumCoreSession
from common.session import BaseSession

_has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731

ENGINE_ORDER = ["playwright", "selenium", "puppeteer", "requests-html"]
NODE_DIR = REPO_ROOT / "tier4_standard_automation" / "node"


def available_engines() -> dict[str, bool]:
    return {
        "playwright": _has("playwright"),
        "selenium": _has("selenium"),
        "puppeteer": bool(shutil.which("node")) and (NODE_DIR / "node_modules" / "puppeteer").is_dir(),
        "node": bool(shutil.which("node") or os.environ.get("NODE_BIN")),
    }


def pick_engine(requested: str | None) -> str:
    avail = available_engines()
    if requested and requested not in ("auto", "", None):
        key = requested.lower()
        if key not in avail:
            raise BadRequest(f"未知引擎 {requested!r}", hint=f"可选：playwright | selenium | puppeteer")
        if not avail[key]:
            hint = {
                "playwright": "pip install playwright && playwright install chromium",
                "selenium": "pip install selenium",
                "puppeteer": f"cd {NODE_DIR} && npm install",
            }.get(key, f"pip install {key}")
            raise MissingDependency(f"{key} 没装或不完整", hint=hint, detail={"tier": "tier4"})
        return key
    for name in ("playwright", "selenium", "puppeteer"):
        if avail.get(name):
            return name
    raise MissingDependency("第四档没有可用引擎", hint="pip install playwright selenium")


def _proxy_arg(proxy: Any) -> Any:
    return {"server": proxy} if isinstance(proxy, str) else proxy


# --------------------------------------------------------------------------- #
# 1. Playwright（标准用法）
# --------------------------------------------------------------------------- #

class PlaywrightSession(PlaywrightFamilySession):
    """标准 Playwright。headless 默认开，不做任何隐藏。"""

    backend = "playwright-standard"

    def __init__(self, **kw: Any):
        super().__init__(module="playwright", **kw)

    def launch(self, **kw: Any) -> "PlaywrightSession":
        kw.setdefault("headless", True)
        kw.setdefault("stealth_js", False)
        # 这些是本档 actions 层统一传下来的键，pwfamily 不认，先摘出来
        kw.pop("page_load_timeout", None)
        prefer = normalize_name(kw.pop("browser", None))
        # 优先系统真实浏览器（channel），其次可执行文件，最后自带 Chromium
        if not kw.get("channel") and not kw.get("executable_path"):
            kw.update(playwright_launch_binary(prefer))
        kw.pop("profile_directory", None)
        user_dir = kw.pop("user_data_dir", None)
        super().launch(user_data_dir=user_dir, **kw)
        if prefer and prefer not in ("auto", None, "chromium"):
            self.launch_info["requested_browser"] = prefer
        self.launch_info["note"] = "标准模式：未做任何反检测处理"
        return self


# --------------------------------------------------------------------------- #
# 2. Selenium（标准用法）
# --------------------------------------------------------------------------- #

class SeleniumSession(SeleniumCoreSession):
    """原生 Selenium。driver 由 Selenium Manager 自动准备（selenium>=4.6）。"""

    backend = "selenium"

    def launch(self, *, headless: bool = True, browser: str = "auto",
               executable_path: str | None = None, proxy: Any = None,
               user_data_dir: str | None = None, args: list[str] | None = None,
               viewport: dict | None = None, url: str | None = None,
               page_load_timeout: float | None = None, **_: Any) -> "SeleniumSession":
        if not _has("selenium"):
            raise MissingDependency("selenium", hint="pip install selenium", detail={"tier": "tier4"})

        got = find_system_browser(browser)
        name, exe = (got[0], str(got[1])) if got else ("chrome", None)
        if executable_path:
            exe, name = executable_path, "custom"

        from selenium import webdriver  # type: ignore

        try:
            if name in ("edge",):
                from selenium.webdriver.edge.options import Options as EdgeOptions
                from selenium.webdriver.edge.service import Service as EdgeService

                opts = EdgeOptions()
                extra = opts
                service = EdgeService()
            else:
                from selenium.webdriver.chrome.options import Options as ChromeOptions
                from selenium.webdriver.chrome.service import Service as ChromeService

                opts = ChromeOptions()
                extra = opts
                service = ChromeService()
        except ImportError as exc:  # pragma: no cover
            raise MissingDependency("selenium 的浏览器驱动支持",
                                    hint="pip install selenium") from exc

        if headless:
            extra.add_argument("--headless=new")
        if exe:
            extra.binary_location = exe
        if proxy:
            extra.add_argument(f"--proxy-server={proxy if isinstance(proxy, str) else proxy.get('server')}")
        if user_data_dir:
            Path(user_data_dir).mkdir(parents=True, exist_ok=True)
            extra.add_argument(f"--user-data-dir={user_data_dir}")
        for a in args or []:
            extra.add_argument(a)

        driver_cls = webdriver.Edge if name == "edge" else webdriver.Chrome
        try:
            self.driver = driver_cls(service=service, options=extra)
        except Exception as exc:  # noqa: BLE001
            raise CrawlError(
                f"Selenium 启动失败：{type(exc).__name__}: {exc}",
                code="BROWSER_NOT_FOUND",
                hint="确认装了 Chrome/Edge；Selenium 4.6+ 会自动下载匹配的 driver",
            ) from exc

        self.driver.set_page_load_timeout(page_load_timeout or self.timeout)
        if viewport:
            self.driver.set_window_size(int(viewport.get("width", 1280)),
                                        int(viewport.get("height", 800)))
        self.launch_info = {"engine": "selenium", "browser": name, "binary": exe,
                            "headless": headless, "note": "标准模式：未做任何反检测处理"}
        if url:
            self.navigate(url)
        return self


# --------------------------------------------------------------------------- #
# 3. Puppeteer（Node 子进程）
# --------------------------------------------------------------------------- #

class PuppeteerSession(BaseSession):
    """通过常驻 Node 子进程驱动 Puppeteer，用 JSON Lines 通信。

    为什么要起常驻进程：每次操作都重启 Node + Chromium 太慢；
    常驻之后第一次 launch 之后所有操作都是毫秒级。
    """

    backend = "puppeteer"

    def __init__(self, *, timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._id = 0
        self.launch_info: dict[str, Any] = {}

    # ---- RPC ----
    def _node(self) -> str:
        return os.environ.get("NODE_BIN") or shutil.which("node") or "node"

    def _start(self) -> None:
        runner = NODE_DIR / "puppeteer_runner.js"
        if not runner.is_file():
            raise MissingDependency("tier4 的 puppeteer_runner.js 缺失",
                                    hint=f"确认 {runner} 存在")
        if not (NODE_DIR / "node_modules").is_dir():
            raise MissingDependency(
                "puppeteer 依赖未安装",
                hint=f"cd {NODE_DIR} && npm install   # 可用 npm --registry=https://registry.npmmirror.com install",
                detail={"tier": "tier4", "node_dir": str(NODE_DIR)},
            )
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        self.proc = subprocess.Popen(
            [self._node(), str(runner)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(NODE_DIR), text=True, encoding="utf-8", bufsize=1,
            creationflags=creationflags,
        )
        hello = self._rpc("ping", {}, timeout=20)
        if not hello.get("ok"):
            raise CrawlError(f"Node runner 启动异常：{hello}", code="RUNTIME_ERROR")

    def _rpc(self, op: str, args: dict, *, timeout: float | None = None) -> dict:
        if self.proc is None or self.proc.poll() is not None:
            raise CrawlError("Node runner 未运行", code="SESSION_NOT_FOUND", hint="先调用 launch")
        with self._lock:
            self._id += 1
            mid = self._id
            payload = json.dumps({"id": mid, "op": op, "args": args}, ensure_ascii=False)
            assert self.proc.stdin is not None
            self.proc.stdin.write(payload + "\n")
            self.proc.stdin.flush()

            deadline = time.monotonic() + (timeout or self.timeout)
            assert self.proc.stdout is not None
            while time.monotonic() < deadline:
                line = self.proc.stdout.readline()
                if not line:
                    err = ""
                    if self.proc.stderr is not None:
                        err = self.proc.stderr.read()[:2000]
                    raise CrawlError(f"Node runner 提前退出：{err}", code="RUNTIME_ERROR")
                try:
                    resp = json.loads(line)
                except ValueError:
                    continue
                if resp.get("id") == mid:
                    if not resp.get("ok"):
                        raise CrawlError(f"puppeteer {op} 失败：{resp.get('error')}",
                                         code=resp.get("code", "RUNTIME_ERROR"))
                    return {"ok": True, "result": resp.get("result")}
            raise CrawlError(f"puppeteer {op} 超时", code="TIMEOUT")

    # ---- 接口 ----
    def launch(self, *, headless: bool = True, executable_path: str | None = None,
               args: list[str] | None = None, proxy: Any = None,
               viewport: dict | None = None, user_data_dir: str | None = None,
               url: str | None = None, browser: str = "auto", **_: Any) -> "PuppeteerSession":
        if not shutil.which(self._node()):
            raise MissingDependency("node", hint="安装 Node.js 18+", detail={"tier": "tier4"})
        self._start()
        res = self._rpc("launch", {
            "headless": headless, "executablePath": executable_path, "args": args or [],
            "proxy": proxy, "viewport": viewport or {"width": 1280, "height": 800},
            "userDataDir": user_data_dir,
        }, timeout=60)
        self.launch_info = {"engine": "puppeteer", "headless": headless,
                            "browser_version": (res["result"] or {}).get("version"),
                            "note": "标准模式：未做任何反检测处理"}
        if url:
            self.navigate(url)
        return self

    def open(self, **kw: Any) -> "PuppeteerSession":
        if kw.get("url"):
            self.navigate(str(kw["url"]))
        return self

    def close(self) -> None:
        try:
            if self.proc is not None and self.proc.poll() is None:
                self._rpc("close", {}, timeout=10)
        except Exception:
            pass
        finally:
            if self.proc is not None:
                with __import__("contextlib").suppress(Exception):
                    self.proc.terminate()
                with __import__("contextlib").suppress(Exception):
                    self.proc.wait(timeout=5)
            self.proc = None

    def version(self) -> dict:
        return {"engine": "puppeteer", **self.launch_info}

    def list_targets(self) -> list[dict]:
        r = self._rpc("targets", {})["result"] or []
        return r

    def pick_page(self, *, url_contains=None, title_contains=None, index=0,
                  create=False, new_url="about:blank") -> dict:
        if create:
            self._rpc("newPage", {"url": new_url})
        return {"id": "main", "url": self.eval("location.href"), "title": self.eval("document.title")}

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        r = self._rpc("goto", {"url": url, "waitUntil": wait_until},
                      timeout=float(self.timeout + 30))["result"] or {}
        return {"url": r.get("url", url), "status": r.get("status"), "waited": wait_until,
                "title": self.eval("document.title")}

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        return self._rpc("eval", {"expression": expression})["result"]

    def content(self, *, selector=None, outer=True) -> str:
        if selector:
            val = self._rpc("eval", {"expression":
                           f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                           f" return e ? e.{'outerHTML' if outer else 'innerHTML'} : null; }})()"})["result"]
            if val is None:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return val
        return self._rpc("content", {})["result"]

    def screenshot(self, *, full_page=False, selector=None, fmt="png") -> bytes:
        import base64

        r = self._rpc("screenshot", {"fullPage": full_page, "selector": selector,
                                     "type": fmt}, timeout=float(self.timeout + 20))["result"] or {}
        return base64.b64decode(r["data"])

    def get_cookies(self, *, urls=None, include_values=True) -> list[dict]:
        cookies = self._rpc("cookies", {})["result"] or []
        if not include_values:
            cookies = [{**c, "value": f"<{len(str(c.get('value', '')))} chars>"} for c in cookies]
        return cookies

    def set_cookies(self, cookies: list[dict]) -> int:
        return int(self._rpc("setCookies", {"cookies": cookies})["result"] or 0)

    def storage(self, kind="local", *, action="dump", key=None, value=None) -> Any:
        store = "localStorage" if kind == "local" else "sessionStorage"
        if action == "dump":
            return self.eval(f"Object.fromEntries(Object.entries({store}))")
        if action == "get":
            return self.eval(f"{store}.getItem({json.dumps(key or '')})")
        if action == "set":
            self.eval(f"{store}.setItem({json.dumps(key or '')}, {json.dumps(value or '')})")
            return True
        if action == "remove":
            self.eval(f"{store}.removeItem({json.dumps(key or '')})")
            return True
        if action == "clear":
            self.eval(f"{store}.clear()")
            return True
        raise BadRequest(f"storage action 不支持 {action!r}")

    def click(self, *, selector=None, x=None, y=None, button="left", clicks=1, mode="auto") -> dict:
        if selector:
            self._rpc("click", {"selector": selector, "button": button, "clickCount": clicks},
                      timeout=float(self.timeout + 10))
            return {"mode": "puppeteer", "selector": selector, "clicks": clicks}
        if x is not None and y is not None:
            self._rpc("mouseClick", {"x": float(x), "y": float(y), "button": button,
                                     "clickCount": clicks})
            return {"mode": "mouse", "at": [x, y]}
        raise BadRequest("click 需要 selector 或 x/y")

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        if selector:
            if clear:
                self._rpc("eval", {"expression":
                          f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                          " if (e && 'value' in e) e.value = ''; }})()"})
            self._rpc("type", {"selector": selector, "text": text, "delay": delay_ms},
                      timeout=float(self.timeout + 20))
            return {"mode": "puppeteer", "chars": len(text), "selector": selector}
        self._rpc("keyboardType", {"text": text, "delay": delay_ms})
        return {"mode": "keyboard", "chars": len(text)}

    def press_key(self, keys: str) -> dict:
        self._rpc("press", {"keys": keys})
        return {"combo": keys}

    def scroll(self, *, delta_y=0, delta_x=0, selector=None, x=None, y=None) -> dict:
        self._rpc("scroll", {"deltaX": delta_x, "deltaY": delta_y, "selector": selector})
        return {"delta_y": delta_y, "delta_x": delta_x}

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        r = self._rpc("waitForFunction", {"expression": expression, "timeout": int(timeout * 1000)},
                      timeout=float(timeout + 5))["result"]
        return r

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        try:
            self._rpc("waitForSelector", {"selector": selector, "timeout": int(timeout * 1000),
                                          "state": state}, timeout=float(timeout + 5))
            return True
        except CrawlError:
            return False

    def pdf(self, *, landscape: bool = False) -> bytes:
        import base64

        r = self._rpc("pdf", {"landscape": landscape}, timeout=float(self.timeout + 30))["result"] or {}
        return base64.b64decode(r["data"])

    def frames(self) -> list[dict]:
        return self._rpc("frames", {})["result"] or []

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self._rpc("viewport", {"width": width, "height": height, "deviceScaleFactor": dsf})
        return {"width": width, "height": height}

    def fingerprint(self) -> dict:
        return self.eval(r"""(() => ({
            userAgent: navigator.userAgent, webdriver: navigator.webdriver,
            platform: navigator.platform, languages: navigator.languages,
            timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
            viewport: {w: innerWidth, h: innerHeight},
            plugins: Array.from(navigator.plugins).map(p => p.name),
            hasChrome: !!window.chrome,
            automationArtifacts: Object.keys(window).filter(k =>
                /^(cdc_|\$cdc_|_phantom|__nightmare|__selenium|__webdriver|__playwright|__pw_)/.test(k)),
        }))()""")


# --------------------------------------------------------------------------- #
# 工厂
# --------------------------------------------------------------------------- #

_ENGINES: dict[str, type[BaseSession]] = {
    "playwright": PlaywrightSession,
    "selenium": SeleniumSession,
    "puppeteer": PuppeteerSession,
}


def make_session(engine: str | None = None, *, timeout: float = 30.0) -> BaseSession:
    return _ENGINES[pick_engine(engine)](timeout=timeout)
