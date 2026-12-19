"""浏览器会话协议 —— 第二/三/四档共用的最小接口。

各档的引擎（CDP 裸协议、Playwright、Patchright、nodriver、SeleniumBase、Selenium…）
只要实现这些方法，就能被同一套 action 层和步骤执行器驱动，
调用方不必为每一档学一套 API。
"""

from __future__ import annotations

from typing import Any


class BaseSession:
    """会话接口。方法签名刻意贴近 Playwright/CDP 的公共交集。"""

    backend = "base"

    def __init__(self, *, timeout: float = 30.0, **_: Any):
        self.timeout = timeout

    # ---- 生命周期 ----
    def open(self, **kw: Any) -> "BaseSession":
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def __enter__(self) -> "BaseSession":
        return self.open()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---- 能力 ----
    def version(self) -> dict:
        raise NotImplementedError

    def list_targets(self) -> list[dict]:
        raise NotImplementedError

    def pick_page(self, *, url_contains: str | None = None, title_contains: str | None = None,
                  index: int = 0, create: bool = False, new_url: str = "about:blank") -> dict:
        raise NotImplementedError

    def navigate(self, url: str, *, wait_until: str = "load") -> dict:
        raise NotImplementedError

    def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        raise NotImplementedError

    def content(self, *, selector: str | None = None, outer: bool = True) -> str:
        raise NotImplementedError

    def screenshot(self, *, full_page: bool = False, selector: str | None = None,
                   fmt: str = "png") -> bytes:
        raise NotImplementedError

    def get_cookies(self, *, urls: Any = None, include_values: bool = True) -> list[dict]:
        raise NotImplementedError

    def set_cookies(self, cookies: list[dict]) -> int:
        raise NotImplementedError

    def storage(self, kind: str = "local", *, action: str = "dump", key: str | None = None,
                value: str | None = None) -> Any:
        raise NotImplementedError

    def click(self, *, selector: str | None = None, x: float | None = None, y: float | None = None,
              button: str = "left", clicks: int = 1, mode: str = "auto") -> dict:
        raise NotImplementedError

    def type_text(self, text: str, *, selector: str | None = None, clear: bool = False,
                  mode: str = "auto", delay_ms: int = 0) -> dict:
        raise NotImplementedError

    def press_key(self, keys: str) -> dict:
        raise NotImplementedError

    def scroll(self, *, delta_y: int = 0, delta_x: int = 0, selector: str | None = None,
               x: float | None = None, y: float | None = None) -> dict:
        raise NotImplementedError

    def wait_for(self, expression: str, *, timeout: float = 15.0) -> Any:
        raise NotImplementedError

    def wait_for_selector(self, selector: str, *, timeout: float = 15.0, state: str = "visible") -> bool:
        raise NotImplementedError

    def pdf(self, *, landscape: bool = False) -> bytes:
        raise NotImplementedError

    def frames(self) -> list[dict]:
        raise NotImplementedError

    def set_viewport(self, width: int, height: int, *, dsf: float = 1.0) -> dict:
        raise NotImplementedError
