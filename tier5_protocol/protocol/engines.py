"""第五档的引擎层：把四种 HTTP 客户端收敛到同一个调用签名。

设计原则：
- **全部懒加载**：没装 curl_cffi 也能跑 requests，不因为一个可选依赖炸掉整档。
- **统一返回 EngineResult**，屏蔽各家 response 对象的差异。
- 记录真实使用的 engine / impersonate，回填到信封的 `engine` 字段，便于调用方审计。
"""

from __future__ import annotations

import importlib.util
import time
from dataclasses import dataclass, field
from typing import Any

from common.errors import BadRequest, CrawlError, MissingDependency, dep_error

#: 各引擎默认的「看起来像谁」
DEFAULT_IMPERSONATE = "chrome"

#: 引擎优先级：越靠前越强（TLS 指纹伪装能力）
ENGINE_PRIORITY = ["curl_cffi", "tls_client", "httpx", "requests"]

_INSTALL_HINT = "pip install -r tier5_protocol/requirements.txt"


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


@dataclass
class EngineResult:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str
    engine: str
    impersonate: str | None = None
    elapsed_ms: int = 0
    http_version: str | None = None
    set_cookie: list[str] = field(default_factory=list)
    truncated: bool = False
    redirects: list[str] = field(default_factory=list)

    def text(self, encoding: str | None = None) -> str:
        enc = encoding
        if not enc:
            ctype = self.headers.get("content-type", "")
            if "charset=" in ctype:
                enc = ctype.split("charset=", 1)[1].split(";")[0].strip().strip('"')
        for candidate in (enc, "utf-8", "gb18030", "latin-1"):
            if not candidate:
                continue
            try:
                return self.body.decode(candidate, errors="replace")
            except (LookupError, UnicodeDecodeError):
                continue
        return self.body.decode("utf-8", errors="replace")

    def summary(self, *, include_text: bool = True, max_text: int = 2000) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "url": self.url,
            "headers": self.headers,
            "bytes": len(self.body),
            "truncated": self.truncated,
            "http_version": self.http_version,
            "engine": self.engine,
            "impersonate": self.impersonate,
            "elapsed_ms": self.elapsed_ms,
        }
        if self.redirects:
            out["redirects"] = self.redirects
        if include_text:
            text = self.text()
            out["text"] = text[:max_text]
            out["text_truncated"] = len(text) > max_text
        return out


def available_engines() -> dict[str, bool]:
    return {name: _has(name) for name in ENGINE_PRIORITY}


def pick_engine(requested: str | None) -> str:
    avail = available_engines()
    if requested and requested != "auto":
        if requested not in avail:
            raise BadRequest(
                f"未知引擎 {requested!r}",
                hint=f"可选：{', '.join(ENGINE_PRIORITY)}（本机可用：{', '.join(k for k, v in avail.items() if v) or '无'}）",
            )
        if not avail[requested]:
            raise dep_error(requested, tier="tier5", install=f"pip install {requested}  或  {_INSTALL_HINT}")
        return requested
    for name in ENGINE_PRIORITY:
        if avail.get(name):
            return name
    raise MissingDependency(
        "第五档没有任何可用 HTTP 引擎",
        hint=f"安装：{_INSTALL_HINT}",
    )


def list_impersonate_targets(engine: str = "curl_cffi") -> list[str]:
    """返回当前环境实际支持的指纹目标列表。"""
    if engine != "curl_cffi" or not _has("curl_cffi"):
        return []
    targets: list[str] = []
    try:
        from curl_cffi.requests import impersonate as _imp  # type: ignore

        bt = getattr(_imp, "BrowserType", None)
        if bt is not None:
            # BrowserType 是 Enum：取 .value 才是 curl_cffi 真正接受的字符串
            targets = [str(getattr(v, "value", v)) for v in bt]
    except Exception:
        pass
    if not targets:
        try:
            from curl_cffi.requests.impersonate import DEFAULT_CHROME  # type: ignore  # noqa: F401

            targets = ["chrome", "chrome124", "chrome131", "firefox133", "safari17_0", "edge101"]
        except Exception:
            targets = [DEFAULT_IMPERSONATE]
    return sorted(set(targets))


# --------------------------------------------------------------------------- #
# 各引擎实现
# --------------------------------------------------------------------------- #

