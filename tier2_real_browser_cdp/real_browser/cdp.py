"""极简 CDP 客户端（纯 stdlib + websocket-client，不依赖 Playwright）。

为什么不直接用 Playwright：
- Playwright 的 `connect_over_cdp` 会接管整个浏览器，适合「我要控制它」；
- 但很多时候你只想**读**一个已经开着的真实浏览器（拿到它的登录态、当前页面内容），
  不想让任何自动化框架介入。这时一条裸 CDP WebSocket 就够了，也少一层指纹。

协议要点：
- HTTP 端点 http://127.0.0.1:<port>/json/* 用于发现 target；
- 真正的命令走 WebSocket，`{id, method, params, sessionId?}` -> `{id, result|error}`；
- 用 flatten 模式（`Target.attachToTarget(flatten=true)`）在同一连接上管多个 target，
  比老的 `Target.sendMessageToTarget` 好打理得多。
"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlparse

from common.errors import CrawlError

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore

try:
    import websocket  # websocket-client
except ImportError:  # pragma: no cover
    websocket = None  # type: ignore


@dataclass
class Target:
    id: str
    type: str
    title: str
    url: str
    ws_url: str | None = None
    attached: bool = False
    raw: dict = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "id": self.id, "type": self.type, "title": self.title,
            "url": self.url, "attached": self.attached,
        }


class CDPError(CrawlError):
    code = "RUNTIME_ERROR"


class CDPClient:
    """一个浏览器级别的 CDP 连接，可挂多个 session。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 9222, *, timeout: float = 30.0):
        if websocket is None:
            from common.errors import dep_error

            raise dep_error("websocket-client", tier="tier2", install="pip install websocket-client")
        self.host = host
        self.port = port
        self.timeout = timeout
        self._ws = None
        self._lock = threading.RLock()
        self._id = 0
        self._pending: dict[int, dict] = {}
        self._events: list[dict] = []
        self._closed = False

    # ---------------- HTTP 发现 ----------------
    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _http(self, method: str, path: str, *, timeout: float | None = None) -> Any:
        if requests is None:
            from common.errors import dep_error

            raise dep_error("requests", tier="tier2", install="pip install requests")
        url = f"{self.base}{path}"
        try:
            r = requests.request(method, url, timeout=timeout or min(self.timeout, 10))
        except Exception as exc:  # noqa: BLE001
            raise CDPError(
                f"连不上调试端口 {self.base}：{type(exc).__name__}: {exc}",
                code="CONNECT_FAILED",
                hint="先跑 action=launch 启动带 --remote-debugging-port 的浏览器，或确认端口/进程还在",
            ) from exc
        if r.status_code >= 400:
            raise CDPError(f"{method} {path} 返回 {r.status_code}: {r.text[:200]}", code="HTTP_ERROR")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def version(self) -> dict:
        return self._http("GET", "/json/version") or {}

    def list_targets(self, *, include_non_page: bool = False) -> list[Target]:
        raw = self._http("GET", "/json/list") or []
        out: list[Target] = []
        for t in raw:
            if not include_non_page and t.get("type") not in ("page", "webview"):
                continue
            out.append(Target(
                id=t.get("id", ""), type=t.get("type", ""),
                title=t.get("title", ""), url=t.get("url", ""),
                ws_url=t.get("webSocketDebuggerUrl"),
                attached=bool(t.get("attached")),
                raw=t,
            ))
        return out

    def new_tab(self, url: str = "about:blank") -> Target:
        """Chrome 111+ 要求用 PUT；老版本是 GET。两个都试。"""
        path = f"/json/new?{quote(url, safe='')}"
        try:
            t = self._http("PUT", path)
        except CDPError:
            t = self._http("GET", path)
        if not isinstance(t, dict):
            raise CDPError("新建标签页失败：调试端点返回了非预期内容", code="RUNTIME_ERROR")
        return Target(id=t.get("id", ""), type=t.get("type", "page"),
                      title=t.get("title", ""), url=t.get("url", ""),
                      ws_url=t.get("webSocketDebuggerUrl"))

    def activate(self, target_id: str) -> None:
        self._http("GET", f"/json/activate/{target_id}", timeout=5)

    def close_tab(self, target_id: str) -> None:
        self._http("GET", f"/json/close/{target_id}", timeout=5)

    # ---------------- WebSocket 命令 ----------------
    def connect(self) -> "CDPClient":
        if self._ws is not None:
            return self
        info = self.version()
        ws_url = info.get("webSocketDebuggerUrl")
        if not ws_url:
            raise CDPError("调试端点没有给出 webSocketDebuggerUrl", code="CONNECT_FAILED")
        parsed = urlparse(ws_url)
        # 关键：不发 Origin 头。带了 Origin 就需要服务端开 --remote-allow-origins，
        # 不带则大多数版本直接放行，少一个改动真实浏览器的理由。
        self._ws = websocket.create_connection(
            ws_url,
            timeout=self.timeout,
            suppress_origin=True,
            max_size=64 * 1024 * 1024,
        )
        return self

    def close(self) -> None:
        self._closed = True
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def __enter__(self) -> "CDPClient":
        return self.connect()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def call(self, method: str, params: dict | None = None, *, session_id: str | None = None,
             timeout: float | None = None) -> dict:
        """发一条 CDP 命令并等它的响应。中间穿插的事件被收集到 self._events。"""
        if self._ws is None:
            self.connect()
        assert self._ws is not None
        with self._lock:
            self._id += 1
            mid = self._id
            msg: dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
            if session_id:
                msg["sessionId"] = session_id
            self._ws.send(json.dumps(msg))
            deadline = time.monotonic() + (timeout or self.timeout)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CDPError(f"CDP 命令超时：{method}", code="TIMEOUT")
                self._ws.settimeout(remaining)
                try:
                    raw = self._ws.recv()
                except Exception as exc:  # noqa: BLE001
                    if "timed out" in str(exc).lower():
                        raise CDPError(f"CDP 命令超时：{method}", code="TIMEOUT") from exc
                    raise CDPError(f"CDP 连接中断：{exc}", code="CONNECT_FAILED") from exc
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                if payload.get("id") == mid:
                    if "error" in payload:
                        err = payload["error"]
                        raise CDPError(
                            f"{method} 失败：{err.get('message')}",
                            code="RUNTIME_ERROR",
                            detail={"cdp_error": err, "method": method},
                        )
                    return payload.get("result", {})
                if "method" in payload:
                    self._events.append(payload)
                    if len(self._events) > 5000:
                        del self._events[:1000]

    def attach(self, target: Target | str) -> str:
        """附加到某个 target，返回 sessionId（flatten 模式，复用同一条 WebSocket）。"""
        tid = target.id if isinstance(target, Target) else target
        res = self.call("Target.attachToTarget", {"targetId": tid, "flatten": True})
        sid = res.get("sessionId")
        if not sid:
            raise CDPError("attachToTarget 没有返回 sessionId", code="RUNTIME_ERROR")
        return sid

    def detach(self, session_id: str) -> None:
        try:
            self.call("Target.detachFromTarget", {"sessionId": session_id})
        except CDPError:
            pass

    def drain_events(self) -> list[dict]:
        ev = self._events
        self._events = []
        return ev

    # ---------------- 便捷封装 ----------------
    def pick_page(self, *, url_contains: str | None = None, title_contains: str | None = None,
                  index: int = 0, create: bool = False, new_url: str = "about:blank") -> Target:
        pages = self.list_targets()
        if url_contains:
            pages = [p for p in pages if url_contains.lower() in p.url.lower()]
        if title_contains:
            pages = [p for p in pages if title_contains.lower() in p.title.lower()]
        if pages:
            return pages[min(index, len(pages) - 1)]
        if create:
            return self.new_tab(new_url)
        raise CrawlError(
            "没有匹配的页面 target",
            code="TARGET_NOT_FOUND",
            hint="先 action=open 开一个标签页，或用 action=targets 看看现有页面",
        )

    def evaluate(self, session_id: str, expression: str, *, await_promise: bool = True,
                 return_by_value: bool = True, timeout: float | None = None) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": return_by_value,
                "userGesture": True,
            },
            session_id=session_id,
            timeout=timeout,
        )
        if res.get("exceptionDetails"):
            det = res["exceptionDetails"]
            msg = det.get("exception", {}).get("description") or det.get("text") or "JS 执行异常"
            raise CDPError(f"eval 失败：{msg}", code="RUNTIME_ERROR", detail={"exception": det})
        inner = res.get("result", {})
        return inner.get("value") if return_by_value else inner

    def screenshot(self, session_id: str, *, full_page: bool = False, fmt: str = "png",
                   quality: int | None = None, clip: dict | None = None) -> bytes:
        params: dict[str, Any] = {"format": fmt, "captureBeyondViewport": full_page}
        if quality is not None and fmt in ("jpeg", "webp"):
            params["quality"] = quality
        if clip:
            params["clip"] = {**clip, "scale": clip.get("scale", 1)}
        if full_page and not clip:
            metrics = self.call("Page.getLayoutMetrics", session_id=session_id)
            size = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
            if size.get("width") and size.get("height"):
                params["clip"] = {"x": 0, "y": 0, "width": size["width"],
                                  "height": size["height"], "scale": 1}
        res = self.call("Page.captureScreenshot", params, session_id=session_id)
        data = res.get("data")
        if not data:
            raise CDPError("captureScreenshot 没有返回数据", code="RUNTIME_ERROR")
        return base64.b64decode(data)

    def set_viewport(self, session_id: str, width: int, height: int, *, dsf: float = 1.0,
                     mobile: bool = False) -> None:
        self.call("Emulation.setDeviceMetricsOverride",
                  {"width": width, "height": height, "deviceScaleFactor": dsf, "mobile": mobile},
                  session_id=session_id)

    def navigate(self, session_id: str, url: str, *, wait_until: str = "load",
                 timeout: float = 30.0) -> dict:
        self.call("Page.enable", session_id=session_id)
        res = self.call("Page.navigate", {"url": url}, session_id=session_id)
        if res.get("errorText"):
            raise CrawlError(f"导航失败：{res['errorText']}", code="NAVIGATION_FAILED",
                             detail=res)
        if wait_until != "none":
            self.wait_for_load(session_id, timeout=timeout, until=wait_until)
        return res

    def wait_for_load(self, session_id: str, *, timeout: float = 30.0, until: str = "load") -> bool:
        """等页面加载完成。用 readyState 轮询 —— 比死等 Page.loadEventFired 事件靠谱。"""
        expr = "document.readyState"
        want = {"load": ("complete",), "domcontentloaded": ("interactive", "complete"),
                "networkidle": ("complete",)}.get(until, ("complete",))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                state = self.evaluate(session_id, expr, await_promise=False, timeout=5)
            except CDPError:
                state = None
            if state in want:
                if until == "networkidle":
                    # 再等等有没有新的网络活动（粗判：资源数不再增长）
                    n1 = self.evaluate(session_id, "performance.getEntriesByType('resource').length",
                                       await_promise=False, timeout=5)
                    time.sleep(0.5)
                    n2 = self.evaluate(session_id, "performance.getEntriesByType('resource').length",
                                       await_promise=False, timeout=5)
                    if n1 == n2:
                        return True
                    continue
                return True
            time.sleep(0.1)
        return False

    def wait_for(self, session_id: str, expression: str, *, timeout: float = 15.0,
                 interval: float = 0.25) -> Any:
        """轮询 JS 表达式直到返回真值。返回值本身（便于拿到元素属性）。"""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.evaluate(session_id, f"(() => {{ try {{ return ({expression}); }} catch (e) {{ return null; }} }})()",
                                     await_promise=True, timeout=10)
            except CDPError as exc:
                last = {"_error": str(exc)}
            if last:
                return last
            time.sleep(interval)
        return None
