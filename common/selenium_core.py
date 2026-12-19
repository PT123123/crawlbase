"""Selenium 通用实现（被第三档的 SeleniumBase 与第四档的原生 Selenium 共用）。

只做「拿到 driver 之后怎么干活」，启动/关闭由子类负责（两者的启动方式差别很大：
SeleniumBase 走 UC 包装，原生 Selenium 走 Options + Selenium Manager）。
"""

from __future__ import annotations

import base64
import contextlib
import json
import time
from pathlib import Path
from typing import Any

from .errors import BadRequest, CrawlError
from .session import BaseSession

_KEYS_SPECIAL = ("\ue000", "\ue001", "\ue002", "\ue003", "\ue004", "\ue007", "\ue008", "\ue009",
                 "\ue00a", "\ue00b", "\ue00c", "\ue00d", "\ue00e", "\ue00f", "\ue010", "\ue011",
                 "\ue012", "\ue013", "\ue014", "\ue015", "\ue016", "\ue017", "\ue018", "\ue019")


class SeleniumCoreSession(BaseSession):
    """driver 之上的通用动作实现。子类必须设置 `self.driver`。"""

    backend = "selenium"

    def __init__(self, *, timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self.driver = None
        self.launch_info: dict[str, Any] = {}

    # ---------------- 子类实现 ----------------
    def launch(self, **kw: Any) -> "SeleniumCoreSession":
        raise NotImplementedError

    def close(self) -> None:
        with contextlib.suppress(Exception):
            if self.driver is not None:
                self.driver.quit()
        self.driver = None

    def open(self, **kw: Any) -> "SeleniumCoreSession":
        if self.driver is None:
            raise CrawlError("Selenium 会话未启动", code="SESSION_NOT_FOUND", hint="先调用 launch")
        if kw.get("url"):
            self.navigate(str(kw["url"]))
        return self

    def _d(self):
        if self.driver is None:
            raise CrawlError("Selenium driver 未就绪", code="SESSION_NOT_FOUND")
        return self.driver

    # ---------------- 通用 ----------------
    def version(self) -> dict:
        out: dict[str, Any] = {"engine": self.backend, **self.launch_info}
        try:
            caps = self._d().capabilities
            out["browser"] = caps.get("browserName")
            out["browser_version"] = caps.get("browserVersion")
            out["chromedriver_version"] = (caps.get("chrome") or {}).get("chromedriverVersion")
            out["user_agent"] = self.eval("navigator.userAgent")
        except Exception:
            pass
        return out

    def list_targets(self) -> list[dict]:
        handles = self._d().window_handles
        out = []
        for i, h in enumerate(handles):
            try:
                self._d().switch_to.window(h)
                out.append({"id": h, "type": "page", "title": self._d().title, "url": self._d().current_url,
                            "active": i == 0})
            except Exception:
                out.append({"id": h, "type": "page", "title": "", "url": ""})
        return out

    def pick_page(self, *, url_contains=None, title_contains=None, index=0,
                  create=False, new_url="about:blank") -> dict:
        d = self._d()
        handles = d.window_handles
        if create:
            d.switch_to.new_window("tab")
            if new_url and new_url != "about:blank":
                self.navigate(new_url)
            return {"id": d.current_window_handle, "url": d.current_url, "title": d.title}
        for h in handles:
            d.switch_to.window(h)
            if url_contains and url_contains.lower() in (d.current_url or "").lower():
                return {"id": h, "url": d.current_url, "title": d.title}
            if title_contains and title_contains.lower() in (d.title or "").lower():
                return {"id": h, "url": d.current_url, "title": d.title}
        if handles:
            d.switch_to.window(handles[min(index, len(handles) - 1)])
        return {"id": d.current_window_handle, "url": d.current_url, "title": d.title}

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        d = self._d()
        d.get(url)
        if wait_until != "none":
            self._wait_ready()
        return {"url": d.current_url, "title": d.title, "waited": wait_until}

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                if self.eval("document.readyState") == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.1)

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        """注意：Selenium 的 execute_script 不支持箭头函数，这里统一包成 `return (...)`。"""
        script = expression.strip()
        if not script.lstrip().startswith("return"):
            script = f"return ({script});"
        return self._d().execute_script(script)

    def content(self, *, selector=None, outer=True) -> str:
        if selector:
            el = self._d().find_element("css selector", selector)
            return el.get_attribute("outerHTML") if outer else el.get_attribute("innerHTML")
        return self._d().page_source

    def screenshot(self, *, full_page=False, selector=None, fmt="png") -> bytes:
        if selector:
            return self._d().find_element("css selector", selector).screenshot_as_png
        if full_page:
            return self._full_page_png()
        return self._d().get_screenshot_as_png()

    def _full_page_png(self) -> bytes:
        """原生 Selenium 没有整页截图，用 CDP 命令拿（Chrome/Edge 支持）。"""
        metrics = self._d().execute_cdp_cmd("Page.getLayoutMetrics", {})
        size = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
        w = int(size.get("width") or 1280)
        h = int(size.get("height") or 800)
        res = self._d().execute_cdp_cmd("Page.captureScreenshot", {
            "format": "png",
            "captureBeyondViewport": True,
            "clip": {"x": 0, "y": 0, "width": w, "height": h, "scale": 1},
        })
        return base64.b64decode(res["data"])

    def get_cookies(self, *, urls=None, include_values=True) -> list[dict]:
        cookies = self._d().get_cookies()
        if urls:
            # Selenium 不支持按 url 过滤，这里按 domain 粗筛
            from urllib.parse import urlparse

            targets = [urls] if isinstance(urls, str) else list(urls)
            hosts = {urlparse(u).hostname or "" for u in targets}
            cookies = [c for c in cookies
                       if any(h and (h == c.get("domain", "").lstrip(".")
                                     or h.endswith("." + c.get("domain", "").lstrip(".")))
                              for h in hosts)] or cookies
        if not include_values:
            cookies = [{**c, "value": f"<{len(str(c.get('value', '')))} chars>"} for c in cookies]
        return cookies

    def set_cookies(self, cookies: list[dict]) -> int:
        n = 0
        for c in cookies:
            try:
                self._d().add_cookie({k: v for k, v in c.items()
                                      if k in ("name", "value", "path", "domain", "secure",
                                               "httpOnly", "expiry", "sameSite")})
                n += 1
            except Exception:
                continue
        return n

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
        raise BadRequest(f"storage action 不支持 {action!r}",
                         hint="可选：dump|get|set|remove|clear")

    def click(self, *, selector=None, x=None, y=None, button="left", clicks=1, mode="auto") -> dict:
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.by import By

        if selector:
            el = self._d().find_element(By.CSS_SELECTOR, selector)
            self._d().execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            if clicks >= 2:
                ActionChains(self._d()).double_click(el).perform()
            elif mode == "js":
                self._d().execute_script("arguments[0].click();", el)
            else:
                el.click()
            return {"mode": mode, "selector": selector, "clicks": clicks}
        if x is not None and y is not None:
            ActionChains(self._d()).move_by_offset(int(x), int(y)).click().perform()
            return {"mode": "mouse", "at": [x, y], "clicks": clicks}
        raise BadRequest("click 需要 selector 或 x/y")

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        from selenium.webdriver.common.by import By

        target = self._d().find_element(By.CSS_SELECTOR, selector) if selector \
            else self._d().switch_to.active_element
        if clear:
            target.clear()
        for ch in text:
            target.send_keys(ch)
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
        return {"mode": "selenium", "chars": len(text), "selector": selector}

    _KEY_MAP = {
        "enter": "RETURN", "return": "RETURN", "tab": "TAB", "escape": "ESCAPE", "esc": "ESCAPE",
        "backspace": "BACK_SPACE", "delete": "DELETE", "space": "SPACE",
        "arrowup": "ARROW_UP", "arrowdown": "ARROW_DOWN", "arrowleft": "ARROW_LEFT",
        "arrowright": "ARROW_RIGHT", "home": "HOME", "end": "END",
        "pageup": "PAGE_UP", "pagedown": "PAGE_DOWN",
    }
    _MOD_MAP = {"ctrl": "CONTROL", "control": "CONTROL", "shift": "SHIFT", "alt": "ALT",
                "meta": "META", "cmd": "COMMAND", "win": "COMMAND"}

    def press_key(self, keys: str) -> dict:
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.keys import Keys

        parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        if not parts:
            raise BadRequest("keys 不能为空")
        mods = [getattr(Keys, self._MOD_MAP[p]) for p in parts[:-1] if p in self._MOD_MAP]
        last = parts[-1]
        key = getattr(Keys, self._KEY_MAP.get(last, ""), None) or last
        chain = ActionChains(self._d())
        for m in mods:
            chain.key_down(m)
        chain.send_keys(key)
        for m in reversed(mods):
            chain.key_up(m)
        chain.perform()
        return {"combo": keys, "modifiers": len(mods)}

    def scroll(self, *, delta_y=0, delta_x=0, selector=None, x=None, y=None) -> dict:
        if selector:
            self.eval(f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                      f" if (e) e.scrollBy({delta_x}, {delta_y}); }})()")
        else:
            self.eval(f"window.scrollBy({delta_x}, {delta_y})")
        return {"delta_y": delta_y, "delta_x": delta_x, "selector": selector}

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                val = self.eval(
                    f"(() => {{ try {{ return ({expression}); }} catch (e) {{ return null; }} }})()")
                if val:
                    return val
            except Exception:
                pass
            time.sleep(0.25)
        return None

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        try:
            if state == "detached":
                WebDriverWait(self._d(), timeout).until(
                    lambda d: not d.find_elements(By.CSS_SELECTOR, selector))
            else:
                cond = {
                    "attached": EC.presence_of_element_located((By.CSS_SELECTOR, selector)),
                    "visible": EC.visibility_of_element_located((By.CSS_SELECTOR, selector)),
                    "hidden": EC.invisibility_of_element_located((By.CSS_SELECTOR, selector)),
                }.get(state, EC.visibility_of_element_located((By.CSS_SELECTOR, selector)))
                WebDriverWait(self._d(), timeout).until(cond)
            return True
        except Exception:
            return False

    def pdf(self, *, landscape: bool = False) -> bytes:
        res = self._d().execute_cdp_cmd("Page.printToPDF",
                                        {"landscape": landscape, "printBackground": True})
        return base64.b64decode(res["data"])

    def frames(self) -> list[dict]:
        srcs = self.eval(
            "Array.from(document.querySelectorAll('iframe')).map(f => ({url: f.src, name: f.name}))") or []
        return [{"url": self.eval("location.href"), "name": "(top)"}, *srcs]

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self._d().set_window_size(width, height)
        return {"width": width, "height": height}

    def fingerprint(self) -> dict:
        return self.eval(r"""(() => ({
            userAgent: navigator.userAgent,
            webdriver: navigator.webdriver,
            platform: navigator.platform,
            language: navigator.language,
            languages: navigator.languages,
            hardwareConcurrency: navigator.hardwareConcurrency,
            deviceMemory: navigator.deviceMemory,
            timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
            screen: {w: screen.width, h: screen.height, dpr: devicePixelRatio, depth: screen.colorDepth},
            viewport: {w: innerWidth, h: innerHeight},
            plugins: Array.from(navigator.plugins).map(p => p.name),
            mimeTypes: navigator.mimeTypes.length,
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