class BaseEngine:
    name = "base"

    def __init__(self, *, proxy: str | None = None, default_headers: dict[str, str] | None = None):
        self.proxy = proxy
        self.default_headers = dict(default_headers or {})

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        body: Any = None,
        json_body: Any = None,
        cookies: dict[str, str] | None = None,
        impersonate: str | None = None,
        timeout: float = 30.0,
        max_body_bytes: int = 8 * 1024 * 1024,
        allow_redirects: bool = True,
    ) -> EngineResult:
        raise NotImplementedError


def _merge_headers(engine_defaults: dict[str, str], headers: dict[str, str] | None) -> dict[str, str]:
    out = dict(engine_defaults)
    if headers:
        out.update({str(k): str(v) for k, v in headers.items()})
    return out


class CurlCffiEngine(BaseEngine):
    """首选：curl-impersonate 的 Python 封装，能伪造 TLS/JA3 + HTTP2 指纹。"""

    name = "curl_cffi"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        if not _has("curl_cffi"):
            raise dep_error("curl_cffi", tier="tier5", install="pip install curl_cffi")
        from curl_cffi import requests as creq  # type: ignore

        self._creq = creq

    def request(self, method, url, *, headers=None, params=None, body=None, json_body=None,
                cookies=None, impersonate=None, timeout=30.0, max_body_bytes=8 * 1024 * 1024,
                allow_redirects=True) -> EngineResult:
        imp = impersonate or DEFAULT_IMPERSONATE
        kwargs: dict[str, Any] = {
            "headers": _merge_headers(self.default_headers, headers),
            "impersonate": imp,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        }
        if self.proxy:
            kwargs["proxy"] = self.proxy
        if params:
            kwargs["params"] = params
        if cookies:
            kwargs["cookies"] = cookies
        if json_body is not None:
            kwargs["json"] = json_body
        elif body is not None:
            kwargs["data"] = body

        t0 = time.monotonic()
        resp = self._creq.request(method.upper(), url, **kwargs)
        elapsed = int((time.monotonic() - t0) * 1000)

        content = resp.content or b""
        truncated = len(content) > max_body_bytes
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        set_cookie = resp.headers.get_list("set-cookie") if hasattr(resp.headers, "get_list") else []

        return EngineResult(
            status=resp.status_code,
            headers=hdrs,
            body=content[:max_body_bytes] if truncated else content,
            url=str(resp.url),
            engine=self.name,
            impersonate=imp,
            elapsed_ms=elapsed,
            http_version=str(getattr(resp, "http_version", "") or "") or None,
            set_cookie=list(set_cookie or []),
            truncated=truncated,
            redirects=[str(h.url) for h in (resp.history or [])],
        )


class TlsClientEngine(BaseEngine):
    """备选：另一套独立实现的 TLS 指纹库。"""

    name = "tls_client"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        if not _has("tls_client"):
            raise dep_error("tls_client", tier="tier5", install="pip install tls-client")

    def _session(self, impersonate: str):
        import tls_client  # type: ignore

        ident = impersonate if impersonate and impersonate != DEFAULT_IMPERSONATE else "chrome_120"
        return tls_client.Session(client_identifier=ident, random_tls_extension_order=True)

    def request(self, method, url, *, headers=None, params=None, body=None, json_body=None,
                cookies=None, impersonate=None, timeout=30.0, max_body_bytes=8 * 1024 * 1024,
                allow_redirects=True) -> EngineResult:
        sess = self._session(impersonate or DEFAULT_IMPERSONATE)
        if params:
            from urllib.parse import urlencode

            url = f"{url}{'&' if '?' in url else '?'}{urlencode(params, doseq=True)}"
        kwargs: dict[str, Any] = {
            "headers": _merge_headers(self.default_headers, headers),
            "timeout_seconds": int(timeout),
            "allow_redirects": allow_redirects,
        }
        if self.proxy:
            kwargs["proxy"] = self.proxy
        if cookies:
            kwargs["cookies"] = cookies
        if json_body is not None:
            kwargs["json"] = json_body
        elif body is not None:
            kwargs["data"] = body

        t0 = time.monotonic()
        resp = sess.execute_request(method=method.upper(), url=url, **kwargs)
        elapsed = int((time.monotonic() - t0) * 1000)
        content = resp.content or b""
        truncated = len(content) > max_body_bytes
        hdrs = {k.lower(): v for k, v in dict(resp.headers).items()}
        return EngineResult(
            status=resp.status_code,
            headers=hdrs,
            body=content[:max_body_bytes] if truncated else content,
            url=str(resp.url),
            engine=self.name,
            impersonate=impersonate or DEFAULT_IMPERSONATE,
            elapsed_ms=elapsed,
            set_cookie=[v for k, v in hdrs.items() if k == "set-cookie"],
            truncated=truncated,
        )


