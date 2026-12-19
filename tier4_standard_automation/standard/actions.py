"""第四档的动作实现。

对外有两类入口：
- **原子动作**：launch / navigate / eval / click …（进程内可连续调用）
- **`grab` 与 `batch`**：一次调用完成「启动→打开→抽取→关闭」，
  `batch` 还能一次处理多个 URL —— 这是第四档相对其它档最实用的地方。
"""

from __future__ import annotations

import contextlib
import json
import time
from typing import Any

from common.envelope import Request, Result
from common.errors import BadRequest, CrawlError
from common.registry import REPO_ROOT
from common.session import BaseSession
from common.steprun import STEPS, StepContext, run_steps

from .engines import NODE_DIR, available_engines, make_session, pick_engine

TIER_DIR = REPO_ROOT / "tier4_standard_automation"

#: 第四档**默认无头**：它就是为效率与开发速度服务的，不做伪装。
_DEFAULT_HEADLESS = True

_LAUNCH_KEYS = {
    "engine", "headless", "browser", "executable_path", "user_data_dir", "proxy", "args",
    "extra_args", "locale", "viewport", "viewport_width", "viewport_height", "channel",
    "timezone_id", "user_agent", "color_scheme", "storage_state", "stealth_js",
    "device_scale_factor", "slow_mo_ms", "profile_directory", "incognito",
    "extra_http_headers", "timeout_s", "artifacts_dir", "seed", "page_load_timeout",
}


def _launch_kwargs(req: Request) -> dict[str, Any]:
    viewport = None
    if req.param("viewport_width") and req.param("viewport_height"):
        viewport = {"width": int(req.param("viewport_width")),
                    "height": int(req.param("viewport_height"))}
    headless = req.param("headless")
    kw: dict[str, Any] = {
        "headless": _DEFAULT_HEADLESS if headless is None else bool(headless),
        "executable_path": req.param("executable_path"),
        "browser": str(req.param("browser", "auto")),
        "user_data_dir": req.param("user_data_dir"),
        "proxy": req.param("proxy"),
        "args": req.param("args") or req.param("extra_args"),
        "locale": req.param("locale"),
        "viewport": viewport,
        "url": req.param("url"),
    }
    for extra in ("channel", "timezone_id", "user_agent", "color_scheme", "storage_state",
                  "device_scale_factor", "slow_mo_ms", "profile_directory", "incognito",
                  "extra_http_headers", "page_load_timeout"):
        if req.param(extra) is not None:
            kw[extra] = req.param(extra)
    return kw


@contextlib.contextmanager
def _session(req: Request, res_obj: Result, *, launch: bool = True):
    s: BaseSession = make_session(req.param("engine"), timeout=float(req.param("timeout_s", 30) or 30))
    res_obj.set_engine(s.backend)
    try:
        if launch:
            s.launch(**_launch_kwargs(req))
        yield s
    finally:
        with contextlib.suppress(Exception):
            s.close()


def _save(req: Request, res_obj: Result, data: bytes, ext: str, kind: str) -> dict:
    out = req.out_dir(TIER_DIR) / f"{kind}_{int(time.time() * 1000)}{ext}"
    out.write_bytes(data)
    return res_obj.add_artifact(out, kind=kind)


def _ctx(req: Request, res_obj: Result) -> StepContext:
    return StepContext(
        save=lambda data, ext, kind: _save(req, res_obj, data, ext, kind),
        params=req.params,
    )


# --------------------------------------------------------------------------- #
# 元信息与启动
# --------------------------------------------------------------------------- #

