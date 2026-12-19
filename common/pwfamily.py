"""Playwright 家族的会话实现（Playwright / Patchright 共用一套代码）。

第二/三/四档对它的用法不同：
- **第二档**：连一个已经开着的真实浏览器（`connect_over_cdp`）——所以第二档自己实现，不用这个文件；
- **第三档**：用 Patchright 启动，带尽可能干净的启动参数与指纹补丁；
- **第四档**：用 Playwright 启动，标准 headless/headed。

这里只做「启动 + 驱动」这一件事，参数全部显式暴露，便于调用方按档位调节。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .errors import BadRequest, CrawlError, MissingDependency
from .session import BaseSession

#: Playwright 默认会给的「自动化身份证」，一律去掉
_DEFAULT_ARGS_TO_DROP = [
    "--enable-automation",
    "--disable-component-extensions-with-background-pages",
    "--disable-background-networking",
]

#: 温和的启动参数：不影响指纹，只是关掉一些无关功能
_BASE_ARGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate,ChromeWhatsNewUI,PrivacySandboxSettings4,OptimizationHints,MediaRouter",
    "--disable-infobars",
    "--hide-crash-restore-bubble",
]

#: 可选的指纹补丁（对未打补丁的 Playwright 有用；Patchright 本身已处理 CDP 泄漏）
STEALTH_INIT_JS = r"""
(() => {
  // 1) navigator.webdriver
  try { Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true }); } catch (e) {}
  // 2) 插件与 mimeTypes（无头默认是空的，这里补成常见形态）
  try {
    if (!navigator.plugins || navigator.plugins.length === 0) {
      const mk = (name, filename, desc) => ({ name, filename, description: desc, length: 1 });
      const fake = [mk('PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
                    mk('Chrome PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
                    mk('Chromium PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format')];
      Object.defineProperty(navigator, 'plugins', { get: () => fake, configurable: true });
    }
  } catch (e) {}
  // 3) languages 一致性
  try {
    if (!navigator.languages || navigator.languages.length === 0) {
      Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'], configurable: true });
    }
  } catch (e) {}
  // 4) window.chrome（真实 Chrome 有，Chromium 无头常缺）
  try {
    if (!window.chrome) { window.chrome = { runtime: {}, loadTimes: function(){}, csi: function(){} }; }
  } catch (e) {}
  // 5) permissions.query 的 notification 一致性
  try {
    const orig = window.navigator.permissions.query;
    window.navigator.permissions.query = (p) => (
      p && p.name === 'notifications'
        ? Promise.resolve({ state: Notification.permission, onchange: null })
        : orig.call(window.navigator.permissions, p)
    );
  } catch (e) {}
  // 6) WebGL vendor/renderer 不能是 SwiftShader（那是无头铁证）
  try {
    const patch = (proto) => {
      if (!proto) return;
      const getParameter = proto.getParameter;
      proto.getParameter = function (p) {
        if (p === 37445) return 'Google Inc. (Intel)';
        if (p === 37446) return 'ANGLE (Intel, Intel(R) UHD Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)';
        return getParameter.apply(this, [p]);
      };
    };
    patch(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
    patch(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);
  } catch (e) {}
})();
"""


def load_playwright_module(module: str = "playwright"):
    """返回 (sync_playwright, 真实模块名)。patchright 是 Playwright 的 drop-in 替代。"""
    name = (module or "playwright").lower()
    try:
        if name in ("patchright", "patch"):
            from patchright.sync_api import sync_playwright  # type: ignore

            return sync_playwright, "patchright"
        from playwright.sync_api import sync_playwright  # type: ignore

        return sync_playwright, "playwright"
    except ImportError as exc:
        raise MissingDependency(
            name,
            hint="pip install patchright  # 或  pip install playwright && playwright install chromium",
            detail={"tier": "tier3/tier4", "module": name},
        ) from exc


class PlaywrightFamilySession(BaseSession):
    """用 Playwright/Patchright 启动并驱动浏览器。

    关键参数（都从请求的 params 透传）：
        headless          是否无头（第三档建议 false）
        channel           'chrome' / 'msedge' —— 用系统真实品牌浏览器
        executable_path   直接指定二进制
        user_data_dir     指定则走 launch_persistent_context（保留登录态与扩展）
        profile_directory 持久 profile 里的哪个子 profile
        proxy              'http://user:pass@host:port' 或 {server,...}
        viewport / locale / timezone_id / user_agent / color_scheme
        args              额外启动参数（会自动剔除自动化标志）
        stealth_js        是否注入指纹补丁脚本，默认按引擎决定
        storage_state     载入保存过的登录态 JSON 路径
    """

    backend = "playwright-family"

    def __init__(self, *, module: str = "playwright", timeout: float = 30.0, **_: Any):
        super().__init__(timeout=timeout)
        self.module = module
        self._sync_pw = None
        self._pw = None
        self._browser = None
        self._ctx = None
        self.page = None
        self.launch_info: dict[str, Any] = {}

    # ------------------------------------------------------------------ #
    # 启动
    # ------------------------------------------------------------------ #

    def launch(
        self,
        *,
        headless: bool = False,
        channel: str | None = None,
        executable_path: str | None = None,
        user_data_dir: str | None = None,
        profile_directory: str | None = None,
        proxy: Any = None,
        viewport: dict | None = None,
        locale: str | None = None,
        timezone_id: str | None = None,
        user_agent: str | None = None,
        color_scheme: str | None = None,
        args: list[str] | None = None,
        stealth_js: bool | None = None,
        storage_state: str | None = None,
        slow_mo_ms: int = 0,
        extra_http_headers: dict | None = None,
        device_scale_factor: float | None = None,
        url: str | None = None,
        wait_until: str = "load",
    ) -> "PlaywrightFamilySession":
        sync_playwright, real = load_playwright_module(self.module)
        self.module = real
        self._sync_pw = sync_playwright
        self._pw = sync_playwright().start()

        clean_args = [a for a in (args or []) if a.split("=", 1)[0] not in _DEFAULT_ARGS_TO_DROP]
        launch_args = [*_BASE_ARGS, *clean_args]

        ctx_kwargs: dict[str, Any] = {}
        if proxy:
            ctx_kwargs["proxy"] = {"server": proxy} if isinstance(proxy, str) else proxy
        if viewport:
            ctx_kwargs["viewport"] = viewport
        if device_scale_factor:
            ctx_kwargs["device_scale_factor"] = device_scale_factor
        if locale:
            ctx_kwargs["locale"] = locale
        if timezone_id:
            ctx_kwargs["timezone_id"] = timezone_id
        if user_agent:
            ctx_kwargs["user_agent"] = user_agent
        if color_scheme:
            ctx_kwargs["color_scheme"] = color_scheme
        if extra_http_headers:
            ctx_kwargs["extra_http_headers"] = extra_http_headers

        # 启动参数里要剔除的默认开关（去掉自动化身份证）
        ignore_default_args = ["--enable-automation", "--disable-component-extensions-with-background-pages"]

        common_launch: dict[str, Any] = {
            "headless": headless,
            "args": launch_args,
            "ignore_default_args": ignore_default_args,
            "slow_mo": slow_mo_ms,
        }
        if channel:
            common_launch["channel"] = channel
        if executable_path:
            common_launch["executable_path"] = executable_path

        try:
            if user_data_dir:
                Path(user_data_dir).mkdir(parents=True, exist_ok=True)
                if profile_directory:
                    # Chromium 的 --profile-directory 走 args，持久化 context 不接受该参数
                    common_launch["args"] = [*launch_args, f"--profile-directory={profile_directory}"]
                self._ctx = self._pw.chromium.launch_persistent_context(str(user_data_dir), **common_launch,
                                                                       **ctx_kwargs)
                self._browser = self._ctx.browser
                self.launch_info = {"mode": "persistent-context", "headless": headless,
                                    "user_data_dir": str(user_data_dir), "channel": channel,
                                    "executable_path": executable_path, "engine": real}
            else:
                if storage_state:
                    ctx_kwargs["storage_state"] = storage_state
                self._browser = self._pw.chromium.launch(**common_launch)
                self._ctx = self._browser.new_context(**ctx_kwargs)
                self.launch_info = {"mode": "fresh-context", "headless": headless,
                                    "channel": channel, "executable_path": executable_path,
                                    "storage_state": storage_state, "engine": real}
        except MissingDependency:
            raise
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise CrawlError(
                f"启动浏览器失败：{type(exc).__name__}: {exc}",
                code="BROWSER_NOT_FOUND" if "Executable doesn't exist" in str(exc) else "RUNTIME_ERROR",
                hint="如果提示浏览器不存在：改用系统浏览器（channel='msedge'/'chrome' 或 executable_path），"
                     "或跑 playwright install chromium（可用 PLAYWRIGHT_DOWNLOAD_HOST 走国内镜像）",
            ) from exc

        use_stealth = stealth_js
        if use_stealth is None:
            use_stealth = real != "patchright"  # patchright 已处理 CDP 泄漏，不必再叠
        if use_stealth:
            self._ctx.add_init_script(STEALTH_INIT_JS)
            self.launch_info["stealth_init_script"] = True

        pages = list(getattr(self._ctx, "pages", []) or [])
        self.page = pages[0] if pages else self._ctx.new_page()
        self.launch_info["args"] = common_launch.get("args")
        if url:
            self.navigate(str(url), wait_until=wait_until)
        return self

    def open(self, **kw: Any) -> "PlaywrightFamilySession":
        # 已经 launch 过就直接复用；否则报错——第三/四档必须先 launch
        if self.page is None:
            raise CrawlError("会话还没启动", code="SESSION_NOT_FOUND", hint="先调用 launch/start action")
        if kw.get("url"):
            self.navigate(str(kw["url"]), wait_until=str(kw.get("wait_until", "load")))
        return self

    def close(self) -> None:
        for closer in (
            lambda: self._ctx and self._ctx.close(),
            lambda: self._browser and self._browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._ctx = self._browser = self._pw = self.page = None

    def _p(self):
        if self.page is None:
            raise CrawlError("页面未就绪", code="SESSION_NOT_FOUND")
        return self.page

    # ------------------------------------------------------------------ #
    # 接口实现
    # ------------------------------------------------------------------ #

    def version(self) -> dict:
        out: dict[str, Any] = {"engine": self.module, **{k: v for k, v in self.launch_info.items()}}
        try:
            out["browser_version"] = self._browser.version if self._browser else None
            out["user_agent"] = self._p().evaluate("navigator.userAgent")
        except Exception:
            pass
        return out

    def list_targets(self) -> list[dict]:
        return [{"id": f"page-{i}", "type": "page", "title": p.title(), "url": p.url}
                for i, p in enumerate(self._ctx.pages)]

    def pick_page(self, *, url_contains=None, title_contains=None, index=0,
                  create=False, new_url="about:blank") -> dict:
        pages = list(self._ctx.pages)
        for p in pages:
            if url_contains and url_contains.lower() in (p.url or "").lower():
                self.page = p
                return {"id": f"page-{pages.index(p)}", "url": p.url, "title": p.title()}
            if title_contains and title_contains.lower() in (p.title() or "").lower():
                self.page = p
                return {"id": f"page-{pages.index(p)}", "url": p.url, "title": p.title()}
        if create:
            self.page = self._ctx.new_page()
            if new_url:
                self._p().goto(new_url, timeout=self.timeout * 1000)
            return {"id": "new", "url": self._p().url, "title": self._p().title()}
        if pages:
            self.page = pages[min(index, len(pages) - 1)]
            return {"id": f"page-{index}", "url": self.page.url, "title": self.page.title()}
        self.page = self._ctx.new_page()
        return {"id": "new", "url": self.page.url, "title": ""}

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        wu = {"load": "load", "domcontentloaded": "domcontentloaded", "networkidle": "networkidle",
              "none": "commit"}.get(wait_until, "load")
        resp = self._p().goto(url, wait_until=wu, timeout=self.timeout * 1000)
        return {"url": self._p().url, "status": resp.status if resp else None, "waited": wu,
                "title": self._p().title()}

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
        if selector:
            try:
                self._p().click(selector, button=button, click_count=clicks,
                                timeout=self.timeout * 1000, no_wait_after=True)
                return {"mode": "selector-click", "selector": selector, "clicks": clicks}
            except Exception as exc:  # noqa: BLE001
                if mode == "js":
                    self._p().eval_on_selector(selector, "e => e.click()")
                    return {"mode": "js", "selector": selector}
                raise CrawlError(f"点击失败：{exc}", code="RUNTIME_ERROR") from exc
        if x is not None and y is not None:
            self._p().mouse.click(x, y, button=button, click_count=clicks)
            return {"mode": "mouse", "at": [x, y], "clicks": clicks}
        raise BadRequest("click 需要 selector 或 x/y")

    def type_text(self, text: str, *, selector=None, clear=False, mode="auto", delay_ms=0) -> dict:
        if selector:
            if clear:
                self._p().fill(selector, "")
            self._p().type(selector, text, delay=delay_ms)
            return {"mode": "selector-type", "chars": len(text), "selector": selector}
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
            handle = self._p().wait_for_function(f"() => ({expression})", timeout=timeout * 1000)
            return handle.json_value()
        except Exception:
            return None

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
        return [{"url": f.url, "name": f.name} for f in self._p().frames]

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        self._p().set_viewport_size({"width": width, "height": height})
        return {"width": width, "height": height}

    # ---- 额外能力（第三/四档常用）----
    def save_state(self, path: str | Path) -> dict:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._ctx.storage_state(path=str(p))
        return {"path": str(p.resolve()), "bytes": p.stat().st_size}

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

    def wait_for_human(self, *, timeout_s: float = 300.0, poll_s: float = 2.0,
                       until_expression: str | None = None,
                       ready_file: str | None = None) -> dict:
        """等一个真人操作完成（登录、过验证码）。

        三种结束条件，满足任一即返回：
        1. `until_expression` 返回真值；
        2. `ready_file` 出现（外部放一个文件即可——最省事的跨进程信号）；
        3. 超时。
        """
        t0 = time.monotonic()
        deadline = t0 + timeout_s
        while time.monotonic() < deadline:
            if until_expression:
                try:
                    if self.eval(f"(() => {{ try {{ return !!({until_expression}); }} catch (e) {{ return false; }} }})()"):
                        return {"waited_s": round(time.monotonic() - t0, 1), "reason": "expression"}
                except CrawlError:
                    pass
            if ready_file and Path(ready_file).is_file():
                return {"waited_s": round(time.monotonic() - t0, 1), "reason": "ready_file"}
            time.sleep(poll_s)
        return {"waited_s": round(time.monotonic() - t0, 1), "reason": "timeout"}