class RequestsEngine(BaseEngine):
    """兜底：无任何指纹伪装，但兼容性最好。"""

    name = "requests"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        if not _has("requests"):
            raise dep_error("requests", tier="tier5", install="pip install requests")

    def request(self, method, url, *, headers=None, params=None, body=None, json_body=None,
                cookies=None, impersonate=None, timeout=30.0, max_body_bytes=8 * 1024 * 1024,
                allow_redirects=True) -> EngineResult:
        import requests  # type: ignore

        kwargs: dict[str, Any] = {
            "headers": _merge_headers(self.default_headers, headers),
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        }
        if self.proxy:
            kwargs["proxies"] = {"http": self.proxy, "https": self.proxy}
        if params:
            kwargs["params"] = params
        if cookies:
            kwargs["cookies"] = cookies
        if json_body is not None:
            kwargs["json"] = json_body
        elif body is not None:
            kwargs["data"] = body

        t0 = time.monotonic()
        resp = requests.request(method.upper(), url, **kwargs)
        elapsed = int((time.monotonic() - t0) * 1000)
        content = resp.content or b""
        truncated = len(content) > max_body_bytes
        return EngineResult(
            status=resp.status_code,
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=content[:max_body_bytes] if truncated else content,
            url=resp.url,
            engine=self.name,
            impersonate=None,
            elapsed_ms=elapsed,
            http_version={10: "HTTP/1.0", 11: "HTTP/1.1"}.get(getattr(resp.raw, "version", 0)),
            set_cookie=resp.raw.headers.get_all("set-cookie") if hasattr(resp.raw, "headers") else [],
            truncated=truncated,
            redirects=[h.url for h in (resp.history or [])],
        )


class HttpxEngine(BaseEngine):
    """可选：需要 HTTP/2 或 async 场景时用。"""

    name = "httpx"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        if not _has("httpx"):
            raise dep_error("httpx", tier="tier5", install="pip install 'httpx[http2]'")

    def request(self, method, url, *, headers=None, params=None, body=None, json_body=None,
                cookies=None, impersonate=None, timeout=30.0, max_body_bytes=8 * 1024 * 1024,
                allow_redirects=True) -> EngineResult:
        import httpx  # type: ignore

        kwargs: dict[str, Any] = {
            "headers": _merge_headers(self.default_headers, headers),
            "timeout": timeout,
            "follow_redirects": allow_redirects,
            "http2": True,
        }
        if self.proxy:
            kwargs["proxy"] = self.proxy
        if params:
            kwargs["params"] = params
        if cookies:
            kwargs["cookies"] = cookies
        if json_body is not None:
            kwargs["json"] = json_body
        elif body is not None:
            kwargs["content"] = body

        t0 = time.monotonic()
        with httpx.Client(**kwargs) as client:
            resp = client.request(method.upper(), url)
        elapsed = int((time.monotonic() - t0) * 1000)
        content = resp.content or b""
        truncated = len(content) > max_body_bytes
        return EngineResult(
            status=resp.status_code,
            headers={k.lower(): v for k, v in resp.headers.multi_items() or resp.headers.items()},
            body=content[:max_body_bytes] if truncated else content,
            url=str(resp.url),
            engine=self.name,
            impersonate=None,
            elapsed_ms=elapsed,
            http_version=resp.http_version,
            set_cookie=resp.headers.get_list("set-cookie"),
            truncated=truncated,
            redirects=[str(h.url) for h in resp.history],
        )


_ENGINES: dict[str, type[BaseEngine]] = {
    "curl_cffi": CurlCffiEngine,
    "tls_client": TlsClientEngine,
    "requests": RequestsEngine,
    "httpx": HttpxEngine,
}


def get_engine(name: str, *, proxy: str | None = None, default_headers: dict[str, str] | None = None) -> BaseEngine:
    cls = _ENGINES.get(name)
    if cls is None:
        raise CrawlError(f"未注册引擎 {name!r}", code="BAD_REQUEST")
    return cls(proxy=proxy, default_headers=default_headers)
