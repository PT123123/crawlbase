"""输入后端：把「人类化轨迹」和「底层发送」接起来。

默认后端 `native` —— 走 win_input（ctypes SendInput），这是本档要求「真 OS 事件」的底线。
备选后端 `pyautogui` —— 跨平台、装了就能用，但在 Windows 上会丢掉部分轨迹精度。
"""

from __future__ import annotations

import random
import time
from typing import Any, Iterable

from . import humanize, win_input
from .humanize import TypingProfile

_ABORT_CHECK_EVERY = 6  # 每发送这么多个轨迹点检查一次急停键


class BaseBackend:
    name = "base"

    def __init__(self, *, rng: random.Random | None = None, target_size: float = 24.0,
                 abort_check: bool = True):
        self.rng = rng or humanize.new_rng()
        self.target_size = float(target_size)
        self.abort_check = abort_check
        self._tick = 0

    # ---- 基础能力（子类实现） ----
    def position(self) -> tuple[int, int]:
        raise NotImplementedError

    def raw_move(self, x: float, y: float) -> None:
        raise NotImplementedError

    def mouse_down(self, button: str = "left") -> None:
        raise NotImplementedError

    def mouse_up(self, button: str = "left") -> None:
        raise NotImplementedError

    def scroll(self, delta: int, *, horizontal: bool = False) -> None:
        raise NotImplementedError

    def key_down(self, vk: int) -> None:
        raise NotImplementedError

    def key_up(self, vk: int) -> None:
        raise NotImplementedError

    def type_char(self, ch: str) -> None:
        raise NotImplementedError

    # ---- 拟人化组合 ----
    def _guard(self) -> None:
        self._tick += 1
        if self.abort_check and self._tick % _ABORT_CHECK_EVERY == 0 and win_input.abort_requested():
            raise KeyboardInterrupt(
                f"检测到急停键（VK={hex(win_input.VK_ABORT)}，默认 F12）被按下，已中止序列"
            )

    def move_human(self, x: float, y: float, *, duration_scale: float = 1.0,
                   overshoot_prob: float | None = None) -> dict:
        """沿人类化轨迹移动到 (x, y)，返回本次的实际用时信息。"""
        sx, sy = self.position()
        kwargs: dict[str, Any] = {"target_size": self.target_size, "rng": self.rng}
        if overshoot_prob is not None:
            kwargs["overshoot_prob"] = overshoot_prob
        path = humanize.human_path((sx, sy), (float(x), float(y)), **kwargs)
        t0 = time.monotonic()
        for px, py, dwell in path:
            self._guard()
            self.raw_move(px, py)
            humanize.sleep(dwell * duration_scale)
        return {
            "from": [sx, sy], "to": [float(x), float(y)],
            "points": len(path), "seconds": round(time.monotonic() - t0, 3),
        }

    def click(self, x: float | None = None, y: float | None = None, *, button: str = "left",
              clicks: int = 1, element_size: float | None = None,
              double_click_gap: tuple[float, float] = (0.045, 0.11)) -> dict:
        """移动到落点并点击。落点会在目标元素内做高斯散布，不点正中。"""
        moved = None
        if x is not None and y is not None:
            size = element_size if element_size is not None else self.target_size
            cx, cy = humanize.click_point((float(x), float(y)), size, rng=self.rng)
            moved = self.move_human(cx, cy)
            x, y = cx, cy
        humanize.sleep(humanize.reaction_delay(rng=self.rng, fast=True))

        for i in range(max(1, clicks)):
            self._guard()
            self.mouse_down(button)
            hold = self.rng.uniform(0.045, 0.145)  # 真人按键有 45~145ms 的按压时长
            humanize.sleep(hold)
            self.mouse_up(button)
            if i < clicks - 1:
                humanize.sleep(self.rng.uniform(*double_click_gap))
        pos = self.position()
        return {"at": [pos[0], pos[1]], "button": button, "clicks": clicks, "move": moved}

    def drag(self, x1: float, y1: float, x2: float, y2: float, *, button: str = "left",
             settle: float | None = None) -> dict:
        """按住 -> 移动 -> 释放。真人拖拽会在起点先「稳住」一下再动。"""
        self.move_human(x1, y1)
        humanize.sleep(self.rng.uniform(0.05, 0.18))
        self.mouse_down(button)
        humanize.sleep(self.rng.uniform(0.04, 0.12))
        # 中途偶尔停顿（真人拖拽不是匀速平移）
        sx, sy = self.position()
        path = humanize.human_path((sx, sy), (float(x2), float(y2)), target_size=8, rng=self.rng)
        for i, (px, py, dwell) in enumerate(path):
            self._guard()
            self.raw_move(px, py)
            humanize.sleep(dwell * (1.6 if i < len(path) / 4 else 1.0))
            if self.rng.random() < 0.03:
                humanize.sleep(self.rng.uniform(0.04, 0.16))
        humanize.sleep(settle if settle is not None else self.rng.uniform(0.05, 0.2))
        self.mouse_up(button)
        return {"from": [x1, y1], "to": [x2, y2], "button": button}

    def scroll_human(self, delta: int, *, horizontal: bool = False) -> dict:
        segs = humanize.scroll_steps(delta, rng=self.rng)
        for d, pause in segs:
            self._guard()
            self.scroll(d, horizontal=horizontal)
            humanize.sleep(pause)
        return {"delta": delta, "segments": [d for d, _ in segs], "horizontal": horizontal}

    def type_text(self, text: str, *, profile: TypingProfile | None = None,
                  typo_prob: float | None = None, wpm: float | None = None) -> dict:
        """按人类节奏输入文本。可选地制造手误并回删（默认按 profile 概率）。"""
        prof = profile or TypingProfile()
        if wpm:
            prof = TypingProfile(**{**prof.__dict__, "wpm": wpm})
        if typo_prob is not None:
            prof = TypingProfile(**{**prof.__dict__, "typo_prob": typo_prob})

        typed = 0
        typos = 0
        t0 = time.monotonic()
        for ch in text:
            self._guard()
            if ch == "\n":
                self.key_press(win_input.VK["enter"], hold=self.rng.uniform(0.03, 0.09))
                typed += 1
                humanize.sleep(humanize.char_delay(prof, ch, rng=self.rng))
                continue
            if humanize.should_typo(prof, self.rng) and ch.isalpha():
                wrong = humanize.typo_neighbor(ch, self.rng)
                self.type_char(wrong)
                typos += 1
                humanize.sleep(self.rng.uniform(0.06, 0.24))
                self.key_press(win_input.VK["backspace"], hold=self.rng.uniform(0.02, 0.06))
                humanize.sleep(self.rng.uniform(0.05, 0.2))
            self.type_char(ch)
            typed += 1
            humanize.sleep(humanize.char_delay(prof, ch, rng=self.rng))
        return {
            "chars": typed, "typos_injected": typos,
            "seconds": round(time.monotonic() - t0, 3),
            "effective_wpm": round(typed / 5.0 / max(1e-6, (time.monotonic() - t0) / 60.0), 1),
        }

    def key_press(self, vk: int, *, hold: float | None = None) -> None:
        self._guard()
        self.key_down(vk)
        humanize.sleep(hold if hold is not None else self.rng.uniform(0.025, 0.075))
        self.key_up(vk)

    def key_combo(self, keys: Iterable[str], *, hold: float | None = None) -> dict:
        """按组合键，如 ['ctrl','shift','i']。按住修饰键的时长也做随机化。"""
        vks = [win_input.resolve_key(k) for k in keys]
        for vk in vks[:-1]:
            self.key_down(vk)
            humanize.sleep(self.rng.uniform(0.018, 0.06))
        humanize.sleep(self.rng.uniform(0.01, 0.05))
        self.key_press(vks[-1], hold=hold)
        for vk in reversed(vks[:-1]):
            humanize.sleep(self.rng.uniform(0.015, 0.05))
            self.key_up(vk)
        return {"combo": list(keys)}

    def screen_size(self) -> dict:
        return win_input.screen_bounds("virtual")


