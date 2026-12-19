"""第三档的引擎层：四个「深度伪装」后端，统一到 BaseSession 接口。

| 引擎 | 依赖 | 伪装思路 |
| --- | --- | --- |
| `patchright`（首选） | patchright | Playwright 的 fork，修掉 CDP 泄漏（`Runtime.enable` 之类），加 `--disable-blink-features` 之外的真泄漏 |
| `nodriver` | nodriver | 直接说 CDP，不经 ChromeDriver，不留 chromedriver 进程与端口特征 |
| `seleniumbase` | seleniumbase | UC 模式的 undetected-chromedriver 血统，修补 chromedriver 的已知特征位 |
| `camoufox` | camoufox | Firefox 分支，改底层指纹（可选，体积大） |
| `playwright+stealth_js` | playwright | 没装上面任何一个时的兜底：启动参数干净 + 注入指纹补丁脚本 |

选哪个由 `engine=auto` 按可用性决定；也可以显式指定。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any

from common.errors import BadRequest, CrawlError, MissingDependency
from common.pwfamily import PlaywrightFamilySession, load_playwright_module
from common.selenium_core import SeleniumCoreSession
from common.session import BaseSession

from . import browsers

_has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731

#: 引擎优先级（伪装强度优先）
ENGINE_ORDER = ["patchright", "nodriver", "seleniumbase", "camoufox", "playwright"]


def available_engines() -> dict[str, bool]:
    return {
        "patchright": _has("patchright"),
        "nodriver": _has("nodriver"),
        "seleniumbase": _has("seleniumbase"),
        "camoufox": _has("camoufox"),
        "playwright": _has("playwright"),
    }


def pick_engine(requested: str | None) -> str:
    avail = available_engines()
    if requested and requested not in ("auto", "", None):
        key = requested.lower()
        if key not in avail:
            raise BadRequest(f"未知引擎 {requested!r}", hint=f"可选：{', '.join(ENGINE_ORDER)}（auto）")
        if not avail[key]:
            raise MissingDependency(
                f"{key} 没装",
                hint=f"pip install -r tier3_stealth_browser/requirements.txt  # 或 pip install {key}",
            )
        return key
    for name in ENGINE_ORDER:
        if avail.get(name):
            return name
    raise MissingDependency("第三档没有任何可用引擎",
                            hint="pip install -r tier3_stealth_browser/requirements.txt")


def _default_binary(explicit: str | None, prefer: str | None) -> tuple[str | None, str | None]:
    """决定浏览器二进制：显式指定 > 系统浏览器。返回 (exe_or_None, 说明)。"""
    if explicit:
        return explicit, "explicit"
    got = browsers.find_system_browser(prefer)
    if got:
        return str(got[1]), f"system:{got[0]}"
    return None, "framework-default"


def _proxy_arg(proxy: Any) -> Any:
    if not proxy:
        return None
    return {"server": proxy} if isinstance(proxy, str) else proxy


# --------------------------------------------------------------------------- #
# nodriver 的返回值还原
# --------------------------------------------------------------------------- #

def _is_remote_object(node: Any) -> bool:
    """判断是不是 CDP 的 RemoteObject（有 .type / .value 的对象）。"""
    if isinstance(node, (str, bytes, list, tuple, dict)):
        return False
    return hasattr(node, "value") and hasattr(node, "type")


def _unwrap_cdp(node: Any) -> Any:
    """把 nodriver / CDP 的「深序列化」返回值还原成普通 Python 对象。

    nodriver 不同版本对复合值的返回形态不一致，见过三种：
      1. RemoteObject 对象（有 .type / .value 属性，不是 dict）
      2. {"type": "object", "value": [["key", {"type": "string", "value": "x"}], ...]}
      3. 已经是普通 dict / list / 标量

    统一走一遍归一化，调用方拿到的永远是普通 Python 值。
    """
    if _is_remote_object(node):
        return _unwrap_cdp(getattr(node, "value"))

    if isinstance(node, dict):
        # 单值包一层 {"type": "...", "value": ...} 的，直接拆
        if "value" in node and "type" in node and len(node) <= 4:
            return _unwrap_cdp(node["value"])
        return {k: _unwrap_cdp(v) for k, v in node.items()}

    if isinstance(node, (list, tuple)):
        # 形态 2：[[k, RemoteObject|{type,value}], ...]
        if node and all(
            isinstance(i, (list, tuple)) and len(i) == 2 and isinstance(i[0], str)
            and (_is_remote_object(i[1])
                 or (isinstance(i[1], dict) and "value" in i[1])
                 or isinstance(i[1], (list, tuple)))
            for i in node
        ):
            return {str(i[0]): _unwrap_cdp(i[1]) for i in node}
        return [_unwrap_cdp(i) for i in node]

    return node


# --------------------------------------------------------------------------- #
# 1. Patchright（Playwright fork）
# --------------------------------------------------------------------------- #

class PatchrightSession(PlaywrightFamilySession):
    """首选。API 与 Playwright 完全一致，差异只在底层去掉了 CDP 泄漏。"""

    backend = "patchright"

    def __init__(self, **kw: Any):
        super().__init__(module="patchright", **kw)
        self.binary_note: str | None = None

    def launch(self, **kw: Any) -> "PatchrightSession":
        explicit = kw.pop("executable_path", None)
        prefer = kw.pop("browser_prefer", None)
        exe, note = _default_binary(explicit, prefer)
        self.binary_note = note
        if exe is None:
            # patchright 自带 chromium 时可以直接用 channel='chromium'
            kw.setdefault("channel", None)
        super().launch(executable_path=exe, **kw)
        self.launch_info["binary_note"] = note
        return self


class PlaywrightStealthSession(PlaywrightFamilySession):
    """兜底：原版 Playwright + 启动参数清理 + 注入指纹补丁脚本。"""

    backend = "playwright+stealth_js"

    def __init__(self, **kw: Any):
        super().__init__(module="playwright", **kw)

    def launch(self, **kw: Any) -> "PlaywrightStealthSession":
        explicit = kw.pop("executable_path", None)
        prefer = kw.pop("browser_prefer", None)
        exe, note = _default_binary(explicit, prefer)
        kw["stealth_js"] = True
        super().launch(executable_path=exe, **kw)
        self.launch_info["binary_note"] = note
        return self


# --------------------------------------------------------------------------- #
# 2. nodriver（纯 CDP，无 driver）
# --------------------------------------------------------------------------- #

class NodriverSession(BaseSession):
    """nodriver：直接讲 CDP，不落一个 chromedriver 二进制、不留 9515 端口。

    注意：nodriver 是异步 API。这里用一个常驻事件循环把它包成同步接口，
    从而和第三档其它引擎共用同一套 action。
    """

    backend = "nodriver"

    def __init__(self, *, timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.browser = None
        self.tab = None
        self.launch_info: dict[str, Any] = {}

    # ---- 事件循环桥接 ----
    def _run(self, coro):
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(coro)

    def launch(self, *, headless: bool = False, executable_path: str | None = None,
               browser_prefer: str | None = None, user_data_dir: str | None = None,
               proxy: Any = None, args: list[str] | None = None, locale: str | None = None,
               viewport: dict | None = None, url: str | None = None, **_: Any) -> "NodriverSession":
        if not _has("nodriver"):
            raise MissingDependency("nodriver", hint="pip install nodriver",
                                    detail={"tier": "tier3"})
        import nodriver as uc  # type: ignore

        exe, note = _default_binary(executable_path, browser_prefer)
        kwargs: dict[str, Any] = {"headless": headless}
        if exe:
            kwargs["browser_executable_path"] = exe
        if user_data_dir:
            Path(user_data_dir).mkdir(parents=True, exist_ok=True)
            kwargs["user_data_dir"] = str(user_data_dir)
        if args:
            kwargs["browser_args"] = list(args)
        if proxy:
            kwargs["browser_args"] = [*(kwargs.get("browser_args") or []),
                                      f"--proxy-server={proxy if isinstance(proxy, str) else proxy.get('server')}"]
        if locale:
            kwargs["lang"] = locale
        if viewport:
            w, h = int(viewport.get("width", 1280)), int(viewport.get("height", 800))
            kwargs.setdefault("browser_args", [])
            kwargs["browser_args"] = [*kwargs["browser_args"], f"--window-size={w},{h}"]

        # 去掉可能被 nodriver 默认加上的自动化痕迹参数
        kwargs["browser_args"] = [a for a in (kwargs.get("browser_args") or [])
                                  if not a.startswith("--enable-automation")]

        try:
            self.browser = self._run(uc.start(**kwargs))
        except TypeError:
            # 老版本 nodriver 参数集更窄，退一步最小参数启动
            self.browser = self._run(uc.start(headless=headless))
        except Exception as exc:  # noqa: BLE001
            raise CrawlError(f"nodriver 启动失败：{type(exc).__name__}: {exc}",
                             code="BROWSER_NOT_FOUND") from exc

        self.tab = getattr(self.browser, "main_tab", None)
        if self.tab is None:
            self.tab = self._run(self.browser.get("about:blank"))
        self.launch_info = {"engine": "nodriver", "headless": headless,
                            "binary_note": note, "user_data_dir": user_data_dir}
        if url:
            self.navigate(url)
        return self

    def open(self, **kw: Any) -> "NodriverSession":
        if self.tab is None:
            raise CrawlError("nodriver 会话未启动", code="SESSION_NOT_FOUND", hint="先调用 launch")
        if kw.get("url"):
            self.navigate(str(kw["url"]))
        return self

    def close(self) -> None:
        try:
            if self.browser is not None:
                stop = getattr(self.browser, "stop", None)
                if stop:
                    res = stop()
                    if asyncio.iscoroutine(res):
                        self._run(res)
        except Exception:
            pass
        finally:
            if self._loop and not self._loop.is_closed():
                try:
                    self._loop.close()
                except Exception:
                    pass
            self._loop = None
            self.browser = self.tab = None

    def _t(self):
        if self.tab is None:
            raise CrawlError("nodriver 没有活动标签页", code="SESSION_NOT_FOUND")
        return self.tab

    # ---- 接口实现 ----
    def version(self) -> dict:
        out = {"engine": "nodriver", **{k: v for k, v in self.launch_info.items()}}
        try:
            out["user_agent"] = self.eval("navigator.userAgent")
            out["url"] = self.eval("location.href")
        except Exception:
            pass
        return out

    def list_targets(self) -> list[dict]:
        targets = getattr(self.browser, "targets", None) or []
        out = []
        for t in targets:
            out.append({"id": str(getattr(t, "target_id", "")), "type": getattr(t, "type_", "page"),
                        "title": str(getattr(t, "title", "") or ""), "url": str(getattr(t, "url", "") or "")})
        return out or [{"id": "main", "type": "page", "title": "", "url": self.eval("location.href")}]

    def pick_page(self, *, url_contains=None, title_contains=None, index=0,
                  create=False, new_url="about:blank") -> dict:
        if create:
            self.tab = self._run(self.browser.get(new_url))
        elif url_contains:
            for t in (getattr(self.browser, "targets", None) or []):
                if url_contains.lower() in str(getattr(t, "url", "")).lower():
                    self.tab = t
                    break
        return {"id": "main", "url": self.eval("location.href"), "title": self.eval("document.title")}

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        self.tab = self._run(self._t().get(url))
        for _ in range(int(self.timeout * 10)):
            try:
                if self.eval("document.readyState") == "complete":
                    break
            except Exception:
                pass
            time.sleep(0.1)
        return {"url": self.eval("location.href"), "title": self.eval("document.title"),
                "waited": wait_until}

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        res = self._run(self._t().evaluate(expression, await_promise=await_promise))
        return _unwrap_cdp(res)

    def content(self, *, selector=None, outer=True) -> str:
        if selector:
            val = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                f" return e ? e.{'outerHTML' if outer else 'innerHTML'} : null; }})()"
            )
            if val is None:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return val
        html = self._run(self._t().get_content())
        if asyncio.iscoroutine(html):  # pragma: no cover
            html = self._run(html)
        return html

    def screenshot(self, *, full_page=False, selector=None, fmt="png") -> bytes:
        import base64

        if selector:
            data_url = self.eval(
                "(() => { const e = document.querySelector(" + json.dumps(selector) + ");"
                " return e ? null : null; })()"
            )
            del data_url
        res = self._run(self._t().send(
            "Page.captureScreenshot",
            {"format": fmt, "captureBeyondViewport": bool(full_page)},
        ))
        data = getattr(res, "data", None)
        if isinstance(res, dict):
            data = res.get("data", data)
        if not data:
            raise CrawlError("nodriver 截图失败", code="RUNTIME_ERROR")
        return base64.b64decode(data)

    def get_cookies(self, *, urls=None, include_values=True) -> list[dict]:
        jar = getattr(self.browser, "cookies", None)
        cookies: list[dict] = []
        if jar is not None and hasattr(jar, "get_all"):
            raw = self._run(jar.get_all())
            for c in raw or []:
                d = c.__dict__ if hasattr(c, "__dict__") else dict(c)
                cookies.append({k: v for k, v in d.items() if not k.startswith("_")})
        if not include_values:
            cookies = [{**c, "value": f"<{len(str(c.get('value', '')))} chars>"} for c in cookies]
        return cookies

    def set_cookies(self, cookies: list[dict]) -> int:
        jar = getattr(self.browser, "cookies", None)
        if jar is None or not hasattr(jar, "set_all"):
            raise CrawlError("nodriver 版本不支持写 cookie", code="NOT_IMPLEMENTED",
                             hint="改用 engine=patchright 或 seleniumbase")
        self._run(jar.set_all(cookies))
        return len(cookies)

    def storage(self, kind="local", *, action="dump", key=None, value=None) -> Any:
        store = "localStorage" if kind == "local" else "sessionStorage"
        if action == "dump":
            return self.eval(f"Object.fromEntries(Object.entries({store}))")
        if action == "get":
            return self.eval(f"{store}.getItem({json.dumps(key or '')})")
        if action == "set":
            self.eval(f"{store}.setItem({json.dumps(key or '')}, {json.dumps(value or '')})")
            return True
        if action in ("remove", "clear"):
            self.eval(f"{store}.{'removeItem' if action == 'remove' else 'clear'}"
                      f"({json.dumps(key or '') if action == 'remove' else ''})")
            return True
        raise BadRequest(f"storage action 不支持 {action!r}")

    def click(self, *, selector=None, x=None, y=None, button="left", clicks=1, mode="auto") -> dict:
        if selector and mode in ("auto", "js"):
            ok = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                " if(!e) return false; e.scrollIntoView({block:'center'}); e.click(); return true; })()"
            )
            if not ok:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return {"mode": "js", "selector": selector, "clicks": clicks}
        if x is not None and y is not None:
            for kind in ("mousePressed", "mouseReleased"):
                self._run(self._t().send("Input.dispatchMouseEvent",
                                         {"type": kind, "x": float(x), "y": float(y),
                                          "button": button, "clickCount": int(clicks)}))
            return {"mode": "mouse", "at": [x, y], "clicks": clicks}
        raise BadRequest("click 需要 selector 或 x/y")

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        if selector:
            if clear:
                self.eval(f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                          " if (e && 'value' in e) e.value = ''; })()")
            self._run(self._t().send("Runtime.evaluate", {
                "expression": f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                              " if (e) e.focus(); return true; })()",
            }))
        for ch in text:
            self._run(self._t().send("Input.dispatchKeyEvent",
                                     {"type": "keyDown", "text": ch, "unmodifiedText": ch}))
            self._run(self._t().send("Input.dispatchKeyEvent",
                                     {"type": "keyUp", "text": ch, "unmodifiedText": ch}))
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
        return {"mode": "keys", "chars": len(text), "selector": selector}

    def press_key(self, keys: str) -> dict:
        parts = [p.strip() for p in keys.split("+") if p.strip()]
        vk = {"Enter": 13, "Tab": 9, "Escape": 27, "Backspace": 8, "Delete": 46}
        for p in parts:
            code = vk.get(p, ord(p.upper()[0]) if len(p) == 1 else 0)
            key = p if len(p) > 1 else p.upper()
            for kind in ("rawKeyDown", "keyUp"):
                self._run(self._t().send("Input.dispatchKeyEvent", {
                    "type": kind, "key": key, "code": f"Key{key}" if len(key) == 1 else key,
                    "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code,
                }))
        return {"combo": keys}

    def scroll(self, *, delta_y=0, delta_x=0, selector=None, x=None, y=None) -> dict:
        if selector:
            self.eval(f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                      f" if (e) e.scrollBy({delta_x}, {delta_y}); }})()")
            return {"mode": "element", "selector": selector}
        pos = self.eval("({x: innerWidth/2, y: innerHeight/2})") or {"x": 640, "y": 400}
        self._run(self._t().send("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": float(x or pos["x"]), "y": float(y or pos["y"]),
            "deltaX": delta_x, "deltaY": delta_y}))
        return {"mode": "wheel", "delta_y": delta_y}

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                val = self.eval(f"(() => {{ try {{ return ({expression}); }} catch (e) {{ return null; }} }})()")
                if val:
                    return val
            except Exception:
                pass
            time.sleep(0.25)
        return None

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        expr = {
            "attached": f"!!document.querySelector({json.dumps(selector)})",
            "visible": (f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                        " if(!e) return false; const r = e.getBoundingClientRect();"
                        " return r.width > 0 && r.height > 0; })()"),
            "hidden": (f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                       " if(!e) return true; const r = e.getBoundingClientRect();"
                       " return r.width === 0 || r.height === 0; })()"),
            "detached": f"!document.querySelector({json.dumps(selector)})",
        }.get(state, f"!!document.querySelector({json.dumps(selector)})")
        return bool(self.wait_for(expr, timeout=timeout))

    def pdf(self, *, landscape: bool = False) -> bytes:
        import base64

        res = self._run(self._t().send("Page.printToPDF", {"landscape": landscape,
                                                           "printBackground": True}))
        data = res.get("data") if isinstance(res, dict) else getattr(res, "data", None)
        return base64.b64decode(data)

    def frames(self) -> list[dict]:
        return [{"url": self.eval("location.href"), "name": ""}]

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self._run(self._t().send("Emulation.setDeviceMetricsOverride",
                                 {"width": width, "height": height,
                                  "deviceScaleFactor": dsf, "mobile": False}))
        return {"width": width, "height": height}

    def fingerprint(self) -> dict:
        return self.eval(r"""(() => ({
            userAgent: navigator.userAgent, webdriver: navigator.webdriver,
            platform: navigator.platform, language: navigator.language,
            languages: navigator.languages, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
            hardwareConcurrency: navigator.hardwareConcurrency, deviceMemory: navigator.deviceMemory,
            screen: {w: screen.width, h: screen.height, dpr: devicePixelRatio},
            viewport: {w: innerWidth, h: innerHeight},
            plugins: Array.from(navigator.plugins).map(p => p.name),
            hasChrome: !!window.chrome,
            webglVendor: (() => { try {
                const c = document.createElement('canvas').getContext('webgl');
                const d = c.getExtension('WEBGL_debug_renderer_info');
                return {vendor: c.getParameter(d.UNMASKED_VENDOR_WEBGL),
                        renderer: c.getParameter(d.UNMASKED_RENDERER_WEBGL)};
            } catch (e) { return null; } })(),
            automationArtifacts: Object.keys(window).filter(k =>
                /^(cdc_|\$cdc_|_phantom|__nightmare|__selenium|__webdriver|__playwright|__pw_)/.test(k)),
        }))()""")


# --------------------------------------------------------------------------- #
# 3. SeleniumBase UC 模式
# --------------------------------------------------------------------------- #

class SeleniumBaseSession(SeleniumCoreSession):
    """SeleniumBase 的 UC（undetected-chromedriver）模式。

    用途：某些站点专门检测 chromedriver 的若干特征位，UC 模式扫过一遍。
    脏活（cookie / storage / 截图 / 键盘映射…）都在 common/selenium_core.py 里。
    """

    backend = "seleniumbase"

    def __init__(self, *, timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self._ctx = None
        self.sb = None

    def launch(self, *, headless: bool = False, executable_path: str | None = None,
               browser_prefer: str | None = None, proxy: Any = None, locale: str | None = None,
               viewport: dict | None = None, incognito: bool = False, url: str | None = None,
               uc: bool = True, **_: Any) -> "SeleniumBaseSession":
        if not _has("seleniumbase"):
            raise MissingDependency("seleniumbase", hint="pip install seleniumbase",
                                    detail={"tier": "tier3"})
        from seleniumbase import SB  # type: ignore

        exe, note = _default_binary(executable_path, browser_prefer)
        kw: dict[str, Any] = {"uc": uc, "test": False, "locale_code": locale or "zh-CN"}
        if headless:
            kw["headless2"] = True  # SB 的「新无头」，比旧 headless 参数干净
        if exe:
            kw["binary_location"] = exe
        if proxy:
            kw["proxy"] = proxy if isinstance(proxy, str) else proxy.get("server")
        if viewport:
            kw["window_size"] = f"{int(viewport.get('width', 1280))},{int(viewport.get('height', 800))}"
        if incognito:
            kw["incognito"] = True

        try:
            self._ctx = SB(**kw)
            self.sb = self._ctx.__enter__()
            self.driver = self.sb.driver
        except TypeError:
            # 旧版 SB 参数集更窄
            self._ctx = SB(uc=uc)
            self.sb = self._ctx.__enter__()
            self.driver = self.sb.driver
        except Exception as exc:  # noqa: BLE001
            raise CrawlError(f"SeleniumBase 启动失败：{type(exc).__name__}: {exc}",
                             code="BROWSER_NOT_FOUND") from exc

        self.launch_info = {"engine": "seleniumbase", "uc": uc, "headless": headless,
                            "binary_note": note, "binary": exe}
        if url:
            self.navigate(url)
        return self

    def close(self) -> None:
        try:
            if self._ctx is not None:
                self._ctx.__exit__(None, None, None)
        except Exception:
            pass
        finally:
            self._ctx = self.sb = self.driver = None

# --------------------------------------------------------------------------- #
# 4. Camoufox（可选，Firefox 分支）
# --------------------------------------------------------------------------- #

class CamoufoxSession(PlaywrightFamilySession):
    """Camoufox：基于 Firefox 的指纹改写分支。

    没有安装 camoufox 时会给出明确的安装提示，而不是一个看不懂的 ImportError。
    体积较大（自带 Firefox 构建），按需安装。
    """

    backend = "camoufox"

    def __init__(self, **kw: Any):
        super().__init__(module="playwright", **kw)

    def launch(self, **kw: Any) -> "CamoufoxSession":
        if not _has("camoufox"):
            raise MissingDependency(
                "camoufox",
                hint="pip install 'camoufox[geoip]' && python -m camoufox fetch  # 会下载一份 Firefox 构建",
                detail={"tier": "tier3"},
            )
        import camoufox.sync_api as cf  # type: ignore

        headless = bool(kw.get("headless", False))
        os_name = kw.get("os_name") or os.environ.get("CRAWLBASE_CAMOUFOX_OS", "windows")
        try:
            self._cm = cf.Camoufox(headless=headless, os=os_name,
                                   humanize=True, geoip=bool(kw.get("geoip", False)))
            self._browser = self._cm.__enter__()
        except Exception as exc:  # noqa: BLE001
            raise CrawlError(
                f"Camoufox 启动失败：{type(exc).__name__}: {exc}",
                code="BROWSER_NOT_FOUND",
                hint="先跑一次 python -m camoufox fetch 下载浏览器",
            ) from exc
        self._ctx = self._browser.new_context()
        self.page = self._ctx.new_page()
        self.launch_info = {"engine": "camoufox", "headless": headless, "os": os_name}
        if kw.get("url"):
            self.navigate(str(kw["url"]))
        return self

    def close(self) -> None:
        # Camoufox 用 context manager 管生命周期，必须走 __exit__
        try:
            if getattr(self, "_cm", None) is not None:
                self._cm.__exit__(None, None, None)
                self._cm = None
        except Exception:
            pass
        super().close()


# --------------------------------------------------------------------------- #
# 工厂
# --------------------------------------------------------------------------- #

_ENGINES: dict[str, type[BaseSession]] = {
    "patchright": PatchrightSession,
    "playwright": PlaywrightStealthSession,
    "nodriver": NodriverSession,
    "seleniumbase": SeleniumBaseSession,
    "camoufox": CamoufoxSession,
}


def make_session(engine: str | None = None, *, timeout: float = 30.0) -> BaseSession:
    name = pick_engine(engine)
    return _ENGINES[name](timeout=timeout)
