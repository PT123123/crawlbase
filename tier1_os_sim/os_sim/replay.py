"""录制 / 回放。

适用场景：某个站点的操作路径很固定、又必须走真人环境时，
让人手动走一遍，把事件序列存下来，之后按原节奏（可加速）回放。

录制内容：
- 鼠标移动（可降采样，避免轨迹文件过大）
- 鼠标按下/抬起（含按键、坐标）
- 滚轮
- 键盘按下/抬起（记录虚拟键码，不记录实际文本 —— 避免明文收集你的密码）

安全提示：键盘只记 vk 码与时间，`--param record_text=true` 才会额外用键盘布局反推字符。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from . import humanize, win_input
from .backend import BaseBackend


class Recorder:
    def __init__(self, *, capture_moves: bool = True, move_min_interval_ms: int = 12,
                 record_text: bool = False, rng=None):
        self.capture_moves = capture_moves
        self.move_min_interval_ms = move_min_interval_ms
        self.record_text = record_text
        self.rng = rng or humanize.new_rng()
        self.events: list[dict[str, Any]] = []
        self._t0: float | None = None
        self._last_move_ms = -1e9
        self._unmapped: list[Any] = []
        self._listeners: list[Any] = []
        self.stopped = False

    # ---------------- 录制 ----------------
    def _t_ms(self) -> int:
        if self._t0 is None:
            self._t0 = time.monotonic()
        return int((time.monotonic() - self._t0) * 1000)

    def _add(self, kind: str, **fields: Any) -> None:
        self.events.append({"t": self._t_ms(), "kind": kind, **fields})

    def start(self) -> None:
        try:
            from pynput import keyboard, mouse  # type: ignore
        except ImportError as exc:
            from common.errors import dep_error

            raise dep_error("pynput", tier="tier1", install="pip install pynput") from exc

        self._t0 = time.monotonic()

        def on_move(x, y):
            now = self._t_ms()
            if not self.capture_moves or now - self._last_move_ms < self.move_min_interval_ms:
                return
            self._last_move_ms = now
            self._add("move", x=int(x), y=int(y))

        def on_click(x, y, button, pressed):
            name = getattr(button, "name", str(button))
            self._add("down" if pressed else "up", x=int(x), y=int(y), button=name)

        def on_scroll(x, y, dx, dy):
            self._add("scroll", x=int(x), y=int(y), dx=int(dx), dy=int(dy))

        def on_press(key):
            vk = getattr(key, "vk", None)
            self._add("keydown", vk=vk, char=self._char_of(key) if self.record_text else None)

        def on_release(key):
            vk = getattr(key, "vk", None)
            self._add("keyup", vk=vk, char=self._char_of(key) if self.record_text else None)

        ml = mouse.Listener(on_move=on_move, on_click=on_click, on_scroll=on_scroll)
        kl = keyboard.Listener(on_press=on_press, on_release=on_release)
        ml.daemon = True
        kl.daemon = True
        ml.start()
        kl.start()
        self._listeners = [ml, kl]

    def _char_of(self, key) -> str | None:
        ch = getattr(key, "char", None)
        return ch if isinstance(ch, str) else None

    def stop(self) -> list[dict[str, Any]]:
        for lst in self._listeners:
            try:
                lst.stop()
            except Exception:
                pass
        self._listeners = []
        self.stopped = True
        return self.events

    # ---------------- 序列化 ----------------
    def stats(self) -> dict:
        counts: dict[str, int] = {}
        for e in self.events:
            counts[e["kind"]] = counts.get(e["kind"], 0) + 1
        return {
            "events": len(self.events),
            "by_kind": counts,
            "duration_ms": self.events[-1]["t"] if self.events else 0,
        }


def record(duration_s: float, *, out_path: Path | None = None, **kw: Any) -> tuple[list[dict], dict]:
    """阻塞录制 duration_s 秒（提前按 F12 可中断）。"""
    rec = Recorder(**kw)
    rec.start()
    deadline = time.monotonic() + max(0.2, duration_s)
    try:
        while time.monotonic() < deadline:
            if win_input.abort_requested():
                break
            time.sleep(0.05)
    finally:
        events = rec.stop()
    if out_path:
        save_trace(events, out_path)
    return events, rec.stats()


def save_trace(events: list[dict], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"protocol": "crawlbase/trace/1", "events": events},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_trace(path: Path) -> list[dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return list(raw.get("events") or [])
    if isinstance(raw, list):
        return raw
    raise ValueError("trace 文件格式不对：应为 {events:[...]} 或事件数组")


def replay(
    events: list[dict],
    backend: BaseBackend,
    *,
    speed: float = 1.0,
    max_gap_ms: int = 2500,
    jitter_ms: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict:
    """按原时间线回放。speed>1 加速；超长停顿会被压到 max_gap_ms（避免把「人离开电脑」也等出来）。"""
    if speed <= 0:
        raise ValueError("speed 必须 > 0")
    t_prev = 0
    sent = 0
    t0 = time.monotonic()
    for i, e in enumerate(events):
        gap_ms = min(int(e.get("t", 0)) - t_prev, max_gap_ms)
        t_prev = int(e.get("t", 0))
        if gap_ms > 0:
            jitter = backend.rng.uniform(0, jitter_ms) / 1000.0
            time.sleep((gap_ms / 1000.0 + jitter) / speed)
        kind = e.get("kind")
        try:
            if kind == "move":
                backend.raw_move(e["x"], e["y"])
            elif kind == "down":
                backend.raw_move(e["x"], e["y"])
                backend.mouse_down(e.get("button", "left"))
            elif kind == "up":
                backend.raw_move(e["x"], e["y"])
                backend.mouse_up(e.get("button", "left"))
            elif kind == "scroll":
                backend.raw_move(e["x"], e["y"])
                backend.scroll(int(e.get("dy", 0)), horizontal=False)
                if e.get("dx"):
                    backend.scroll(int(e["dx"]), horizontal=True)
            elif kind == "keydown":
                if e.get("vk") is not None:
                    backend.key_down(int(e["vk"]))
            elif kind == "keyup":
                if e.get("vk") is not None:
                    backend.key_up(int(e["vk"]))
        except KeyboardInterrupt:
            raise
        sent += 1
        if on_progress and (i % 200 == 0):
            on_progress(i, len(events))
    return {"events": len(events), "sent": sent, "speed": speed,
            "seconds": round(time.monotonic() - t0, 3)}