class NativeBackend(BaseBackend):
    """Windows：ctypes SendInput。默认后端。"""

    name = "native-sendinput"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        win_input._require_windows()

    def position(self) -> tuple[int, int]:
        return win_input.get_cursor_pos()

    def raw_move(self, x: float, y: float) -> None:
        win_input.move_to(x, y)

    def mouse_down(self, button: str = "left") -> None:
        win_input.mouse_down(button)

    def mouse_up(self, button: str = "left") -> None:
        win_input.mouse_up(button)

    def scroll(self, delta: int, *, horizontal: bool = False) -> None:
        win_input.scroll(delta, horizontal=horizontal)

    def key_down(self, vk: int) -> None:
        win_input.key_down_vk(vk)

    def key_up(self, vk: int) -> None:
        win_input.key_up_vk(vk)

    def type_char(self, ch: str) -> None:
        win_input.type_char(ch)


class PyAutoGUIBackend(BaseBackend):
    """跨平台备选：pyautogui 负责发送，轨迹仍由 humanize 生成。"""

    name = "pyautogui"

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        try:
            import pyautogui  # type: ignore
        except ImportError as exc:
            from common.errors import dep_error

            raise dep_error("pyautogui", tier="tier1", install="pip install pyautogui") from exc
        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0
        self._pg = pyautogui
        self._size = self._pg.size()

    def position(self) -> tuple[int, int]:
        p = self._pg.position()
        return int(p[0]), int(p[1])

    def raw_move(self, x: float, y: float) -> None:
        self._pg.moveTo(int(x), int(y), _pause=False)

    def mouse_down(self, button: str = "left") -> None:
        self._pg.mouseDown(button=button, _pause=False)

    def mouse_up(self, button: str = "left") -> None:
        self._pg.mouseUp(button=button, _pause=False)

    def scroll(self, delta: int, *, horizontal: bool = False) -> None:
        if horizontal:
            self._pg.hscroll(delta, _pause=False)
        else:
            self._pg.scroll(delta, _pause=False)

    def key_down(self, vk: int) -> None:
        self._pg.keyDown(self._vk_to_name(vk), _pause=False)

    def key_up(self, vk: int) -> None:
        self._pg.keyUp(self._vk_to_name(vk), _pause=False)

    def type_char(self, ch: str) -> None:
        self._pg.write(ch, _pause=False)

    def _vk_to_name(self, vk: int) -> str:
        for name, code in win_input.VK.items():
            if code == vk:
                return name
        return chr(vk).lower()

    def screen_size(self) -> dict:
        return {"left": 0, "top": 0, "width": int(self._size[0]), "height": int(self._size[1])}


def make_backend(kind: str | None = None, **kw: Any) -> BaseBackend:
    """后端工厂。kind: native | pyautogui | auto"""
    want = (kind or "auto").lower()
    if want in ("auto", "native", "sendinput"):
        if win_input.IS_WINDOWS:
            return NativeBackend(**kw)
        if want != "auto":
            from common.errors import CrawlError

            raise CrawlError("native 后端仅支持 Windows；请用 --param backend=pyautogui", code="UNSUPPORTED_PARAM")
        return PyAutoGUIBackend(**kw)
    if want == "pyautogui":
        return PyAutoGUIBackend(**kw)
    from common.errors import BadRequest

    raise BadRequest(f"未知后端 {kind!r}", hint="可选：native | pyautogui | auto")
