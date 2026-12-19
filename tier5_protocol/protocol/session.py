"""可持久化的 Cookie 会话。

为什么不用各引擎自带的 session：
- curl_cffi / requests / httpx 的 cookie 容器互不兼容；
- CLI 每次调用都是新进程，内存态 session 无法跨调用复用。

所以这里自己维护一个「引擎无关」的 cookie 存储，落盘成 JSON，
调用方只要带上 `session` 参数就能跨进程保持登录态。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from common.errors import BadRequest

_SIMPLE_COOKIE = re.compile(r"^\s*([^=;\s]+)\s*=\s*([^;]*)\s*(;.*)?$")


def state_dir() -> Path:
    env = os.environ.get("CRAWBASE_STATE_DIR")
    if env:
        d = Path(env)
    else:
        d = Path(__file__).resolve().parents[2] / ".state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sessions_dir() -> Path:
    d = state_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _domain_of(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host.lower()


def _domain_match(cookie_domain: str, host: str) -> bool:
    cd = cookie_domain.lstrip(".").lower()
    h = host.lower()
    return h == cd or h.endswith("." + cd)


class CookieStore:
    """极简 cookie jar：domain/path 匹配 + JSON 持久化。"""

    def __init__(self, session_id: str, *, proxy: str | None = None, headers: dict | None = None):
        self.id = session_id
        self.proxy = proxy
        self.headers = headers or {}
        #: [{"name","value","domain","path","secure","expires","http_only"}]
        self.cookies: list[dict] = []
        self.created_at: float = time.time()
        self.updated_at: float = self.created_at

    # ---------------- 持久化 ----------------
    @property
    def path(self) -> Path:
        return _sessions_dir() / f"{self.id}.json"

    @classmethod
    def open(cls, session_id: str, *, proxy: str | None = None, headers: dict | None = None) -> "CookieStore":
        if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
            raise BadRequest("session 只能是普通文件名（不含路径分隔符）")
        store = cls(session_id, proxy=proxy, headers=headers)
        if store.path.is_file():
            try:
                raw = json.loads(store.path.read_text(encoding="utf-8"))
                store.cookies = list(raw.get("cookies") or [])
                store.created_at = raw.get("created_at", store.created_at)
                store.proxy = proxy or raw.get("proxy") or None
                store.headers = headers or raw.get("headers") or {}
                store.updated_at = time.time()
            except json.JSONDecodeError:
                pass
        return store

    def save(self) -> None:
        self.updated_at = time.time()
        payload = {
            "id": self.id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "proxy": self.proxy,
            "headers": self.headers,
            "cookies": self.cookies,
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def delete(self) -> bool:
        if self.path.is_file():
            self.path.unlink()
            return True
        return False

    # ---------------- cookie 操作 ----------------
    def as_dict(self, url: str | None = None) -> dict[str, str]:
        """导出为 {name: value}，供各引擎的 cookies= 参数使用。"""
        host = _domain_of(url) if url else None
        out: dict[str, str] = {}
        now = time.time()
        for c in self.cookies:
            if c.get("expires") is not None and float(c["expires"]) < now:
                continue
            if host and c.get("domain") and not _domain_match(c["domain"], host):
                continue
            out[c["name"]] = c["value"]
        return out

    def set(self, name: str, value: str, *, domain: str = "", path: str = "/",
            secure: bool = False, expires: float | None = None, http_only: bool = False) -> None:
        for c in self.cookies:
            if c["name"] == name and c.get("domain", "") == domain and c.get("path", "/") == path:
                c.update({"value": value, "secure": secure, "expires": expires, "http_only": http_only})
                return
        self.cookies.append(
            {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path,
                "secure": secure,
                "expires": expires,
                "http_only": http_only,
            }
        )

    def update_from_response(self, set_cookie_headers: list[str], url: str, *, also_from: dict[str, str] | None = None) -> None:
        """解析 Set-Cookie 响应头并写入 jar。"""
        host = _domain_of(url)
        now = time.time()
        for raw in set_cookie_headers or []:
            if not raw:
                continue
            parts = [p.strip() for p in raw.split(";")]
            if not parts:
                continue
            m = _SIMPLE_COOKIE.match(parts[0])
            if not m:
                continue
            name, value = m.group(1), m.group(2)
            domain, path, secure, http_only, expires = host, "/", False, False, None
            for attr in parts[1:]:
                if not attr:
                    continue
                k, _, v = attr.partition("=")
                kl = k.strip().lower()
                if kl == "domain":
                    domain = v.strip().lstrip(".")
                elif kl == "path":
                    path = v.strip() or "/"
                elif kl == "secure":
                    secure = True
                elif kl == "httponly":
                    http_only = True
                elif kl == "max-age":
                    try:
                        expires = now + float(v.strip())
                    except ValueError:
                        pass
                elif kl == "expires":
                    try:
                        from email.utils import parsedate_to_datetime

                        expires = parsedate_to_datetime(v.strip()).timestamp()
                    except Exception:
                        pass
            # 服务端用 Max-Age=0 / past Expires 删 cookie
            if expires is not None and expires <= now:
                self.cookies = [
                    c for c in self.cookies
                    if not (c["name"] == name and _domain_match(c.get("domain", "") or host, host))
                ]
                continue
            self.set(name, value, domain=domain, path=path, secure=secure, expires=expires, http_only=http_only)
        if also_from:
            for k, v in also_from.items():
                self.set(k, v, domain=host)

    def export(self) -> list[dict]:
        return list(self.cookies)

    @staticmethod
    def list_sessions() -> list[dict]:
        out: list[dict] = []
        for f in sorted(_sessions_dir().glob("*.json")):
            try:
                raw = json.loads(f.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            out.append(
                {
                    "id": raw.get("id", f.stem),
                    "cookies": len(raw.get("cookies") or []),
                    "proxy": raw.get("proxy"),
                    "updated_at": raw.get("updated_at"),
                }
            )
        return out
