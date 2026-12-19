"""共享的「步骤执行器」：把一串 step 跑在任意 BaseSession 上。

第二/三/四档都用它，所以「sequence 步骤怎么写」在三档之间是同一套词汇，
调用方不需要为每一档重新学一遍。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .errors import BadRequest, CrawlError
from .session import BaseSession

#: 除这些键以外，其余键都作为参数传给具体步骤
META_KEYS = {"do", "continue_on_error", "label", "retry", "retry_delay_s", "optional"}


@dataclass
class StepContext:
    """步骤执行时的上下文：负责产物落盘与全局参数兜底。"""

    save: Callable[[bytes, str, str], dict]
    params: dict[str, Any]

    def p(self, payload: dict, key: str, default: Any = None) -> Any:
        if key in payload:
            return payload[key]
        return self.params.get(key, default)


# --------------------------------------------------------------------------- #
# 单个步骤
# --------------------------------------------------------------------------- #

def _do_navigate(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    url = pl.get("url") or ctx.params.get("url")
    if not url:
        raise BadRequest("navigate 缺 url")
    out = s.navigate(str(url), wait_until=str(pl.get("wait_until", "load")))
    return out


def _do_open(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    url = str(pl.get("url", "about:blank"))
    out = s.pick_page(create=True, new_url=url)
    if url != "about:blank":
        s.navigate(url)
    return out


def _do_eval(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    expr = pl.get("expression") or pl.get("js")
    if not expr:
        raise BadRequest("eval 缺 expression")
    return {"result": s.eval(str(expr))}


def _do_content(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    html = s.content(selector=pl.get("selector"), outer=bool(pl.get("outer", True)))
    out: dict[str, Any] = {"bytes": len(html), "html": html[: int(pl.get("preview_chars", 4000) or 4000)]}
    if pl.get("save", True):
        out["path"] = ctx.save(html.encode("utf-8"), ".html", "content")["path"]
    return out


def _do_text(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    sel = pl.get("selector")
    if sel:
        txt = s.eval(f"(() => {{ const e = document.querySelector({json.dumps(str(sel))});"
                     " return e ? e.innerText : null; })()")
        if txt is None:
            raise CrawlError(f"找不到元素 {sel!r}", code="TARGET_NOT_FOUND")
    else:
        txt = s.eval("document.body ? document.body.innerText : ''")
    return {"chars": len(txt or ""), "text": (txt or "")[: int(pl.get("preview_chars", 4000) or 4000)]}


def _do_screenshot(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    fmt = str(pl.get("format", "png")).lower()
    data = s.screenshot(full_page=bool(pl.get("full_page", False)),
                        selector=pl.get("selector"), fmt=fmt)
    return {"path": ctx.save(data, f".{fmt}", "screenshot")["path"], "bytes": len(data)}


def _do_pdf(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return {"path": ctx.save(s.pdf(landscape=bool(pl.get("landscape", False))), ".pdf", "pdf")["path"]}


def _do_click(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return s.click(selector=pl.get("selector"), x=pl.get("x"), y=pl.get("y"),
                   button=str(pl.get("button", "left")),
                   clicks=int(pl.get("clicks", 1) or 1),
                   mode=str(pl.get("mode", "auto")))


def _do_type(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return s.type_text(str(pl.get("text", "")), selector=pl.get("selector"),
                       clear=bool(pl.get("clear", False)),
                       mode=str(pl.get("mode", "auto")),
                       delay_ms=int(pl.get("delay_ms", 0) or 0))


def _do_key(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return s.press_key(str(pl.get("keys", "")))


def _do_scroll(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return s.scroll(delta_y=int(pl.get("delta_y", 0) or 0),
                    delta_x=int(pl.get("delta_x", 0) or 0),
                    selector=pl.get("selector"))


def _do_wait_for(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    expr = str(pl.get("expression", ""))
    if not expr:
        raise BadRequest("wait_for 缺 expression")
    val = s.wait_for(expr, timeout=float(pl.get("timeout_s", 15) or 15))
    if not val and not pl.get("optional", False):
        raise CrawlError(f"wait_for 超时：{expr}", code="TIMEOUT")
    return {"found": bool(val), "value": val}


def _do_wait_for_selector(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    sel = str(pl.get("selector", ""))
    if not sel:
        raise BadRequest("wait_for_selector 缺 selector")
    ok = s.wait_for_selector(sel, timeout=float(pl.get("timeout_s", 15) or 15),
                             state=str(pl.get("state", "visible")))
    if not ok and not pl.get("optional", False):
        raise CrawlError(f"wait_for_selector 超时：{sel}", code="TIMEOUT")
    return {"found": ok, "selector": sel}


def _do_cookies(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    ck = s.get_cookies(urls=pl.get("urls"), include_values=bool(pl.get("include_values", False)))
    return {"count": len(ck), "cookies": ck if pl.get("include_values") else None}


def _do_set_cookies(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return {"applied": s.set_cookies(list(pl.get("cookies") or []))}


def _do_storage(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return {"result": s.storage(str(pl.get("kind", "local")),
                                action=str(pl.get("action", "dump")),
                                key=pl.get("key"), value=pl.get("value"))}


def _do_viewport(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return s.set_viewport(int(pl.get("width", 1280)), int(pl.get("height", 800)),
                          dsf=float(pl.get("device_scale_factor", 1.0) or 1.0))


def _do_frames(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    return {"frames": s.frames()}


def _do_sleep(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    secs = float(pl.get("seconds", 1) or 1)
    time.sleep(min(secs, 600))
    return {"slept_s": secs}


def _do_snapshot(s: BaseSession, pl: dict, ctx: StepContext) -> dict:
    """把当前会话的登录态与身份导出成 JSON —— 用于跨档迁移。"""
    snap = {
        "protocol": "crawlbase/session-snapshot/1",
        "created_at": time.time(),
        "url": s.eval("location.href"),
        "user_agent": s.eval("navigator.userAgent"),
        "webdriver": s.eval("navigator.webdriver"),
        "timezone": s.eval("Intl.DateTimeFormat().resolvedOptions().timeZone"),
        "viewport": s.eval("({width: innerWidth, height: innerHeight, dpr: devicePixelRatio})"),
        "cookies": s.get_cookies(include_values=True),
        "local_storage": s.storage("local"),
        "session_storage": s.storage("session"),
    }
    name = str(pl.get("name") or f"snapshot_{int(time.time())}.json")
    if not name.endswith(".json"):
        name += ".json"
    data = json.dumps(snap, ensure_ascii=False, indent=2).encode("utf-8")
    return {"path": ctx.save(data, ".json", "session-snapshot")["path"],
            "cookies": len(snap["cookies"]),
            "local_storage_keys": len(snap["local_storage"] or {})}


STEPS: dict[str, Callable[[BaseSession, dict, StepContext], dict]] = {
    "navigate": _do_navigate,
    "open": _do_open,
    "eval": _do_eval,
    "content": _do_content,
    "text": _do_text,
    "screenshot": _do_screenshot,
    "pdf": _do_pdf,
    "click": _do_click,
    "type": _do_type,
    "key": _do_key,
    "scroll": _do_scroll,
    "wait_for": _do_wait_for,
    "wait_for_selector": _do_wait_for_selector,
    "cookies": _do_cookies,
    "set_cookies": _do_set_cookies,
    "storage": _do_storage,
    "sleep": _do_sleep,
    "viewport": _do_viewport,
    "frames": _do_frames,
    "snapshot": _do_snapshot,
}


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #

def run_steps(
    session: BaseSession,
    steps: list,
    ctx: StepContext,
    *,
    preview_keys: tuple[str, ...] = (),
) -> dict:
    """按顺序执行 steps。任一步失败默认中断整个序列，除非该步带 continue_on_error。"""
    if not isinstance(steps, list) or not steps:
        raise BadRequest("steps 必须是非空数组")

    results: list[dict] = []
    t0 = time.monotonic()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise BadRequest(f"steps[{idx}] 必须是对象")
        raw = str(step.get("do", "")).strip().lower()
        do = _ALIASES.get(raw, raw)
        if do not in STEPS:
            raise BadRequest(
                f"steps[{idx}].do = {raw!r} 不认识",
                hint=f"可用步骤：{', '.join(sorted(STEPS))}",
            )
        label = step.get("label") or f"{idx}:{do}"
        payload = {k: v for k, v in step.items() if k not in META_KEYS}
        retries = int(step.get("retry", 0) or 0)
        entry: dict[str, Any] = {"index": idx, "do": do, "label": label}

        for attempt in range(retries + 1):
            try:
                entry["data"] = STEPS[do](session, payload, ctx)
                entry["ok"] = True
                entry["attempt"] = attempt + 1
                break
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt < retries:
                    delay = float(step.get("retry_delay_s", 0.6) or 0.6)
                    time.sleep(delay)
                    continue
                entry.update({
                    "ok": False, "attempt": attempt + 1,
                    "error": {"code": getattr(exc, "code", "RUNTIME_ERROR"), "message": str(exc)},
                })
        results.append(entry)

        if not entry.get("ok") and not step.get("continue_on_error", False):
            raise CrawlError(
                f"sequence 在第 {idx} 步（{label}）失败，已中断",
                hint='给该步加 "continue_on_error": true 可跳过；或加 "retry": N 重试',
                detail={
                    "steps_total": len(steps), "steps_done": idx + 1, "aborted_at": idx,
                    "results": results, "seconds": round(time.monotonic() - t0, 3),
                    "step_error": entry.get("error"),
                },
            )

    return {
        "steps_total": len(steps),
        "steps_done": len(results),
        "failed": sum(1 for r in results if not r.get("ok")),
        "results": results,
        "seconds": round(time.monotonic() - t0, 3),
    }


_ALIASES = {
    "goto": "navigate",
    "screenshot_full": "screenshot",
    "wait": "sleep",
    "wait_selector": "wait_for_selector",
    "js": "eval",
    "fill": "type",
    "press": "key",
    "snapshot_session": "snapshot",
}


def default_artifact_saver(tier_dir: Path):
    """生成一个把产物落到 <tier>/ 默认输出目录的 save 函数。"""
    from .envelope import _default_artifacts_dir  # 复用同一套目录规则

    def _save(data: bytes, ext: str, kind: str) -> dict:
        out_dir = _default_artifacts_dir(tier_dir)
        path = out_dir / f"{kind}_{int(time.time() * 1000)}{ext}"
        path.write_bytes(data)
        return {"kind": kind, "path": str(path.resolve()), "bytes": len(data)}

    return _save