def act_engines(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("registry")
    res_obj.data = {
        "available": available_engines(),
        "auto_pick": pick_engine(None) if any(available_engines().values()) else None,
        "headless_default": _DEFAULT_HEADLESS,
        "node_dir": str(NODE_DIR),
        "puppeteer_hint": f"cd {NODE_DIR} && npm install --registry=https://registry.npmmirror.com",
    }


def act_launch(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        info: dict[str, Any] = {"launch": getattr(s, "launch_info", {}), "version": s.version()}
        if req.param("url"):
            info["navigate"] = s.navigate(str(req.param("url")))
        if req.param("fingerprint", False) and hasattr(s, "fingerprint"):
            info["fingerprint"] = s.fingerprint()
    res_obj.data = info


def act_grab(req: Request, res_obj: Result) -> None:
    """启动 → 打开 → 抽取 → 关闭。第四档的主入口。"""
    url = str(req.require("url"))
    t0 = time.monotonic()
    with _session(req, res_obj) as s:
        nav = s.navigate(url, wait_until=str(req.param("wait_until", "load")))
        if req.param("wait_for_selector"):
            s.wait_for_selector(str(req.param("wait_for_selector")),
                                timeout=float(req.param("wait_for_timeout_s", 15) or 15))
        if req.param("settle_s"):
            time.sleep(float(req.param("settle_s")))
        res_obj.data = _extract(s, req, res_obj, nav)
        res_obj.data["seconds"] = round(time.monotonic() - t0, 2)


def _extract(s: BaseSession, req: Request, res_obj: Result, nav: dict | None) -> dict[str, Any]:
    out: dict[str, Any] = {"navigate": nav} if nav else {}
    preview = int(req.param("preview_chars", 3000) or 3000)

    if req.param("html", True):
        html = s.content()
        out["html"] = {"bytes": len(html), "preview": html[:preview]}
        if req.param("save_html", True):
            out["html"]["path"] = _save(req, res_obj, html.encode("utf-8"), ".html", "content")["path"]

    if req.param("text", True):
        txt = s.eval("document.body ? document.body.innerText : ''") or ""
        out["text"] = {"chars": len(txt), "content": txt[:preview]}
        if req.param("save_text", True):
            out["text"]["path"] = _save(req, res_obj, txt.encode("utf-8"), ".txt", "text")["path"]

    if req.param("screenshot", False):
        fmt = str(req.param("format", "png")).lower()
        shot = s.screenshot(full_page=bool(req.param("full_page", False)), fmt=fmt)
        out["screenshot"] = {"path": _save(req, res_obj, shot, f".{fmt}", "screenshot")["path"]}

    if req.param("links", False):
        out["links"] = s.eval(
            "Array.from(document.querySelectorAll('a[href]')).map(a => ({text: a.innerText.trim().slice(0,120), href: a.href})).slice(0, 500)"
        )

    if req.param("title", True):
        out["title"] = s.eval("document.title")

    if req.param("cookies", False):
        out["cookies"] = s.get_cookies(include_values=bool(req.param("cookie_values", False)))

    if req.param("fingerprint", False) and hasattr(s, "fingerprint"):
        out["fingerprint"] = s.fingerprint()
    return out


def act_batch(req: Request, res_obj: Result) -> None:
    """一次处理多个 URL。

    默认串行 + 复用同一个浏览器实例？—— 不，第四档刻意**每个 URL 一个新实例**：
    标准自动化容易被站点做会话/行为关联，隔离实例比复用更干净，代价是慢一些。
    需要复用会话时给 session 参数即可（同 process 内共享 context）。
    """
    urls = req.require("urls")
    if not isinstance(urls, list) or not urls:
        raise BadRequest("urls 必须是非空数组")

    items: list[dict] = []
    ok = 0
    t0 = time.monotonic()
    reuse = bool(req.param("reuse_session", False))

    shared: BaseSession | None = None
    try:
        if reuse:
            shared = make_session(req.param("engine"),
                                  timeout=float(req.param("timeout_s", 30) or 30))
            shared.launch(**_launch_kwargs(req))
            res_obj.set_engine(shared.backend)

        for idx, item in enumerate(urls):
            url = item if isinstance(item, str) else str(item.get("url"))
            overrides = {} if isinstance(item, str) else {k: v for k, v in item.items() if k != "url"}
            try:
                if shared is not None:
                    shared.navigate(url, wait_until=str(req.param("wait_until", "load")))
                    entry = _extract(shared, req, res_obj, None)
                else:
                    local_req = Request(action="grab",
                                        params={**req.params, **overrides, "url": url},
                                        artifacts_dir=req.artifacts_dir, timeout_s=req.timeout_s)
                    sub_res = Result(4, "standard-browser", "batch")
                    with _session(local_req, sub_res) as s:
                        entry = _extract(s, local_req, sub_res,
                                         s.navigate(url, wait_until=str(req.param("wait_until", "load"))))
                    res_obj.artifacts.extend(sub_res.artifacts)
                entry["index"] = idx
                entry["url"] = url
                items.append(entry)
                ok += 1
            except Exception as exc:  # noqa: BLE001
                items.append({"index": idx, "url": url, "error": {
                    "code": getattr(exc, "code", "RUNTIME_ERROR"), "message": str(exc)}})
                if req.param("stop_on_error", False):
                    break
            if req.param("delay_s"):
                time.sleep(float(req.param("delay_s")))
    finally:
        if shared is not None:
            with contextlib.suppress(Exception):
                shared.close()

    res_obj.data = {"total": len(urls), "ok": ok, "failed": len(urls) - ok,
                    "results": items, "seconds": round(time.monotonic() - t0, 2)}


# --------------------------------------------------------------------------- #
# 原子动作
# --------------------------------------------------------------------------- #

def _make_atomic(name: str):
    def _action(req: Request, res_obj: Result) -> None:
        with _session(req, res_obj) as s:
            if req.param("url"):
                s.navigate(str(req.param("url")), wait_until=str(req.param("wait_until", "load")))
            payload = {k: v for k, v in req.params.items()
                       if k not in _LAUNCH_KEYS and k not in ("url", "wait_until",
                                                              "wait_for_timeout_s")}
            res_obj.data = STEPS[name](s, payload, _ctx(req, res_obj))

    return _action


_ATOMIC = ["eval", "content", "text", "screenshot", "pdf", "click", "type", "key",
           "scroll", "wait_for", "wait_for_selector", "cookies", "set_cookies",
           "storage", "viewport", "frames", "snapshot"]


def act_fingerprint(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        fp = s.fingerprint() if hasattr(s, "fingerprint") else \
            s.eval("({ua: navigator.userAgent, wd: navigator.webdriver})")
    res_obj.data = fp


def act_sequence(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        if req.param("url"):
            s.navigate(str(req.param("url")))
        res_obj.data = run_steps(s, req.require("steps"), _ctx(req, res_obj))


def act_save_state(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        if req.param("url"):
            s.navigate(str(req.param("url")))
        if not hasattr(s, "save_state"):
            raise CrawlError(f"{s.backend} 不支持 save_state", code="NOT_IMPLEMENTED",
                             hint="改用 engine=playwright")
        name = str(req.param("state") or f"state_{int(time.time())}.json")
        if not name.endswith(".json"):
            name += ".json"
        info = s.save_state(req.out_dir(TIER_DIR) / name)
    res_obj.data = {**info, "path": res_obj.add_artifact(info["path"], kind="storage-state")["path"]}


ACTIONS: dict[str, Any] = {
    "engines": act_engines,
    "launch": act_launch,
    "grab": act_grab,
    "batch": act_batch,
    "fingerprint": act_fingerprint,
    "sequence": act_sequence,
    "save_state": act_save_state,
}
for _name in _ATOMIC:
    ACTIONS[_name] = _make_atomic(_name)
