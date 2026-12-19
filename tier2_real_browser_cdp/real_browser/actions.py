"""第二档的动作实现。

统一约定：
- 选页面用 `url_contains` / `title_contains` / `index` / `create` / `new_url` 参数；
- 实现用 `backend=cdp`（默认）或 `backend=playwright`；
- 所有动作都作用在**同一个已经开着的真实浏览器**上，指纹没有差别。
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

from . import launcher
from .sessions import BaseSession, make_session

TIER_DIR = REPO_ROOT / "tier2_real_browser_cdp"


def _port(req: Request) -> int:
    return int(req.param("port", 9222) or 9222)


def _needs_page(req: Request) -> dict:
    return {
        "url_contains": req.param("url_contains"),
        "title_contains": req.param("title_contains"),
        "index": int(req.param("index", 0) or 0),
        "create": bool(req.param("create", False)),
        "new_url": str(req.param("new_url", "about:blank")),
    }


@contextlib.contextmanager
def _session(req: Request, res_obj: Result, *, need_page: bool = True):
    s: BaseSession = make_session(req.param("backend"), port=_port(req),
                                 timeout=float(req.param("timeout_s", 30) or 30))
    res_obj.set_engine(s.backend)
    try:
        if need_page:
            s.open(**_needs_page(req))
        else:
            s.open(url_contains=req.param("url_contains"), title_contains=req.param("title_contains"),
                   index=int(req.param("index", 0) or 0), create=False)
        if req.param("viewport_width") and req.param("viewport_height"):
            s.set_viewport(int(req.param("viewport_width")), int(req.param("viewport_height")))
        yield s
    finally:
        with contextlib.suppress(Exception):
            s.close()


def _save(req: Request, res_obj: Result, data: bytes, ext: str, kind: str) -> dict:
    out = req.out_dir(TIER_DIR) / f"{kind}_{int(time.time() * 1000)}{ext}"
    out.write_bytes(data)
    return res_obj.add_artifact(out, kind=kind)


# --------------------------------------------------------------------------- #
# 进程/端口层
# --------------------------------------------------------------------------- #

def act_status(req: Request, res_obj: Result) -> None:
    """看看端口上有没有已经在跑的调试浏览器（不需要先 launch）。"""
    port = _port(req)
    res_obj.set_engine("cdp-http")
    up = launcher.port_in_use(port)
    data: dict[str, Any] = {"port": port, "debug_port_open": up}
    if up:
        try:
            s = make_session("cdp", port=port, timeout=8)
            res_obj.data = {**data, "version": s.version(), "targets": s.list_targets()}
            return
        except CrawlError as exc:
            data["error"] = str(exc)
    res_obj.data = data
    if not up:
        res_obj.warn("端口没开。跑 action=launch 启动一个带调试端口的真实浏览器。")


def act_launch(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("launcher")
    data = launcher.launch(
        port=_port(req),
        browser=str(req.param("browser", "auto")),
        profile_mode=str(req.param("profile_mode", "persistent")),
        profile_directory=req.param("profile_directory"),
        headless=bool(req.param("headless", False)),
        extra_args=req.param("extra_args"),
        url=req.param("url"),
        timeout=float(req.param("timeout_s", 30) or 30),
        clone_force=bool(req.param("clone_force", False)),
        reuse=bool(req.param("reuse", True)),
    )
    if data.get("headless"):
        res_obj.warn("headless 会带来明显自动化特征，第二档不建议开启")
    if data.get("reused") and req.param("target_url"):
        # 复用已有浏览器时，顺手开/导航到目标页
        with _session(req, res_obj) as s:
            s.pick_page(create=True, new_url=str(req.param("target_url")))
            data["opened"] = s.navigate(str(req.param("target_url")))
    res_obj.data = data


def act_shutdown(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("launcher")
    res_obj.data = launcher.shutdown(_port(req), hard=bool(req.param("hard", False)))


def act_targets(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj, need_page=False) as s:
        targets = s.list_targets()
    res_obj.data = {"count": len(targets), "targets": targets}


def act_open(req: Request, res_obj: Result) -> None:
    url = str(req.param("url", "about:blank"))
    res_obj.params["create"] = True
    res_obj.params["new_url"] = url
    with _session(req, res_obj) as s:
        picked = s.pick_page(**{**_needs_page(req), "create": True, "new_url": url})
        nav = s.navigate(url, wait_until=str(req.param("wait_until", "load"))) if url != "about:blank" else {}
        title = s.eval("document.title")
    res_obj.data = {"page": picked, "navigate": nav, "title": title}


def act_activate(req: Request, res_obj: Result) -> None:
    tid = str(req.require("target_id"))
    launcher.CDPClient(port=_port(req)).activate(tid)
    res_obj.set_engine("cdp-http")
    res_obj.data = {"activated": tid}


def act_close_tab(req: Request, res_obj: Result) -> None:
    tid = str(req.require("target_id"))
    launcher.CDPClient(port=_port(req)).close_tab(tid)
    res_obj.set_engine("cdp-http")
    res_obj.data = {"closed": tid}


def act_navigate(req: Request, res_obj: Result) -> None:
    url = str(req.require("url"))
    with _session(req, res_obj) as s:
        res_obj.data = s.navigate(url, wait_until=str(req.param("wait_until", "load")))
        res_obj.data["title"] = s.eval("document.title")


# --------------------------------------------------------------------------- #
# 读写页面
# --------------------------------------------------------------------------- #

def act_eval(req: Request, res_obj: Result) -> None:
    expr = req.param("expression") or req.param("js") or req.require("eval")
    with _session(req, res_obj) as s:
        res_obj.data = {"result": s.eval(str(expr), await_promise=bool(req.param("await_promise", True)))}


def act_content(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        html = s.content(selector=req.param("selector"), outer=bool(req.param("outer", True)))
    res_obj.data = {"bytes": len(html), "html": html[: int(req.param("max_chars", 200000) or 200000)]}
    if req.param("save", True):
        art = _save(req, res_obj, html.encode("utf-8"), ".html", "content")
        res_obj.data["path"] = art["path"]


def act_text(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        if req.param("selector"):
            txt = s.eval(f"(() => {{ const e = document.querySelector({json.dumps(str(req.param('selector')))});"
                         " return e ? e.innerText : null; })()")
        else:
            txt = s.eval("document.body ? document.body.innerText : ''")
    if txt is None:
        raise CrawlError(f"找不到元素 {req.param('selector')!r}", code="TARGET_NOT_FOUND")
    res_obj.data = {"chars": len(txt), "text": txt[: int(req.param("max_chars", 200000) or 200000)]}


def act_screenshot(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        fmt = str(req.param("format", "png")).lower()
        data = s.screenshot(full_page=bool(req.param("full_page", False)),
                            selector=req.param("selector"), fmt=fmt)
    art = _save(req, res_obj, data, f".{fmt}", "screenshot")
    res_obj.data = {"path": art["path"], "bytes": len(data), "format": fmt,
                    "full_page": bool(req.param("full_page", False))}


def act_pdf(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        data = s.pdf(landscape=bool(req.param("landscape", False)))
    art = _save(req, res_obj, data, ".pdf", "pdf")
    res_obj.data = {"path": art["path"], "bytes": len(data)}


def act_frames(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        res_obj.data = {"frames": s.frames()}


def act_viewport(req: Request, res_obj: Result) -> None:
    w, h = int(req.require("width")), int(req.require("height"))
    with _session(req, res_obj) as s:
        res_obj.data = s.set_viewport(w, h, dsf=float(req.param("device_scale_factor", 1.0) or 1.0))


# --------------------------------------------------------------------------- #
# 交互
# --------------------------------------------------------------------------- #

def act_click(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        res_obj.data = s.click(
            selector=req.param("selector"),
            x=req.param("x"), y=req.param("y"),
            button=str(req.param("button", "left")),
            clicks=int(req.param("clicks", 1) or 1),
            mode=str(req.param("mode", "auto")),
        )


def act_type(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        res_obj.data = s.type_text(
            str(req.require("text")),
            selector=req.param("selector"),
            clear=bool(req.param("clear", False)),
            mode=str(req.param("mode", "auto")),
            delay_ms=int(req.param("delay_ms", 0) or 0),
        )


def act_key(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        res_obj.data = s.press_key(str(req.require("keys")))


def act_scroll(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        res_obj.data = s.scroll(delta_y=int(req.param("delta_y", 0) or 0),
                                delta_x=int(req.param("delta_x", 0) or 0),
                                selector=req.param("selector"),
                                x=req.param("x"), y=req.param("y"))


def act_wait_for(req: Request, res_obj: Result) -> None:
    expr = str(req.require("expression"))
    with _session(req, res_obj) as s:
        val = s.wait_for(expr, timeout=float(req.param("timeout_s", 15) or 15))
    res_obj.data = {"found": bool(val), "value": val, "expression": expr}
    if not val:
        res_obj.warn(f"等待超时：{expr}")


def act_wait_for_selector(req: Request, res_obj: Result) -> None:
    sel = str(req.require("selector"))
    with _session(req, res_obj) as s:
        ok = s.wait_for_selector(sel, timeout=float(req.param("timeout_s", 15) or 15),
                                 state=str(req.param("state", "visible")))
    res_obj.data = {"found": ok, "selector": sel}
    if not ok:
        res_obj.warn(f"等待超时：{sel}")


# --------------------------------------------------------------------------- #
# 登录态
# --------------------------------------------------------------------------- #

def act_cookies(req: Request, res_obj: Result) -> None:
    with _session(req, res_obj) as s:
        cookies = s.get_cookies(urls=req.param("urls"),
                                include_values=bool(req.param("include_values", True)))
    res_obj.data = {"count": len(cookies), "cookies": cookies}


def act_set_cookies(req: Request, res_obj: Result) -> None:
    cookies = req.require("cookies")
    if not isinstance(cookies, list):
        raise BadRequest("cookies 必须是数组（[{name,value,domain,path,...}]）")
    with _session(req, res_obj) as s:
        n = s.set_cookies(cookies)
    res_obj.data = {"applied": n, "requested": len(cookies)}


def act_storage(req: Request, res_obj: Result) -> None:
    kind = str(req.param("kind", "local"))
    action = str(req.param("storage_action") or req.param("op", "dump"))
    with _session(req, res_obj) as s:
        res_obj.data = {
            "kind": kind, "action": action,
            "result": s.storage(kind, action=action, key=req.param("key"), value=req.param("value")),
        }


def act_snapshot(req: Request, res_obj: Result) -> None:
    """把当前真人浏览器的「身份」导出成一份可移植快照。

    产出的 JSON 可以直接喂给第三/四档（作为 cookies + storage 注入），
    这样在自动化浏览器里也是同一个登录态。
    """
    name = str(req.param("snapshot") or f"snapshot_{int(time.time())}.json")
    if not name.endswith(".json"):
        name += ".json"
    with _session(req, res_obj) as s:
        snap = {
            "protocol": "crawlbase/session-snapshot/1",
            "created_at": time.time(),
            "source": {"tier": 2, "backend": s.backend, "port": _port(req)},
            "user_agent": s.eval("navigator.userAgent"),
            "webdriver": s.eval("navigator.webdriver"),
            "language": s.eval("navigator.language"),
            "languages": s.eval("navigator.languages"),
            "platform": s.eval("navigator.platform"),
            "timezone": s.eval("Intl.DateTimeFormat().resolvedOptions().timeZone"),
            "viewport": s.eval("({width: innerWidth, height: innerHeight, dpr: devicePixelRatio})"),
            "url": s.eval("location.href"),
            "cookies": s.get_cookies(include_values=True),
            "local_storage": s.storage("local"),
            "session_storage": s.storage("session"),
        }
    path = req.out_dir(TIER_DIR) / name
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    art = res_obj.add_artifact(path, kind="session-snapshot",
                               cookies=len(snap.get("cookies") or []))
    res_obj.data = {
        "path": art["path"],
        "cookies": len(snap.get("cookies") or []),
        "local_storage_keys": len(snap.get("local_storage") or {}),
        "user_agent": snap["user_agent"],
        "webdriver": snap["webdriver"],
        "url": snap["url"],
    }


def act_fingerprint(req: Request, res_obj: Result) -> None:
    """把当前浏览器的关键指纹打出来，用来证明「这就是你日常的浏览器」。"""
    expr = """(() => ({
        userAgent: navigator.userAgent,
        webdriver: navigator.webdriver,
        platform: navigator.platform,
        language: navigator.language,
        languages: navigator.languages,
        hardwareConcurrency: navigator.hardwareConcurrency,
        deviceMemory: navigator.deviceMemory,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        screen: {w: screen.width, h: screen.height, aw: screen.availWidth, ah: screen.availHeight,
                 colorDepth: screen.colorDepth, dpr: devicePixelRatio},
        viewport: {w: innerWidth, h: innerHeight},
        plugins: Array.from(navigator.plugins).map(p => p.name),
        mimeTypes: navigator.mimeTypes.length,
        chrome: !!window.chrome,
        permissions: typeof navigator.permissions,
        webglVendor: (() => { try {
            const c = document.createElement('canvas').getContext('webgl');
            const d = c.getExtension('WEBGL_debug_renderer_info');
            return {vendor: c.getParameter(d.UNMASKED_VENDOR_WEBGL), renderer: c.getParameter(d.UNMASKED_RENDERER_WEBGL)};
        } catch(e) { return null; } })(),
        canvasHash: (() => { try {
            const c = document.createElement('canvas'); c.width = 220; c.height = 30;
            const g = c.getContext('2d');
            g.textBaseline = 'top'; g.font = "14px 'Arial'";
            g.fillStyle = '#f60'; g.fillRect(0,0,110,20); g.fillStyle = '#069';
            g.fillText('crawlbase-fp', 2, 2);
            const s = c.toDataURL();
            let h = 0; for (let i = 0; i < s.length; i++) { h = (h * 31 + s.charCodeAt(i)) | 0; }
            return h;
        } catch(e) { return null; } })(),
        automationFlags: {
            cdcProps: Object.keys(window).filter(k => /^(cdc_|\\$cdc_|_phantom|__nightmare|__selenium|__webdriver|__playwright)/.test(k)),
            hasPlaywright: '__playwright' in window || '__pw_manual' in window,
            hasSelenium: '__selenium_unwrapped' in window || '__driver_evaluate' in window,
        },
    }))()"""
    with _session(req, res_obj) as s:
        fp = s.eval(expr)
    res_obj.data = fp


# --------------------------------------------------------------------------- #
# 复合：一次调用串多个动作
# --------------------------------------------------------------------------- #

_STEPS = {
    "navigate": act_navigate, "open": act_open, "eval": act_eval, "content": act_content,
    "text": act_text, "screenshot": act_screenshot, "pdf": act_pdf, "click": act_click,
    "type": act_type, "key": act_key, "scroll": act_scroll, "wait_for": act_wait_for,
    "wait_for_selector": act_wait_for_selector, "cookies": act_cookies,
    "set_cookies": act_set_cookies, "storage": act_storage, "fingerprint": act_fingerprint,
    "viewport": act_viewport, "frames": act_frames,
}
_META = {"do", "continue_on_error", "label", "retry", "retry_delay_s"}


def act_sequence(req: Request, res_obj: Result) -> None:
    steps = req.require("steps")
    if not isinstance(steps, list) or not steps:
        raise BadRequest("steps 必须是非空数组")

    results: list[dict] = []
    t0 = time.monotonic()
    # 整个 sequence 共用一个 session，避免每一步都重新 attach
    with _session(req, res_obj) as s:
        for idx, step in enumerate(steps):
            if not isinstance(step, dict):
                raise BadRequest(f"steps[{idx}] 必须是对象")
            do = str(step.get("do", "")).strip().lower()
            if do not in _STEPS:
                raise BadRequest(f"steps[{idx}].do = {do!r} 不认识",
                                 hint=f"可用步骤：{', '.join(sorted(_STEPS))}")
            label = step.get("label") or f"{idx}:{do}"
            entry: dict[str, Any] = {"index": idx, "do": do, "label": label}
            try:
                payload = {k: v for k, v in step.items() if k not in _META}
                _run_step_in_session(s, do, payload, req, res_obj, entry)
                entry["ok"] = True
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001
                entry.update({"ok": False, "error": {
                    "code": getattr(exc, "code", "RUNTIME_ERROR"), "message": str(exc)}})
                results.append(entry)
                if not step.get("continue_on_error", False):
                    res_obj.data = {"steps_total": len(steps), "steps_done": idx + 1,
                                    "aborted_at": idx, "results": results,
                                    "seconds": round(time.monotonic() - t0, 3)}
                    raise CrawlError(
                        f"sequence 在第 {idx} 步（{label}）失败，已中断",
                        hint='给该步加 "continue_on_error": true 可跳过',
                        detail=entry["error"],
                    )
                continue
            results.append(entry)

    res_obj.data = {"steps_total": len(steps), "steps_done": len(results),
                    "failed": sum(1 for r in results if not r.get("ok")),
                    "results": results, "seconds": round(time.monotonic() - t0, 3)}


def _run_step_in_session(s: BaseSession, do: str, payload: dict, req: Request,
                         res_obj: Result, entry: dict) -> None:
    """在已有 session 上执行单个步骤，结果塞进 entry['data']。"""
    if do == "navigate":
        entry["data"] = s.navigate(str(payload.get("url") or req.param("url")),
                                   wait_until=str(payload.get("wait_until", "load")))
    elif do == "open":
        url = str(payload.get("url", "about:blank"))
        entry["data"] = s.pick_page(create=True, new_url=url)
        if url != "about:blank":
            s.navigate(url)
    elif do == "eval":
        entry["data"] = {"result": s.eval(str(payload.get("expression") or payload.get("js")))}
    elif do == "content":
        html = s.content(selector=payload.get("selector"), outer=True)
        entry["data"] = {"bytes": len(html), "html": html[:4000]}
        if payload.get("save", True):
            entry["data"]["path"] = _save(req, res_obj, html.encode("utf-8"), ".html", "content")["path"]
    elif do == "text":
        txt = s.eval(f"(() => {{ const e = document.querySelector({json.dumps(str(payload['selector']))});"
                     " return e ? e.innerText : null; })()") if payload.get("selector") else \
              s.eval("document.body ? document.body.innerText : ''")
        entry["data"] = {"chars": len(txt or ""), "text": (txt or "")[:4000]}
    elif do == "screenshot":
        fmt = str(payload.get("format", "png"))
        data = s.screenshot(full_page=bool(payload.get("full_page", False)),
                            selector=payload.get("selector"), fmt=fmt)
        entry["data"] = {"path": _save(req, res_obj, data, f".{fmt}", "screenshot")["path"]}
    elif do == "pdf":
        entry["data"] = {"path": _save(req, res_obj, s.pdf(), ".pdf", "pdf")["path"]}
    elif do == "click":
        entry["data"] = s.click(selector=payload.get("selector"), x=payload.get("x"), y=payload.get("y"),
                                button=str(payload.get("button", "left")),
                                clicks=int(payload.get("clicks", 1) or 1),
                                mode=str(payload.get("mode", "auto")))
    elif do == "type":
        entry["data"] = s.type_text(str(payload.get("text", "")), selector=payload.get("selector"),
                                    clear=bool(payload.get("clear", False)),
                                    delay_ms=int(payload.get("delay_ms", 0) or 0))
    elif do == "key":
        entry["data"] = s.press_key(str(payload.get("keys", "")))
    elif do == "scroll":
        entry["data"] = s.scroll(delta_y=int(payload.get("delta_y", 0) or 0),
                                 delta_x=int(payload.get("delta_x", 0) or 0),
                                 selector=payload.get("selector"))
    elif do == "wait_for":
        expr = str(payload.get("expression", ""))
        val = s.wait_for(expr, timeout=float(payload.get("timeout_s", 15) or 15))
        entry["data"] = {"found": bool(val), "value": val}
        if not val and not payload.get("optional", False):
            raise CrawlError(f"wait_for 超时：{expr}", code="TIMEOUT")
    elif do == "wait_for_selector":
        sel = str(payload.get("selector", ""))
        ok = s.wait_for_selector(sel, timeout=float(payload.get("timeout_s", 15) or 15),
                                 state=str(payload.get("state", "visible")))
        entry["data"] = {"found": ok, "selector": sel}
        if not ok and not payload.get("optional", False):
            raise CrawlError(f"wait_for_selector 超时：{sel}", code="TIMEOUT")
    elif do == "cookies":
        ck = s.get_cookies(urls=payload.get("urls"))
        entry["data"] = {"count": len(ck)}
    elif do == "set_cookies":
        entry["data"] = {"applied": s.set_cookies(list(payload.get("cookies") or []))}
    elif do == "storage":
        entry["data"] = s.storage(str(payload.get("kind", "local")),
                                  action=str(payload.get("action", "dump")),
                                  key=payload.get("key"), value=payload.get("value"))
    elif do == "fingerprint":
        entry["data"] = s.eval("({ua: navigator.userAgent, wd: navigator.webdriver})")
    elif do == "viewport":
        entry["data"] = s.set_viewport(int(payload.get("width", 1280)), int(payload.get("height", 800)))
    elif do == "frames":
        entry["data"] = {"frames": s.frames()}
    else:  # pragma: no cover
        raise CrawlError(f"未实现步骤 {do}", code="NOT_IMPLEMENTED")


ACTIONS = {
    "status": act_status,
    "launch": act_launch,
    "shutdown": act_shutdown,
    "targets": act_targets,
    "open": act_open,
    "activate": act_activate,
    "close_tab": act_close_tab,
    "navigate": act_navigate,
    "eval": act_eval,
    "content": act_content,
    "text": act_text,
    "screenshot": act_screenshot,
    "pdf": act_pdf,
    "frames": act_frames,
    "viewport": act_viewport,
    "click": act_click,
    "type": act_type,
    "key": act_key,
    "scroll": act_scroll,
    "wait_for": act_wait_for,
    "wait_for_selector": act_wait_for_selector,
    "cookies": act_cookies,
    "set_cookies": act_set_cookies,
    "storage": act_storage,
    "snapshot": act_snapshot,
    "fingerprint": act_fingerprint,
    "sequence": act_sequence,
}
