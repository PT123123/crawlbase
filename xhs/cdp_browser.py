"""Shared crawlbase tier2 plumbing for the Xiaohongshu collectors.

One real Edge behind --remote-debugging-port, one dedicated persistent profile that already
holds the 小红书 login (id_token + web_session), and synthetic CDP input for every gesture.
No site API is called; nothing is fetched outside the browser.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))
from common.browsers import find_browser  # noqa: E402
from tier2_real_browser_cdp.real_browser import launcher  # noqa: E402
from tier2_real_browser_cdp.real_browser.sessions import CdpSession  # noqa: E402

HOUSING = Path(os.environ.get("HOUSING_ROOT") or (CRAWLBASE.parent / "housing")).resolve()
XHS_ROOT = HOUSING / "小产权"
DB_PATH = XHS_ROOT / "data" / "xhs.sqlite"
PORT = int(os.environ.get("XHS_CDP_PORT") or 9222)

#: risk-control / login walls. Never trust that navigation returned.
BLOCK_MARKERS = ("验证码", "安全验证", "人机验证", "访问过于频繁", "请求过于频繁", "操作过于频繁", "滑块")
LOGIN_MARKERS = ("登录后查看搜索结果", "扫码登录", "手机号登录")

STATE_LABELS = {
    "initializing": "初始化采集任务", "opening_browser": "连接带调试口的 Edge",
    "waiting_login": "等待登录态恢复", "searching": "打开关键词结果页",
    "scrolling": "人工式滚动加载", "reading_cards": "读取笔记卡片",
    "opening_note": "打开笔记详情", "reading_note": "读取正文原文",
    "expanding_comments": "滚动并展开评论区", "reading_comments": "读取评论原文",
    "saving": "写入数据库与原文", "paused": "采集已暂停",
    "complete": "采集完成", "partial": "本批采集结束",
    "blocked": "被拦截，需人工处理", "error": "采集异常",
}


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def set_state(run: Path, state: str, message: str | None = None, **details) -> None:
    """Persist the machine the console renders; heartbeat lets the console detect stalls."""
    path = run / "state.json"
    machine = read_json(path, {}) or {}
    now = datetime.now(SHANGHAI).isoformat()
    label = STATE_LABELS.get(state, state)
    event = {"state": state, "label": label, "message": message or label, "at": now, **details}
    history = machine.get("history", [])
    if not history or not all(history[-1].get(k) == v for k, v in event.items() if k != "at"):
        history = (history + [event])[-80:]
    machine.update({"state": state, "label": label, "message": event["message"],
                    "updatedAt": now, "heartbeatAt": now, "history": history, **details})
    dump(path, machine)


def wait_if_paused(run: Path) -> None:
    """Honour the console's pause flag at safe stopping points; Edge window stays open."""
    while True:
        control = read_json(run / "control.json", {}) or {}
        if control.get("status") != "paused":
            return
        set_state(run, "paused", "控制台请求暂停；本批停在安全点等待")
        time.sleep(1)


def human_sleep(low: float, high: float) -> None:
    time.sleep(random.uniform(low, high))


def xhs_profile_dir() -> Path:
    """The tier2 persistent profile is where the existing 小红书 login lives."""
    return Path(launcher.resolve_profile_dir("edge", "persistent")[0])


def ensure_edge(port: int = PORT, profile: Path | None = None,
                start_url: str = "https://www.xiaohongshu.com/explore") -> dict:
    """Reuse the debug browser if one is already up, else spawn real Edge with CDP enabled."""
    if launcher.port_in_use(port):
        return {"reused": True, "port": port, "profile": None}
    profile = Path(profile or xhs_profile_dir())
    profile.mkdir(parents=True, exist_ok=True)
    name, exe = find_browser("edge")
    args = launcher.build_args(port=port, user_data_dir=profile, url=start_url)
    proc = subprocess.Popen([str(exe), *args],
                            creationflags=(0x00000008 | 0x00000200) if os.name == "nt" else 0,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, close_fds=True)
    if not launcher.wait_for_port(port, timeout=45):
        raise RuntimeError(f"Edge 起来了（pid {proc.pid}）但调试端口 {port} 没开")
    return {"reused": False, "pid": proc.pid, "browser": name, "exe": str(exe),
            "port": port, "profile": str(profile), "args": args}


def open_session(port: int = PORT) -> CdpSession:
    return CdpSession(port=port, timeout=45).open(create=True)


def eval_json(session: CdpSession, js: str) -> dict:
    raw = session.eval(js)
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


def wall_kind(info: dict) -> str | None:
    """'blocked' for risk control, 'login' for a logged-out wall, else None."""
    text = f"{info.get('title', '')} {info.get('body_text', '')} {info.get('page_text', '')}"
    if any(m in text for m in BLOCK_MARKERS):
        return "blocked"
    if info.get("login_wall") or any(m in text for m in LOGIN_MARKERS):
        return "login"
    return None


def save_page(session: CdpSession, run: Path, tag: str, screenshot: bool = True) -> dict:
    """Keep byte-level evidence next to the parsed rows so any conclusion is re-checkable."""
    (run / "pages").mkdir(parents=True, exist_ok=True)
    out: dict = {}
    try:
        html = session.content()
        name = f"{tag}.html"
        (run / "pages" / name).write_text(html, encoding="utf-8")
        out["html_path"] = f"pages/{name}"
        out["sha256"] = hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]
    except Exception as exc:  # noqa: BLE001 - evidence must never break the crawl
        out["html_error"] = str(exc)
    if screenshot:
        try:
            png = f"{tag}.png"
            (run / "pages" / png).write_bytes(session.screenshot())
            out["png_path"] = f"pages/{png}"
        except Exception as exc:  # noqa: BLE001
            out["png_error"] = str(exc)
    return out


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
