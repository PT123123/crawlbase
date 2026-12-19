"""会话抽象：把「CDP 裸协议」和「Playwright over CDP」收敛到同一套方法签名。

这样调用方（其他 Agent）只需要学一套 action 名，用 `--param backend=cdp|playwright` 切换实现：

| backend | 依赖 | 适合 |
| --- | --- | --- |
| `cdp`（默认） | websocket-client | 只读/轻操作、不想让任何框架介入 |
| `playwright` | playwright | 需要 Playwright 的省心能力（自动等待、文件上传、上下文隔离） |

两者操作的是**同一个已启动的真实浏览器**，指纹没有任何差别 —— 差别只在调用侧。
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from common.errors import BadRequest, CrawlError, MissingDependency
from common.session import BaseSession as _BaseSession

from .cdp import CDPClient, Target


class BaseSession(_BaseSession):
    """第二档的会话基类：在公共协议（common/session.py）上补一个 `port`。

    协议本身定义在公共层，第二/三/四档共用，避免三份接口漂移。
    """

    backend = "base"

    def __init__(self, *, port: int = 9222, timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self.port = port


# --------------------------------------------------------------------------- #
# CDP 裸协议实现
# --------------------------------------------------------------------------- #

class CdpSession(BaseSession):
    backend = "cdp"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.client = CDPClient(port=self.port, timeout=self.timeout)
        self.target: Target | None = None
        self.sid: str | None = None

    def open(self, *, url_contains=None, title_contains=None, index=0, create=False,
             new_url="about:blank") -> "CdpSession":
        self.client.connect()
        self.pick_page(url_contains=url_contains, title_contains=title_contains,
                       index=index, create=create, new_url=new_url)
        return self

    def close(self) -> None:
        if self.client and self.sid:
            self.client.detach(self.sid)
        self.client.close()

    def clone_for(self, **kw: Any) -> "CdpSession":
        """在同一个已连接 client 上切换 target，避免重复握手。"""
        return self

    def version(self) -> dict:
        return self.client.version()

    def list_targets(self) -> list[dict]:
        return [t.summary() for t in self.client.list_targets()]

    def pick_page(self, *, url_contains=None, title_contains=None, index=0,
                  create=False, new_url="about:blank") -> dict:
        self.target = self.client.pick_page(
            url_contains=url_contains, title_contains=title_contains,
            index=index, create=create, new_url=new_url,
        )
        self.sid = self.client.attach(self.target)
        self.client.call("Page.enable", session_id=self.sid)
        self.client.call("Runtime.enable", session_id=self.sid)
        return self.target.summary()

    def _sid(self) -> str:
        if not self.sid:
            raise CrawlError("还没有选定页面 target", code="SESSION_NOT_FOUND",
                             hint="先调用 action=targets 或 action=navigate")
        return self.sid

    def _ensure_front(self) -> None:
        # 合成输入（Input.*）要等渲染帧；标签页 hidden（被切走/窗口被盖）时永远等不到，30s 超时。
        # 派发前确认前台，hidden 才 bringToFront，避免无谓抢焦点。
        try:
            vis = self.eval("document.visibilityState", await_promise=False)
            if vis != "visible":
                self.client.call("Page.bringToFront", session_id=self._sid())
                time.sleep(0.3)
        except Exception:
            pass

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        res = self.client.navigate(self._sid(), url, wait_until=wait_until, timeout=self.timeout)
        page = self.client.pick_page(url_contains=None, index=0, create=False)
        return {"url": url, "frame_id": res.get("frameId"), "loader_id": res.get("loaderId"),
                "waited": wait_until}

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        return self.client.evaluate(self._sid(), expression, await_promise=await_promise)

    def content(self, *, selector: str | None = None, outer: bool = True) -> str:
        if selector:
            expr = (f"(() => {{ const e = document.querySelector({json.dumps(selector)}); "
                    f"return e ? e.{'outerHTML' if outer else 'innerHTML'} : null; }})()")
        else:
            expr = "document.documentElement.outerHTML"
        val = self.eval(expr)
        if val is None:
            raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
        return val

    def screenshot(self, *, full_page: bool = False, selector: str | None = None, fmt: str = "png") -> bytes:
        if selector:
            rect = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)}); if(!e) return null;"
                " const r = e.getBoundingClientRect();"
                " return {x: r.x + scrollX, y: r.y + scrollY, width: r.width, height: r.height}; })()"
            )
            if not rect:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return self.client.screenshot(self._sid(), fmt=fmt, clip=rect)
        return self.client.screenshot(self._sid(), full_page=full_page, fmt=fmt)

    def get_cookies(self, *, urls: str | list[str] | None = None, include_values: bool = True) -> list[dict]:
        params: dict[str, Any] = {}
        if urls:
            params["urls"] = [urls] if isinstance(urls, str) else list(urls)
        res = self.client.call("Network.getCookies", params or None, session_id=self._sid())
        cookies = res.get("cookies", [])
        if not include_values:
            cookies = [{**c, "value": f"<{len(str(c.get('value', '')))} chars>"} for c in cookies]
        return cookies

    def set_cookies(self, cookies: list[dict]) -> int:
        ok = 0
        for c in cookies:
            params = {
                "name": c["name"], "value": c.get("value", ""),
                "domain": c.get("domain"), "path": c.get("path", "/"),
                "secure": bool(c.get("secure")), "httpOnly": bool(c.get("httpOnly")),
                "sameSite": c.get("sameSite"),
            }
            if c.get("expires"):
                params["expires"] = float(c["expires"])
            params = {k: v for k, v in params.items() if v is not None}
            try:
                res = self.client.call("Network.setCookie", params, session_id=self._sid())
                ok += 1 if res.get("success", True) else 0
            except CrawlError:
                continue
        return ok

    def storage(self, kind: str = "local", *, action: str = "dump", key: str | None = None,
                value: str | None = None) -> Any:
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
        raise BadRequest(f"storage action 不支持 {action!r}", hint="可选：dump|get|set|remove|clear")

    def click(self, *, selector=None, x=None, y=None, button="left", clicks=1, mode="auto") -> dict:
        used = mode
        if selector and mode in ("auto", "mouse"):
            rect = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)}); if(!e) return null;"
                " e.scrollIntoView({block:'center', inline:'center'});"
                " const r = e.getBoundingClientRect();"
                " return {x: r.x + r.width/2, y: r.y + r.height/2, w: r.width, h: r.height}; })()"
            )
            if rect:
                x, y = rect["x"], rect["y"]
                used = "mouse"
        if x is None or y is None:
            if selector and mode in ("auto", "js"):
                ok = self.eval(
                    f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                    " if(!e) return false; e.click(); return true; })()"
                )
                if not ok:
                    raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
                return {"mode": "js", "selector": selector, "clicks": clicks}
            raise BadRequest("click 需要 selector 或 x/y")

        params_base = {"x": float(x), "y": float(y), "button": button, "clickCount": int(clicks),
                       "modifiers": 0}
        self._ensure_front()
        self.client.call("Input.dispatchMouseEvent", {**params_base, "type": "mouseMoved"},
                         session_id=self._sid())
        self.client.call("Input.dispatchMouseEvent", {**params_base, "type": "mousePressed"},
                         session_id=self._sid())
        self.client.call("Input.dispatchMouseEvent", {**params_base, "type": "mouseReleased"},
                         session_id=self._sid())
        return {"mode": used, "selector": selector, "at": [x, y], "button": button, "clicks": clicks}

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        if selector:
            focused = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                " if(!e) return false; e.focus();"
                + ("if (e.select) e.select(); if ('value' in e) e.value = '';"
                   if clear else "")
                + " return true; })()"
            )
            if not focused:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")

        if mode in ("auto", "insertText") and any(ord(c) > 127 for c in text):
            # 非 ASCII（中文/emoji）走 insertText —— 逐键事件在多数键盘布局下打不出来
            self._ensure_front()
            self.client.call("Input.insertText", {"text": text}, session_id=self._sid())
            return {"mode": "insertText", "chars": len(text), "unicode_used": True}

        if mode == "insertText":
            self._ensure_front()
            self.client.call("Input.insertText", {"text": text}, session_id=self._sid())
            return {"mode": "insertText", "chars": len(text)}

        for ch in text:
            if ch == text[0]:
                self._ensure_front()
            self.client.call("Input.dispatchKeyEvent",
                             {"type": "keyDown", "text": ch, "unmodifiedText": ch},
                             session_id=self._sid())
            self.client.call("Input.dispatchKeyEvent",
                             {"type": "keyUp", "text": ch, "unmodifiedText": ch},
                             session_id=self._sid())
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
        return {"mode": "keys", "chars": len(text)}

    _KEY_DEFS = {
        "enter": ("Enter", "Enter", 13), "tab": ("Tab", "Tab", 9),
        "escape": ("Escape", "Escape", 27), "esc": ("Escape", "Escape", 27),
        "backspace": ("Backspace", "Backspace", 8), "delete": ("Delete", "Delete", 46),
        "arrowup": ("ArrowUp", "ArrowUp", 38), "arrowdown": ("ArrowDown", "ArrowDown", 40),
        "arrowleft": ("ArrowLeft", "ArrowLeft", 37), "arrowright": ("ArrowRight", "ArrowRight", 39),
        "home": ("Home", "Home", 36), "end": ("End", "End", 35),
        "pageup": ("PageUp", "PageUp", 33), "pagedown": ("PageDown", "PageDown", 34),
        "space": (" ", "Space", 32),
    }

    def press_key(self, keys: str) -> dict:
        parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        if not parts:
            raise BadRequest("keys 不能为空，例如 'Ctrl+Shift+I'")
        mods = 0
        for p in parts[:-1]:
            if p in ("ctrl", "control"):
                mods |= 2
            elif p == "alt":
                mods |= 1
            elif p in ("meta", "cmd", "win"):
                mods |= 4
            elif p == "shift":
                mods |= 8
        main = parts[-1]
        key, code, vk = self._KEY_DEFS.get(main, (main.upper(), f"Key{main.upper()}", ord(main.upper()) if len(main) == 1 else 0))
        if len(main) == 1 and main.isupper():
            mods |= 8
            key = main
            vk = ord(main)
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk,
                "modifiers": mods}
        self._ensure_front()
        self.client.call("Input.dispatchKeyEvent", {**base, "type": "rawKeyDown"}, session_id=self._sid())
        self.client.call("Input.dispatchKeyEvent", {**base, "type": "keyUp"}, session_id=self._sid())
        return {"combo": keys, "modifiers": mods}

    def scroll(self, *, delta_y=0, delta_x=0, selector=None, x=None, y=None) -> dict:
        if selector:
            rect = self.eval(
                f"(() => {{ const e = document.querySelector({json.dumps(selector)}); if(!e) return null;"
                " const r = e.getBoundingClientRect(); return {x: r.x + r.width/2, y: r.y + r.height/2}; })()"
            )
            if rect:
                x, y = rect["x"], rect["y"]
        if x is None or y is None:
            vp = self.eval("({x: innerWidth/2, y: innerHeight/2})")
            x, y = vp["x"], vp["y"]
        self._ensure_front()
        self.client.call("Input.dispatchMouseEvent",
                         {"type": "mouseWheel", "x": float(x), "y": float(y),
                          "deltaX": delta_x, "deltaY": delta_y},
                         session_id=self._sid())
        return {"delta_y": delta_y, "delta_x": delta_x, "at": [x, y]}

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        return self.client.wait_for(self._sid(), expression, timeout=timeout)

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        checks = {
            "attached": f"!!document.querySelector({json.dumps(selector)})",
            "visible": (
                f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                " if(!e) return false; const r = e.getBoundingClientRect();"
                " const s = getComputedStyle(e);"
                " return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; })()"
            ),
            "hidden": (
                f"(() => {{ const e = document.querySelector({json.dumps(selector)});"
                " if(!e) return true; const r = e.getBoundingClientRect();"
                " return r.width === 0 || r.height === 0; })()"
            ),
            "detached": f"!document.querySelector({json.dumps(selector)})",
        }
        expr = checks.get(state)
        if not expr:
            raise BadRequest(f"state 不支持 {state!r}", hint="可选：attached|visible|hidden|detached")
        got = self.client.wait_for(self._sid(), expr, timeout=timeout)
        return bool(got)

    def pdf(self, *, landscape: bool = False) -> bytes:
        res = self.client.call("Page.printToPDF",
                               {"landscape": landscape, "printBackground": True},
                               session_id=self._sid(), timeout=max(60, self.timeout))
        return base64.b64decode(res["data"])

    def frames(self) -> list[dict]:
        res = self.client.call("Page.getFrameTree", session_id=self._sid())
        out: list[dict] = []

        def walk(node: dict, depth: int = 0) -> None:
            f = node.get("frame", {})
            out.append({"id": f.get("id"), "url": f.get("url"),
                        "name": f.get("name"), "mime_type": f.get("mimeType"), "depth": depth})
            for child in node.get("childFrames", []) or []:
                walk(child, depth + 1)

        walk(res.get("frameTree", {}))
        return out

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self.client.set_viewport(self._sid(), width, height, dsf=dsf)
        return {"width": width, "height": height, "device_scale_factor": dsf}


# --------------------------------------------------------------------------- #
# Playwright over CDP 实现
# --------------------------------------------------------------------------- #

class PlaywrightSession(BaseSession):
    backend = "playwright"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self._pw = None
        self._browser = None
        self._ctx = None
        self.page = None

    def open(self, *, url_contains=None, title_contains=None, index=0, create=False,
             new_url="about:blank") -> "PlaywrightSession":
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError as exc:
            raise MissingDependency(
                "playwright", hint="pip install playwright && playwright install chromium",
                detail={"tier": "tier2"},
            ) from exc
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}",
                                                               timeout=self.timeout * 1000)
        except Exception as exc:  # noqa: BLE001
            self._pw.stop()
            self._pw = None
            raise CrawlError(
                f"Playwright 连不上 {self.port}：{exc}",
                code="CONNECT_FAILED",
                hint="先跑 action=launch 起一个带调试端口的真实浏览器",
            ) from exc
        self._ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        pages = self._ctx.pages
        target_page = None
        if url_contains or title_contains:
            for p in pages:
                if url_contains and url_contains.lower() in (p.url or "").lower():
                    target_page = p
                    break
                if title_contains and title_contains.lower() in (p.title() or "").lower():
                    target_page = p
                    break
        if target_page is None and pages:
            target_page = pages[min(index, len(pages) - 1)]
        if target_page is None:
            target_page = self._ctx.new_page() if create else self._ctx.new_page()
            if not create and new_url:
                target_page.goto(new_url)
        self.page = target_page
        return self

    def close(self) -> None:
        # 注意：只断开，不关闭用户的浏览器
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._pw = self._browser = self._ctx = self.page = None

    def _p(self):
        if self.page is None:
            raise CrawlError("Playwright 页面未就绪", code="SESSION_NOT_FOUND")
        return self.page

    def version(self) -> dict:
        try:
            return self._p().context.browser.version if False else {
                "Browser": self._browser.version if self._browser else None,
                "Protocol-Version": "playwright-over-cdp",
            }
        except Exception:
            return {"Protocol-Version": "playwright-over-cdp"}

    def list_targets(self) -> list[dict]:
        return [{"id": f"page-{i}", "type": "page", "title": p.title(), "url": p.url}
                for i, p in enumerate(self._ctx.pages)]

    def pick_page(self, *, url_contains=None, title_contains=None, index=0, create=False,
                  new_url="about:blank") -> dict:
        for p in self._ctx.pages:
            if url_contains and url_contains.lower() in (p.url or "").lower():
                self.page = p
                return {"id": f"page-{self._ctx.pages.index(p)}", "url": p.url, "title": p.title()}
            if title_contains and title_contains.lower() in (p.title() or "").lower():
                self.page = p
                return {"id": f"page-{self._ctx.pages.index(p)}", "url": p.url, "title": p.title()}
        if create:
            self.page = self._ctx.new_page()
            if new_url:
                self.page.goto(new_url)
            return {"id": "new", "url": self.page.url, "title": self.page.title()}
        raise CrawlError("没有匹配的页面", code="TARGET_NOT_FOUND")

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        wu = {"load": "load", "domcontentloaded": "domcontentloaded", "networkidle": "networkidle",
              "none": "commit"}.get(wait_until, "load")
        resp = self._p().goto(url, wait_until=wu, timeout=self.timeout * 1000)
        return {"url": self._p().url, "status": resp.status if resp else None, "waited": wu}

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        return self._p().evaluate(expression)

    def content(self, *, selector=None, outer=True) -> str:
        if selector:
            el = self._p().query_selector(selector)
            if el is None:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return el.evaluate("e => e.outerHTML") if outer else el.inner_html()
        return self._p().content()

    def screenshot(self, *, full_page=False, selector=None, fmt="png") -> bytes:
        if selector:
            el = self._p().query_selector(selector)
            if el is None:
                raise CrawlError(f"找不到元素 {selector!r}", code="TARGET_NOT_FOUND")
            return el.screenshot(type=fmt)
        return self._p().screenshot(full_page=full_page, type=fmt)

    def get_cookies(self, *, urls=None, include_values=True) -> list[dict]:
        cookies = self._ctx.cookies(urls if urls else None)
        if not include_values:
            cookies = [{**c, "value": f"<{len(str(c.get('value', '')))} chars>"} for c in cookies]
        return cookies

    def set_cookies(self, cookies: list[dict]) -> int:
        self._ctx.add_cookies(cookies)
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
        if action == "remove":
            self.eval(f"{store}.removeItem({json.dumps(key or '')})")
            return True
        if action == "clear":
            self.eval(f"{store}.clear()")
            return True
        raise BadRequest(f"storage action 不支持 {action!r}")

    def click(self, *, selector=None, x=None, y=None, button="left", clicks=1, mode="auto") -> dict:
        if selector and mode in ("auto", "mouse"):
            try:
                self._p().click(selector, button=button, click_count=clicks, timeout=self.timeout * 1000)
                return {"mode": "playwright-click", "selector": selector, "clicks": clicks}
            except Exception as exc:  # noqa: BLE001
                if mode == "mouse":
                    raise CrawlError(f"click 失败：{exc}", code="RUNTIME_ERROR") from exc
        if selector and mode in ("auto", "js"):
            self._p().eval_on_selector(selector, "e => e.click()")
            return {"mode": "js", "selector": selector}
        if x is not None and y is not None:
            self._p().mouse.click(x, y, button=button, click_count=clicks)
            return {"mode": "mouse", "at": [x, y]}
        raise BadRequest("click 需要 selector 或 x/y")

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        if selector:
            if clear:
                self._p().fill(selector, "")
            self._p().type(selector, text, delay=delay_ms)
            return {"mode": "playwright-type", "chars": len(text), "selector": selector}
        self._p().keyboard.type(text, delay=delay_ms)
        return {"mode": "keyboard-type", "chars": len(text)}

    def press_key(self, keys: str) -> dict:
        self._p().keyboard.press(keys)
        return {"combo": keys}

    def scroll(self, *, delta_y=0, delta_x=0, selector=None, x=None, y=None) -> dict:
        if selector:
            self._p().eval_on_selector(selector, "(e, d) => e.scrollBy(d[0], d[1])", [delta_x, delta_y])
            return {"mode": "element", "selector": selector}
        self._p().mouse.wheel(delta_x, delta_y)
        return {"mode": "wheel", "delta_y": delta_y, "delta_x": delta_x}

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        try:
            return self._p().wait_for_function(f"() => ({expression})", timeout=timeout * 1000).json_value()
        except Exception as exc:  # noqa: BLE001
            raise CrawlError(f"wait_for 超时/失败：{exc}", code="TIMEOUT") from exc

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        st = state if state in ("attached", "visible", "hidden", "detached") else "visible"
        try:
            self._p().wait_for_selector(selector, state=st, timeout=timeout * 1000)
            return True
        except Exception:
            return False

    def pdf(self, *, landscape: bool = False) -> bytes:
        return self._p().pdf(landscape=landscape, print_background=True)

    def frames(self) -> list[dict]:
        return [{"url": f.url, "name": f.name, "depth": 0} for f in self._p().frames]

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self._p().set_viewport_size({"width": width, "height": height})
        return {"width": width, "height": height}


def make_session(backend: str | None = None, *, port: int = 9222, timeout: float = 30.0) -> BaseSession:
    want = (backend or "cdp").lower()
    if want in ("cdp", "raw", "auto"):
        return CdpSession(port=port, timeout=timeout)
    if want in ("playwright", "pw"):
        return PlaywrightSession(port=port, timeout=timeout)
    raise BadRequest(f"未知 backend {backend!r}", hint="可选：cdp（默认）| playwright")
