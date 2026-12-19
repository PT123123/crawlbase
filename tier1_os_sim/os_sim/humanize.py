"""人类化行为生成器。

这一档存在的唯一理由是「像人」。所以所有数值都不能是固定值：

- 鼠标不能走直线，得是带过冲和微修正的贝塞尔曲线，且速度服从 Fitts 定律；
- 点击落点不能是元素正中心，得是中心附近的高斯散布；
- 打字不能等间隔，得快慢不均、词间停顿、偶尔的手误与回删；
- 滚动不能一次到位，得是几段带停顿的惯性滚动。

随机源可注入 seed，方便复现问题。
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass


# --------------------------------------------------------------------------- #
# 鼠标
# --------------------------------------------------------------------------- #

def _cubic_bezier(p0, p1, p2, p3, t: float):
    u = 1 - t
    x = u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0]
    y = u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]
    return x, y


def _ease_in_out(t: float) -> float:
    """先加速后减速 —— 真人手部运动的速度剖面，不是匀速。"""
    return 0.5 * (1 - math.cos(math.pi * t))


def fitts_duration(distance: float, target_size: float = 24.0, *, rng: random.Random | None = None) -> float:
    """Fitts 定律估算移动耗时（秒）。params 取自公开的人机交互实验值并加了随机扰动。"""
    rng = rng or random
    d = max(1.0, float(distance))
    w = max(4.0, float(target_size))
    idx = math.log2(2 * d / w)  # index of difficulty
    t = 0.10 + 0.115 * max(0.0, idx)  # a + b * ID
    return max(0.05, t * rng.uniform(0.78, 1.28))


def human_path(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    target_size: float = 24.0,
    rng: random.Random | None = None,
    overshoot_prob: float = 0.55,
    max_points: int = 160,
) -> list[tuple[float, float, float]]:
    """生成 (x, y, 该点到点的建议停留时长) 轨迹。

    关键拟人点：
    1. 控制点随机偏移 -> 路径是弧线而非直线；
    2. 速度服从 Fitts 定律 -> 远距离更慢、慢启动慢收尾；
    3. 概率性过冲后回拉 -> 真人「冲过头再修正」的典型特征。
    """
    rng = rng or random
    x0, y0 = start
    x1, y1 = end
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        # 原地微调：真人也会有几像素的抖动
        return [(x1 + rng.uniform(-0.6, 0.6), y1 + rng.uniform(-0.6, 0.6), rng.uniform(0.004, 0.012))]

    # 控制点：沿路径法线方向做比例偏移
    nx, ny = (-dy / dist, dx / dist) if dist else (0.0, 1.0)
    bow = rng.uniform(0.04, 0.16) * dist
    c1 = (x0 + dx * 0.30 + nx * bow * rng.uniform(0.3, 1.0),
          y0 + dy * 0.30 + ny * bow * rng.uniform(0.3, 1.0))
    c2 = (x0 + dx * 0.72 + nx * bow * rng.uniform(-1.0, -0.2),
          y0 + dy * 0.72 + ny * bow * rng.uniform(-1.0, -0.2))

    duration = fitts_duration(dist, target_size, rng=rng)
    steps = int(max(8, min(max_points, dist / 3.2 + rng.uniform(4, 12))))

    points: list[tuple[float, float, float]] = []
    for i in range(1, steps + 1):
        raw_t = i / steps
        t = _ease_in_out(raw_t)
        px, py = _cubic_bezier((x0, y0), c1, c2, (x1, y1), t)
        # 手抖：与速度相关的微噪声，越接近终点越小
        amp = 1.6 * (1 - raw_t) ** 1.5 + 0.25
        px += rng.gauss(0, amp * 0.5)
        py += rng.gauss(0, amp * 0.5)
        points.append((px, py, duration / steps))

    # 过冲 + 回拉
    if rng.random() < overshoot_prob and dist > 60:
        ox = x1 + (dx / dist) * rng.uniform(6, 22)
        oy = y1 + (dy / dist) * rng.uniform(6, 22)
        points.append((ox, oy, rng.uniform(0.010, 0.030)))
        back = int(rng.uniform(3, 7))
        for i in range(1, back + 1):
            t = _ease_in_out(i / back)
            points.append((ox + (x1 - ox) * t, oy + (y1 - oy) * t, rng.uniform(0.008, 0.020)))

    # 终点微修正
    for _ in range(rng.randint(1, 3)):
        points.append((x1 + rng.gauss(0, 0.9), y1 + rng.gauss(0, 0.9), rng.uniform(0.004, 0.014)))
    points[-1] = (x1, y1, points[-1][2])
    return points


def click_point(center: tuple[float, float], size: float, *, rng: random.Random | None = None) -> tuple[float, float]:
    """真人不会精确点中心：在元素内做截断高斯散布（偏向中心但可能落在边缘）。"""
    rng = rng or random
    cx, cy = center
    sigma = max(1.0, size / 6.0)
    for _ in range(8):
        px = cx + rng.gauss(0, sigma)
        py = cy + rng.gauss(0, sigma)
        if abs(px - cx) <= size / 2 and abs(py - cy) <= size / 2:
            return px, py
    return cx, cy


# --------------------------------------------------------------------------- #
# 键盘
# --------------------------------------------------------------------------- #

@dataclass
class TypingProfile:
    """打字节奏画像。默认值取自普通人的英文/中文混输节奏。"""

    wpm: float = 62.0  # 词/分钟（英文基准）
    jitter: float = 0.42  # 单键时长的相对抖动比例
    long_pause_prob: float = 0.035  # 出现明显停顿（思考/换气）的概率
    long_pause_range: tuple = (0.22, 0.75)
    word_pause_range: tuple = (0.04, 0.16)  # 词间停顿
    typo_prob: float = 0.012  # 手误概率（打错后回删）


_PER_CHAR = None  # 30 秒后由 profile 计算


def char_delay(profile: TypingProfile, ch: str, *, rng: random.Random | None = None) -> float:
    """单个字符的键间隔。"""
    rng = rng or random
    base = 60.0 / (profile.wpm * 5.0)  # 平均每字符秒数
    d = base * rng.uniform(1 - profile.jitter, 1 + profile.jitter)
    if ch in " \t":
        d *= rng.uniform(1.1, 1.9)
    elif ch in ".,;:!?。，；：！？\n":
        d *= rng.uniform(1.2, 2.2)
    elif ch.isupper() or ch in "~!@#$%^&*()_+{}|:\"<>?":
        d *= rng.uniform(1.15, 1.8)  # Shift 组合键更慢
    if ch == "\n":
        d = rng.uniform(0.06, 0.22)
    if rng.random() < profile.long_pause_prob:
        d += rng.uniform(*profile.long_pause_range)
    return max(0.012, d)


def should_typo(profile: TypingProfile, rng: random.Random | None = None) -> bool:
    rng = rng or random
    return rng.random() < profile.typo_prob


def typo_neighbor(ch: str, rng: random.Random | None = None) -> str:
    """给出一个「手滑」字符：邻近键。"""
    rng = rng or random
    rows = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
    low = ch.lower()
    for row in rows:
        if low in row:
            i = row.index(low)
            cand = [row[j] for j in (i - 1, i + 1) if 0 <= j < len(row)]
            if cand:
                out = rng.choice(cand)
                return out.upper() if ch.isupper() else out
    return rng.choice("abcdefghijklmnopqrstuvwxyz")


# --------------------------------------------------------------------------- #
# 通用停顿
# --------------------------------------------------------------------------- #

def reaction_delay(*, rng: random.Random | None = None, fast: bool = False) -> float:
    """看到东西之后的反应时间。人类视觉反应下限约 150~250ms。"""
    rng = rng or random
    if fast:
        return rng.uniform(0.10, 0.28)
    return rng.uniform(0.22, 0.85)


def scroll_steps(total_delta: int, *, rng: random.Random | None = None) -> list[tuple[int, float]]:
    """把一次滚动拆成几段带停顿的惯性滚动。返回 [(delta, 段间停顿)]。"""
    rng = rng or random
    if total_delta == 0:
        return []
    sign = 1 if total_delta > 0 else -1
    remaining = abs(total_delta)
    out: list[tuple[int, float]] = []
    n = rng.randint(2, 4)
    for i in range(n):
        take = remaining if i == n - 1 else max(1, int(remaining * rng.uniform(0.25, 0.5)))
        take = min(take, remaining)
        remaining -= take
        out.append((sign * take, rng.uniform(0.03, 0.10) if i < n - 1 else 0.0))
        if remaining <= 0:
            break
    return out


def new_rng(seed: int | None = None) -> random.Random:
    return random.Random(seed) if seed is not None else random.Random()


def sleep(duration: float) -> None:
    if duration > 0:
        time.sleep(duration)
