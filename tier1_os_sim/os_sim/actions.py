"""第一档的动作实现。

对外暴露两类动作：
1. **原子动作**（click / type / scroll / locate …）—— 需要精细控制时用；
2. **sequence** —— 一次调用执行一串步骤，步骤间失败可中断或跳过。
   这是给其他 Agent 用的主入口：把一整套「像人一样操作界面」压缩成一次工具调用。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from common.envelope import Request, Result
from common.errors import BadRequest, CrawlError
from common.registry import REPO_ROOT

from . import humanize, replay as replay_mod, vision, win_input
from .backend import BaseBackend, make_backend
from .humanize import TypingProfile

TIER_DIR = REPO_ROOT / "tier1_os_sim"
TRACES_DIR = TIER_DIR / "traces"


# --------------------------------------------------------------------------- #
# 公共
# --------------------------------------------------------------------------- #

def _backend(req: Request, res_obj: Result) -> BaseBackend:
    if not win_input.IS_WINDOWS and (req.param("backend") or "auto") in ("auto", "native", None):
        res_obj.warn("当前不是 Windows，自动改用 pyautogui 后端（轨迹精度会下降）")
    be = make_backend(
        req.param("backend"),
        rng=humanize.new_rng(req.param("seed")),
        target_size=float(req.param("element_size", 24) or 24),
        abort_check=bool(req.param("abort_check", True)),
    )
    res_obj.set_engine(be.name)
    return be


def resolve_image(name: str, req: Request) -> Path:
    """把图片名解析成真实路径。查找顺序：绝对路径 -> image_dir -> cwd -> tier/images -> artifacts。"""
    p = Path(name)
    if p.is_absolute() and p.is_file():
        return p
    candidates = []
    if req.param("image_dir"):
        candidates.append(Path(str(req.param("image_dir"))) / name)
    candidates.append(Path.cwd() / name)
    candidates.append(TIER_DIR / "images" / name)
    candidates.append(TIER_DIR / "images" / f"{name}.png")
    candidates.append((req.artifacts_dir or TIER_DIR) / name)
    for c in candidates:
        if c.is_file():
            return c
    raise CrawlError(
        f"找不到模板图片 {name!r}",
        code="TARGET_NOT_FOUND",
        hint=f"已尝试：{[str(c) for c in candidates]}；可传 image_dir 或用绝对路径",
    )


def _region(req: Request, key: str = "region") -> Any:
    r = req.param(key)
    if isinstance(r, dict):
        return (r["left"], r["top"], r["width"], r["height"])
    return r


def _confidence(req: Request, step: dict | None = None) -> float:
    if step and step.get("confidence") is not None:
        return float(step["confidence"])
    return float(req.param("confidence", 0.85) or 0.85)


def _scales(req: Request, step: dict | None = None) -> list[float] | None:
    raw = (step or {}).get("scales", req.param("scales"))
    if not raw:
        return None
    if isinstance(raw, str):
        return [float(x) for x in raw.split(",") if x.strip()]
    return [float(x) for x in raw]


# --------------------------------------------------------------------------- #
# 原子动作
# --------------------------------------------------------------------------- #

def act_health(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("diagnostics")
    res_obj.data = {
        "platform": "windows" if win_input.IS_WINDOWS else "非 Windows",
        "vision": vision.health(),
        "abort_vk": hex(win_input.VK_ABORT),
        "paths": {
            "tier_dir": str(TIER_DIR),
            "images": str(TIER_DIR / "images"),
            "traces": str(TRACES_DIR),
        },
        "cursor": win_input.get_cursor_pos() if win_input.IS_WINDOWS else None,
        "foreground_window": win_input.foreground_window() if win_input.IS_WINDOWS else None,
    }


def act_screen_info(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("win32")
    res_obj.data = {
        "virtual": win_input.screen_bounds("virtual"),
        "primary": win_input.screen_bounds("primary"),
        "cursor": win_input.get_cursor_pos(),
        "dpi_mode": win_input.DPI_MODE,
    }


def act_screenshot(req: Request, res_obj: Result) -> None:
    region = _region(req)
    img = vision.grab(region)
    res_obj.set_engine("pillow" if vision.HAS_PIL else "win32-bitblt")
    out = req.out_dir(TIER_DIR) / f"screen_{int(time.time() * 1000)}.png"
    vision.save_png(img, out)
    art = res_obj.add_artifact(out, kind="screenshot", width=img.width, height=img.height)
    res_obj.data = {
        "path": art["path"], "width": img.width, "height": img.height,
        "region": region or "full",
    }


def act_move(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    x, y = float(req.require("x")), float(req.require("y"))
    res_obj.data = be.move_human(x, y, duration_scale=float(req.param("duration_scale", 1.0) or 1.0))


def act_click(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    x, y = req.param("x"), req.param("y")
    if x is None or y is None:
        raise BadRequest("click 需要 x/y；若想按图片点击请用 click_image")
    res_obj.data = be.click(float(x), float(y),
                            button=str(req.param("button", "left")),
                            clicks=int(req.param("clicks", 1) or 1),
                            element_size=req.param("element_size"))


def act_double_click(req: Request, res_obj: Result) -> None:
    req.params["clicks"] = 2
    act_click(req, res_obj)


def act_right_click(req: Request, res_obj: Result) -> None:
    req.params["button"] = "right"
    act_click(req, res_obj)


def act_hover(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    x, y = float(req.require("x")), float(req.require("y"))
    move = be.move_human(x, y)
    humanize.sleep(float(req.param("hold_s", 0.4) or 0.4))
    res_obj.data = {"move": move, "hold_s": req.param("hold_s", 0.4)}


def act_drag(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    res_obj.data = be.drag(
        float(req.require("x1")), float(req.require("y1")),
        float(req.require("x2")), float(req.require("y2")),
        button=str(req.param("button", "left")),
    )


def act_scroll(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    if req.param("x") is not None and req.param("y") is not None:
        be.move_human(float(req.param("x")), float(req.param("y")))
    res_obj.data = be.scroll_human(int(req.param("delta", -3) or -3),
                                   horizontal=bool(req.param("horizontal", False)))


def act_type(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    text = str(req.require("text"))
    prof = TypingProfile(
        wpm=float(req.param("wpm", 62) or 62),
        typo_prob=float(req.param("typo_prob", 0.012) or 0.0) if req.param("typo_prob") is not None else 0.012,
    )
    if req.param("human", True) is False:
        # 快路径：不要节奏，直接灌
        for ch in text:
            be.type_char(ch)
        res_obj.data = {"chars": len(text), "human": False}
        return
    res_obj.data = be.type_text(text, profile=prof)
    res_obj.data["human"] = True


def act_key(req: Request, res_obj: Result) -> None:
    be = _backend(req, res_obj)
    keys = req.require("keys")
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split("+") if k.strip()]
    res_obj.data = be.key_combo(list(keys))


def _read_clipboard() -> str:
    """读剪贴板纯文本（ctypes，零依赖）。64 位下 HANDLE 必须声明 restype，
    否则被截断成 32 位 —— GlobalLock 直接访问违例。"""
    import ctypes

    CF_UNICODETEXT = 13
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    u.IsClipboardFormatAvailable.restype = ctypes.c_bool
    u.OpenClipboard.argtypes = [ctypes.c_void_p]
    u.OpenClipboard.restype = ctypes.c_bool
    u.GetClipboardData.argtypes = [ctypes.c_uint]
    u.GetClipboardData.restype = ctypes.c_void_p
    u.CloseClipboard.restype = ctypes.c_bool
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not u.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""
    for _ in range(6):
        if u.OpenClipboard(None):
            try:
                h = u.GetClipboardData(CF_UNICODETEXT)
                if not h:
                    return ""
                ptr = k.GlobalLock(h)
                if not ptr:
                    return ""
                try:
                    return str(ctypes.c_wchar_p(ptr).value or "")
                finally:
                    k.GlobalUnlock(h)
            finally:
                u.CloseClipboard()
        time.sleep(0.15)
    return ""


def act_clipboard_read(req: Request, res_obj: Result) -> None:
    """读剪贴板纯文本。"""
    res_obj.set_engine("tkinter")
    txt = _read_clipboard()
    res_obj.data = {"chars": len(txt), "empty": not txt, "text": txt}


def act_select_all_copy(req: Request, res_obj: Result) -> None:
    """Ctrl+A 全选 + Ctrl+C 复制 + 读剪贴板 —— 「整页文本拿取」一条龙。

    前台窗口是浏览器页面时，拿到的就是整页渲染文本（比截图 OCR 精确）。
    gap_s / gap2_s 控制两次按键之间的等待，给页面/剪贴板留反应时间。"""
    be = _backend(req, res_obj)
    be.key_combo(["ctrl", "a"])
    humanize.sleep(float(req.param("gap_s", 0.25) or 0.25))
    be.key_combo(["ctrl", "c"])
    humanize.sleep(float(req.param("gap2_s", 0.4) or 0.4))
    txt = _read_clipboard()
    res_obj.set_engine("tkinter")
    res_obj.data = {"chars": len(txt), "empty": not txt, "text": txt}


def act_pixel(req: Request, res_obj: Result) -> None:
    x, y = int(req.require("x")), int(req.require("y"))
    res_obj.set_engine("pillow")
    res_obj.data = {"x": x, "y": y, "rgb": vision.pixel_at(x, y)}


def act_locate(req: Request, res_obj: Result) -> None:
    img = resolve_image(str(req.require("image")), req)
    region = _region(req)
    res_obj.set_engine("opencv" if vision.HAS_CV2 else "numpy-fft")
    if req.param("save_context", False):
        ctx = vision.grab(region)
        out = req.out_dir(TIER_DIR) / f"context_{int(time.time() * 1000)}.png"
        vision.save_png(ctx, out)
        res_obj.add_artifact(out, kind="context")
    matches = vision.locate(
        img, region=region, confidence=_confidence(req),
        grayscale=bool(req.param("grayscale", True)),
        max_results=int(req.param("max_results", 5) or 5),
        scales=_scales(req),
    )
    res_obj.data = {
        "found": bool(matches), "count": len(matches),
        "template": str(img), "matches": matches,
    }
    if not matches:
        res_obj.warn(f"屏幕上没找到 {img.name}（阈值 {_confidence(req)}）")


def act_wait_for_image(req: Request, res_obj: Result) -> None:
    img = resolve_image(str(req.require("image")), req)
    res_obj.set_engine("opencv" if vision.HAS_CV2 else "numpy-fft")
    m = vision.wait_for(
        img, timeout_s=float(req.param("timeout_s", 10) or 10),
        interval_s=float(req.param("interval_s", 0.4) or 0.4),
        confidence=_confidence(req), region=_region(req),
        grayscale=bool(req.param("grayscale", True)), scales=_scales(req),
    )
    res_obj.data = {"found": bool(m), "match": m, "template": str(img)}
    if not m:
        res_obj.warn(f"等待超时：{img.name} 始终没出现")


def act_click_image(req: Request, res_obj: Result) -> None:
    """先视觉定位再点击 —— 最常用的一条龙动作。"""
    name = str(req.require("image"))
    img = resolve_image(name, req)
    region = _region(req)
    timeout = float(req.param("timeout_s", 10) or 10)
    m = vision.wait_for(img, timeout_s=timeout, interval_s=0.4,
                        confidence=_confidence(req), region=region,
                        grayscale=bool(req.param("grayscale", True)), scales=_scales(req))
    res_obj.set_engine("opencv" if vision.HAS_CV2 else "numpy-fft")
    if not m:
        ctx = vision.grab(region)
        out = req.out_dir(TIER_DIR) / f"miss_{int(time.time() * 1000)}.png"
        vision.save_png(ctx, out)
        res_obj.add_artifact(out, kind="screenshot-on-miss")
        raise CrawlError(
            f"点击失败：{timeout}s 内没在屏幕上找到 {name}",
            code="TARGET_NOT_FOUND",
            hint=f"截图已存到 {out}，请照着裁剪模板图放进 tier1_os_sim/images/",
            detail={"template": str(img), "confidence": _confidence(req)},
        )
    be = _backend(req, res_obj)
    click = be.click(float(m["center"][0]), float(m["center"][1]),
                     button=str(req.param("button", "left")),
                     clicks=int(req.param("clicks", 1) or 1),
                     element_size=float(m["size"][0]) if m.get("size") else None)
    res_obj.data = {"match": m, "click": click, "template": str(img)}


def act_window_list(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("win32")
    wins = win_input.list_windows()
    needle = req.param("title_contains")
    if needle:
        wins = [w for w in wins if str(needle).lower() in w["title"].lower()]
    res_obj.data = {"count": len(wins), "windows": wins[: int(req.param("limit", 50) or 50)]}


def act_window_focus(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("win32")
    w = win_input.find_window(
        title_contains=req.param("title"),
        class_contains=req.param("class"),
        pid=req.param("pid"),
    )
    if not w:
        raise CrawlError("找不到目标窗口", code="TARGET_NOT_FOUND",
                         hint="先用 window_list 看有哪些窗口标题")
    ok = win_input.activate_window(w["hwnd"])
    humanize.sleep(float(req.param("settle_s", 0.35) or 0.35))
    res_obj.data = {"window": w, "activated": ok, "client_rect": win_input.window_client_rect(w["hwnd"])}


def act_sleep(req: Request, res_obj: Result) -> None:
    s = float(req.require("seconds"))
    res_obj.set_engine("clock")
    time.sleep(min(s, 600))
    res_obj.data = {"slept_s": s}


# --------------------------------------------------------------------------- #
# 录制 / 回放
# --------------------------------------------------------------------------- #

def act_record(req: Request, res_obj: Result) -> None:
    duration = float(req.param("duration_s", 10) or 10)
    name = str(req.param("trace") or f"trace_{int(time.time())}.json")
    if not name.endswith(".json"):
        name += ".json"
    TRACES_DIR.mkdir(parents=True, exist_ok=True)
    path = TRACES_DIR / name
    res_obj.set_engine("pynput")
    res_obj.warn(f"开始录制 {duration}s，期间你的真实键鼠操作会被记录；按 F12 提前结束")
    events, stats = replay_mod.record(
        duration, out_path=path,
        capture_moves=bool(req.param("capture_moves", True)),
        move_min_interval_ms=int(req.param("move_min_interval_ms", 12) or 12),
        record_text=bool(req.param("record_text", False)),
    )
    art = res_obj.add_artifact(path, kind="trace", events=len(events))
    res_obj.data = {**stats, "trace": art["path"]}


def act_replay(req: Request, res_obj: Result) -> None:
    trace = req.param("trace")
    inline = req.param("events")
    if inline:
        events = list(inline)
    elif trace:
        p = Path(str(trace))
        if not p.is_file():
            p = TRACES_DIR / str(trace)
        if not p.is_file():
            p = TRACES_DIR / f"{trace}.json"
        if not p.is_file():
            raise CrawlError(f"找不到 trace 文件 {trace!r}", code="TARGET_NOT_FOUND",
                             hint=f"trace 目录：{TRACES_DIR}")
        events = replay_mod.load_trace(p)
    else:
        raise BadRequest("replay 需要 trace 文件名或 events 数组")
    be = _backend(req, res_obj)
    res_obj.data = replay_mod.replay(
        events, be,
        speed=float(req.param("speed", 1.0) or 1.0),
        max_gap_ms=int(req.param("max_gap_ms", 2500) or 2500),
    )


def act_trace_list(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("fs")
    items = []
    if TRACES_DIR.is_dir():
        for f in sorted(TRACES_DIR.glob("*.json")):
            st = f.stat()
            items.append({"name": f.name, "path": str(f), "bytes": st.st_size,
                          "mtime": int(st.st_mtime)})
    res_obj.data = {"traces": items, "dir": str(TRACES_DIR)}


# --------------------------------------------------------------------------- #
# sequence：给 Agent 的主入口
# --------------------------------------------------------------------------- #

_STEPS: dict[str, Callable[[Request, Result], None]] = {
    "move": act_move,
    "click": act_click,
    "double_click": act_double_click,
    "right_click": act_right_click,
    "hover": act_hover,
    "drag": act_drag,
    "scroll": act_scroll,
    "type": act_type,
    "key": act_key,
    "clipboard_read": act_clipboard_read,
    "select_all_copy": act_select_all_copy,
    "sleep": act_sleep,
    "locate": act_locate,
    "wait_for_image": act_wait_for_image,
    "click_image": act_click_image,
    "screenshot": act_screenshot,
    "window_focus": act_window_focus,
    "window_list": act_window_list,
    "pixel": act_pixel,
}

_ALIASES = {
    "doubleclick": "double_click",
    "rightclick": "right_click",
    "click_img": "click_image",
    "wait_image": "wait_for_image",
    "focus": "window_focus",
    "wait": "sleep",
}

#: 这些字段是「本步的 do 参数」，其余字段作为子步骤参数传给对应 action
_META_KEYS = {"do", "continue_on_error", "retry", "retry_delay_s", "label"}


def act_sequence(req: Request, res_obj: Result) -> None:
    """把一串步骤一次性执行完。

    步骤格式：{"do": "click_image", "image": "search.png", "confidence": 0.9, "retry": 2}
    失败默认整串中断；单步可加 "continue_on_error": true 跳过。
    """
    steps = req.require("steps")
    if not isinstance(steps, list) or not steps:
        raise BadRequest("steps 必须是非空数组")

    results: list[dict] = []
    failed = 0
    t0 = time.monotonic()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise BadRequest(f"steps[{idx}] 必须是对象")
        raw_do = str(step.get("do", "")).strip().lower()
        do = _ALIASES.get(raw_do, raw_do)
        if do not in _STEPS:
            raise BadRequest(
                f"steps[{idx}].do = {raw_do!r} 不认识",
                hint=f"可用步骤：{', '.join(sorted(_STEPS))}",
            )
        label = step.get("label") or f"{idx}:{do}"
        params = {k: v for k, v in step.items() if k not in _META_KEYS}
        sub_req = Request(
            action=do,
            params={**{k: v for k, v in req.params.items() if k not in ("steps",)}, **params},
            artifacts_dir=req.artifacts_dir,
            timeout_s=req.timeout_s,
            dry_run=False,
        )
        retries = int(step.get("retry", 0) or 0)
        entry: dict[str, Any] = {"index": idx, "do": do, "label": label}
        for attempt in range(retries + 1):
            sub_res = Result(1, "os-sim", do)
            try:
                _STEPS[do](sub_req, sub_res)
                entry.update({"ok": True, "data": _compact(sub_res.data), "attempt": attempt + 1})
                res_obj.artifacts.extend(sub_res.artifacts)
                res_obj.warnings.extend(sub_res.warnings)
                break
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt < retries:
                    delay = float(step.get("retry_delay_s", 0.6) or 0.6)
                    res_obj.warn(f"步骤 {label} 第 {attempt + 1} 次失败：{exc}；{delay}s 后重试")
                    time.sleep(delay)
                    continue
                entry.update({"ok": False, "error": {
                    "code": getattr(exc, "code", "RUNTIME_ERROR"),
                    "message": str(exc),
                }, "attempt": attempt + 1})
                failed += 1
        results.append(entry)
        if not entry.get("ok") and not step.get("continue_on_error", False):
            res_obj.set_engine("sequence")
            res_obj.data = {
                "steps_total": len(steps), "steps_done": idx + 1, "failed": failed,
                "aborted_at": idx, "results": results,
                "seconds": round(time.monotonic() - t0, 3),
            }
            raise CrawlError(
                f"sequence 在第 {idx} 步（{label}）失败，已中断",
                hint="给该步加 \"continue_on_error\": true 可跳过；或加 \"retry\": N 重试",
                detail=entry.get("error"),
            )

    res_obj.set_engine("sequence")
    res_obj.data = {
        "steps_total": len(steps), "steps_done": len(results), "failed": failed,
        "results": results, "seconds": round(time.monotonic() - t0, 3),
    }


def _compact(data: dict | None) -> dict:
    """把子步骤产出压缩一下，避免 sequence 返回体爆炸（截图路径保留）。"""
    if not data:
        return {}
    out = dict(data)
    if "matches" in out and isinstance(out["matches"], list):
        out["matches"] = out["matches"][:3]
    if "window" in out and isinstance(out["window"], dict):
        out["window"] = {k: out["window"].get(k) for k in ("hwnd", "title", "class")}
    return out


ACTIONS = {
    "health": act_health,
    "screen_info": act_screen_info,
    "screenshot": act_screenshot,
    "move": act_move,
    "click": act_click,
    "double_click": act_double_click,
    "right_click": act_right_click,
    "hover": act_hover,
    "drag": act_drag,
    "scroll": act_scroll,
    "type": act_type,
    "key": act_key,
    "clipboard_read": act_clipboard_read,
    "select_all_copy": act_select_all_copy,
    "pixel": act_pixel,
    "locate": act_locate,
    "wait_for_image": act_wait_for_image,
    "click_image": act_click_image,
    "window_list": act_window_list,
    "window_focus": act_window_focus,
    "sleep": act_sleep,
    "record": act_record,
    "replay": act_replay,
    "trace_list": act_trace_list,
    "sequence": act_sequence,
}
