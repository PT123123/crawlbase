"""第三档的动作实现。

两个层次的入口：

- **原子动作**（launch / navigate / eval / click …）—— 需要精细控制时用，一个进程内可连续调；
- **`grab`** —— 一次调用完成「启动引擎 → 打开页面 → 抽取内容 → 指纹自检 → 关闭」，
  这是给其他 Agent 的主入口：一个请求换回一份带证据的抓取结果。
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

from common.envelope import Request, Result
from common.errors import BadRequest, CrawlError
from common.registry import REPO_ROOT
from common.session import BaseSession
from common.steprun import STEPS, StepContext, run_steps

from . import browsers
from .engines import available_engines, make_session, pick_engine

TIER_DIR = REPO_ROOT / "tier3_stealth_browser"

#: 把常见的「被挡了」特征摘出来，让上层决定要不要升到第二档
_CHALLENGE_MARKERS = (
    "just a moment", "cf-challenge", "cf_chl_", "attention required",
    "enable javascript and cookies to continue", "checking your browser",
    "ddos protection by", "验证您是否是人类", "正在验证", "请开启 javascript",
    "captcha", "hcaptcha", "recaptcha", "geo.captcha-delivery", "px-captcha",
    "access denied", "your request has been blocked",
)


def _launch_kwargs(req: Request) -> dict[str, Any]:
    """从请求参数拼出启动参数（各引擎共用同一套键名）。"""
    viewport = None
    if req.param("viewport_width") and req.param("viewport_height"):
        viewport = {"width": int(req.param("viewport_width")),
                    "height": int(req.param("viewport_height"))}
    kw: dict[str, Any] = {
        "headless": bool(req.param("headless", False)),
        "executable_path": req.param("executable_path"),
        "browser_prefer": req.param("browser"),
        "user_data_dir": req.param("user_data_dir"),
        "proxy": req.param("proxy"),
        "args": req.param("args") or req.param("extra_args"),
        "locale": req.param("locale"),
        "viewport": viewport,
        "url": req.param("url"),
    }
    # 各引擎自己的额外键原样透传（channel / timezone_id / os_name / geoip / uc …）
    for extra in ("channel", "timezone_id", "user_agent", "color_scheme", "storage_state",
                  "stealth_js", "device_scale_factor", "slow_mo_ms", "profile_directory",
                  "incognito", "uc", "os_name", "geoip", "extra_http_headers"):
        if req.param(extra) is not None:
            kw[extra] = req.param(extra)
    return kw


@contextlib.contextmanager
def _session(req: Request, res_obj: Result, *, launch: bool = True):
    engine = req.param("engine")
    s = make_session(engine, timeout=float(req.param("timeout_s", 30) or 30))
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
    def save(data: bytes, ext: str, kind: str) -> dict:
        return _save(req, res_obj, data, ext, kind)

    return StepContext(save=save, params=req.params)


def _challenge_scan(text: str, status: int | None = None) -> dict:
    low = (text or "")[:20000].lower()
    hits = [m for m in _CHALLENGE_MARKERS if m in low]
    score = len(hits) * 2
    if status in (403, 429, 503):
        score += 2
    return {"blocked_likely": score >= 2, "score": score, "markers": hits[:6],
            "text_len": len(text or "")}


# --------------------------------------------------------------------------- #
# 元信息
# --------------------------------------------------------------------------- #

def act_engines(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("registry")
    res_obj.data = {
        "available": available_engines(),
        "auto_pick": pick_engine(None) if any(available_engines().values()) else None,
        "priority": ["patchright", "nodriver", "seleniumbase", "camoufox", "playwright"],
        "system_browsers": browsers.system_browsers(),
        "playwright_bundled": browsers.playwright_bundled_dir() and
                              str(browsers.playwright_bundled_dir()),
    }


def act_launch(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        info: dict[str, Any] = {"launch": getattr(s, "launch_info", {}),
                                "version": s.version()}
        if req.param("url"):
            info["navigate"] = s.navigate(str(req.param("url")))
        if req.param("fingerprint", False):
            fp = s.fingerprint() if hasattr(s, "fingerprint") else None
            info["fingerprint"] = fp or s.eval("({ua: navigator.userAgent, wd: navigator.webdriver})")
        if req.param("targets", True):
            info["targets"] = s.list_targets()
    res_obj.data = info


# --------------------------------------------------------------------------- #
# 抓取主力动作
# --------------------------------------------------------------------------- #

def act_grab(req: Request, res_obj: Result) -> None:
    """启动 → 打开 → 抽取 → 自检 → 关闭。一次调用拿到一份完整结果。"""
    url = str(req.require("url"))
    t0 = time.monotonic()
    with _session(req, res_obj) as s:
        nav = s.navigate(url, wait_until=str(req.param("wait_until", "load")))
        if req.param("wait_for_selector"):
            s.wait_for_selector(str(req.param("wait_for_selector")),
                                timeout=float(req.param("wait_for_timeout_s", 15) or 15))
        if req.param("settle_s"):
            time.sleep(float(req.param("settle_s")))

        out: dict[str, Any] = {"navigate": nav}

        if hasattr(s, "fingerprint") and req.param("fingerprint", True):
            out["fingerprint"] = s.fingerprint()

        want_html = bool(req.param("html", True))
        want_text = bool(req.param("text", True))
        html = ""
        if want_html:
            html = s.content()
            out["html"] = {"bytes": len(html), "preview": html[: int(req.param("preview_chars", 3000) or 3000)]}
            if req.param("save_html", True):
                out["html"]["path"] = _save(req, res_obj, html.encode("utf-8"), ".html", "content")["path"]
        if want_text:
            txt = s.eval("document.body ? document.body.innerText : ''") or ""
            out["text"] = {"chars": len(txt), "content": txt[: int(req.param("preview_chars", 3000) or 3000)]}
            if req.param("save_text", True):
                out["text"]["path"] = _save(req, res_obj, txt.encode("utf-8"), ".txt", "text")["path"]

        if req.param("screenshot", bool(req.param("screenshot_on_block", True))):
            shot = s.screenshot(full_page=False)
            out["screenshot"] = {"path": _save(req, res_obj, shot, ".png", "screenshot")["path"]}

        if req.param("cookies", False):
            out["cookies"] = s.get_cookies(include_values=bool(req.param("cookie_values", False)))

        scan = _challenge_scan(out.get("text", {}).get("content", "") or html,
                               nav.get("status"))
        out["challenge"] = scan
        out["seconds"] = round(time.monotonic() - t0, 2)
        res_obj.data = out

    if res_obj.data.get("challenge", {}).get("blocked_likely"):
        res_obj.warn(
            "看起来被挡了（检测到挑战页特征）。可考虑：① 加 proxy / wait_for_human 人工过一次；"
            "② engine 换成 patchright/nodriver；③ 换第二档复用真实浏览器；"
            "④ 干脆上第一档 OS 级模拟。"
        )


def act_fingerprint(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        fp = s.fingerprint() if hasattr(s, "fingerprint") else \
            s.eval("({ua: navigator.userAgent, wd: navigator.webdriver})")
    res_obj.data = fp


def act_check(req: Request, res_obj: Result) -> None:
    """只做「我会不会被识别」的自检：启动、打开一个检测页、读指纹、判定。"""
    url = str(req.param("url", "https://abrahamjuliot.github.io/creepjs/"))
    with _session(req, res_obj) as s:
        if req.param("fingerprint", True):
            fp = s.fingerprint() if hasattr(s, "fingerprint") else None
        s.navigate(url, wait_until=str(req.param("wait_until", "domcontentloaded")))
        if req.param("wait_for_selector"):
            s.wait_for_selector(str(req.param("wait_for_selector")),
                                timeout=float(req.param("wait_for_timeout_s", 20) or 20))
        if req.param("settle_s", 3):
            time.sleep(float(req.param("settle_s", 3) or 3))
        text = s.eval("document.body ? document.body.innerText : ''") or ""
        html = s.content()
        shot = s.screenshot(full_page=bool(req.param("full_page", False)))
    art = _save(req, res_obj, shot, ".png", "check-screenshot")
    res_obj.data = {
        "url": url,
        "fingerprint": fp if req.param("fingerprint", True) else None,
        "screenshot": art["path"],
        "text_preview": text[:4000],
        "html_bytes": len(html),
        "challenge": _challenge_scan(text),
    }
    if fp and fp.get("webdriver"):
        res_obj.warn("navigator.webdriver 为真 —— 这个引擎没把它藏好")


# --------------------------------------------------------------------------- #
# 通用原子动作（启动-操作-关闭 一体化）
# --------------------------------------------------------------------------- #

def _make_atomic(name: str):
    def _action(req: Request, res_obj: Result) -> None:
        with _session(req, res_obj) as s:
            if req.param("url"):
                s.navigate(str(req.param("url")), wait_until=str(req.param("wait_until", "load")))
            payload = {k: v for k, v in req.params.items()
                       if k not in _LAUNCH_KEYS and k not in ("url", "wait_until", "wait_for_timeout_s")}
            res_obj.data = STEPS[name](s, payload, _ctx(req, res_obj))

    return _action


_LAUNCH_KEYS = {
    "engine", "headless", "browser", "executable_path", "user_data_dir", "proxy", "args",
    "extra_args", "locale", "viewport", "viewport_width", "viewport_height", "channel",
    "timezone_id", "user_agent", "color_scheme", "storage_state", "stealth_js",
    "device_scale_factor", "slow_mo_ms", "profile_directory", "incognito", "uc",
    "os_name", "geoip", "extra_http_headers", "timeout_s", "artifacts_dir", "seed",
}

_ATOMIC = ["eval", "content", "text", "screenshot", "pdf", "click", "type", "key",
           "scroll", "wait_for", "wait_for_selector", "cookies", "set_cookies",
           "storage", "viewport", "frames"]


def act_sequence(req: Request, res_obj: Result) -> None:
    steps = req.require("steps")
    with _session(req, res_obj) as s:
        if req.param("url"):
            s.navigate(str(req.param("url")))
        res_obj.data = run_steps(s, steps, _ctx(req, res_obj))


def act_save_state(req: Request, res_obj: Result) -> None:
    """登录一次之后把 storage_state 存下来，之后直接复用（比反复登录省事）。"""
    with _session(req, res_obj) as s:
        if req.param("url"):
            s.navigate(str(req.param("url")))
        if not hasattr(s, "save_state"):
            raise CrawlError(
                f"{s.backend} 引擎不支持 save_state（只有 Playwright 系可以）",
                code="NOT_IMPLEMENTED",
                hint="改用 engine=patchright 或 playwright",
            )
        name = str(req.param("state") or f"state_{int(time.time())}.json")
        if not name.endswith(".json"):
            name += ".json"
        info = s.save_state(req.out_dir(TIER_DIR) / name)
    art = res_obj.add_artifact(info["path"], kind="storage-state")
    res_obj.data = {**info, "path": art["path"]}


def act_wait_for_human(req: Request, res_obj: Result) -> None:
    """把浏览器停在一个页面上等人处理（登录 / 过验证码），处理完再继续。

    结束条件：until_expression 为真、ready_file 出现、或超时。
    注意：这是阻塞调用 —— 人没弄完，这个进程就一直等着。
    """
    with _session(req, res_obj) as s:
        if req.param("url"):
            s.navigate(str(req.param("url")))
        if not hasattr(s, "wait_for_human"):
            raise CrawlError(f"{s.backend} 不支持 wait_for_human", code="NOT_IMPLEMENTED")
        res_obj.warn("浏览器窗口已就绪，请在窗口里完成登录/验证；搞完按 F12 之外的任意方式继续即可")
        out = s.wait_for_human(
            timeout_s=float(req.param("timeout_s_human", 300) or 300),
            until_expression=req.param("until_expression"),
            ready_file=req.param("ready_file"),
        )
        out["url"] = s.eval("location.href")
        if hasattr(s, "save_state") and req.param("save_state_after", True):
            name = str(req.param("state") or f"state_{int(time.time())}.json")
            out["state"] = s.save_state(req.out_dir(TIER_DIR) / name)["path"]
        res_obj.data = out


ACTIONS: dict[str, Any] = {
    "engines": act_engines,
    "launch": act_launch,
    "grab": act_grab,
    "check": act_check,
    "fingerprint": act_fingerprint,
    "sequence": act_sequence,
    "save_state": act_save_state,
    "wait_for_human": act_wait_for_human,
}
for _name in _ATOMIC:
    ACTIONS[_name] = _make_atomic(_name)

#: 只列出真正实现的 step（避免 capability 与实现对不上）
_IMPLEMENTED = [n for n in _ATOMIC if n in STEPS]
