"""保号中枢：限速、每日配额、被拦熔断、登录态标记、运行互斥。

所有判定只读/写本地状态文件（harvest/state/<feed>.json），
不产生任何网络请求 —— 因此这层的逻辑可以完全离线测试。
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

STATE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")

#: 今天（本地时区）的 0 点时间戳
def day_start(now: float | None = None) -> float:
    local = time.localtime(now or time.time())
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0,
                        local.tm_wday, 0, local.tm_isdst))


@dataclass
class Limits:
    """单 feed 的保守默认值 —— 宁可少采，不要封号。"""

    min_run_interval_s: float = 4 * 3600      # 同一 feed 两次成功采集的最小间隔
    daily_cap: int = 4                        # 每天最多采集次数（成功+失败都算）
    max_items_per_run: int = 20               # 单次最多解析多少条新内容
    keep_items: int = 50                      # 状态/RSS 里最多保留多少条
    cooldown_after_block_s: float = 6 * 3600  # 疑似被拦后的冷却时长
    max_blocks_per_day: int = 2               # 一天内被拦达到该次数 → 停机，等人工 reset
    step_delay_s: tuple[float, float] = (3.0, 8.0)   # 平台步骤之间的「人类节奏」停顿

    @classmethod
    def from_dict(cls, d: dict | None) -> "Limits":
        d = d or {}
        base = cls()
        out = {}
        for k, v in d.items():
            if not hasattr(base, k):
                raise ValueError(f"未知的 limits 字段：{k!r}")
            if k == "step_delay_s":
                v = (float(v[0]), float(v[1]))
            out[k] = v
        return cls(**out)


@dataclass
class FeedState:
    feed_id: str
    runs: list[float] = field(default_factory=list)          # 采集启动时间戳（48h 内）
    last_run_at: float | None = None
    last_success_at: float | None = None
    last_status: str = "never"        # never|ok|needs_login|blocked|error|suspended
    last_error: str | None = None
    blocks: list[float] = field(default_factory=list)        # 被拦时间戳（48h 内）
    cooling_until: float | None = None
    needs_login: bool = False
    login_checked_at: float | None = None
    items: dict[str, dict] = field(default_factory=dict)     # guid -> {first_seen, item}
    total_new_ever: int = 0

    # ---- 判定 ----

    def runs_today(self, now: float) -> int:
        start = day_start(now)
        return sum(1 for t in self.runs if t >= start)

    def blocks_today(self, now: float) -> int:
        start = day_start(now)
        return sum(1 for t in self.blocks if t >= start)

    def is_suspended(self, now: float, max_blocks_per_day: int) -> bool:
        """当日被拦次数打满 → 停机，必须人工 `reset` 才会再跑。"""
        return self.blocks_today(now) >= max_blocks_per_day

    def is_cooling(self, now: float) -> bool:
        return bool(self.cooling_until and now < self.cooling_until)


class Safety:
    """给定 Limits + FeedState，回答「现在能不能跑」并记录每次运行结果。"""

    def __init__(self, limits: Limits, state_dir: Path):
        self.limits = limits
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    # ---- 状态持久化 ----

    def _path(self, feed_id: str) -> Path:
        safe = STATE_FILENAME_RE.sub("_", feed_id)
        return self.state_dir / f"{safe}.json"

    def load(self, feed_id: str) -> FeedState:
        p = self._path(feed_id)
        if not p.is_file():
            return FeedState(feed_id=feed_id)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return FeedState(feed_id=feed_id)   # 状态文件坏了按新建处理，别把采集卡死
        raw.pop("feed_id", None)
        return FeedState(feed_id=feed_id, **{k: v for k, v in raw.items() if k in FeedState.__dataclass_fields__})

    def save(self, st: FeedState) -> None:
        cutoff = time.time() - 48 * 3600
        st.runs = [t for t in st.runs if t >= cutoff]
        st.blocks = [t for t in st.blocks if t >= cutoff]
        d = st.__dict__.copy()
        d.pop("feed_id")
        tmp = self._path(st.feed_id).with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self._path(st.feed_id))

    # ---- 调度判定 ----

    def should_run(self, st: FeedState, *, now: float | None = None,
                   enabled: bool = True, force: bool = False) -> tuple[bool, str]:
        """返回 (是否该跑, 原因)。force 只豁免限速/冷却，不豁免停机与登录缺失。"""
        now = now or time.time()
        if not enabled:
            return False, "disabled"
        if st.is_suspended(now, self.limits.max_blocks_per_day):
            return False, "suspended: 当日被拦次数达上限，需 `python -m harvest reset` 人工确认"
        if st.needs_login:
            return False, "needs_login: 缺少登录 cookie，先跑 `python -m harvest login`"
        if st.is_cooling(now) and not force:
            wait = int((st.cooling_until - now) / 60)
            return False, f"cooling: 疑似被拦，还需冷却约 {wait} 分钟"
        if force:
            return True, "forced"
        if st.runs_today(now) >= self.limits.daily_cap:
            return False, f"daily_cap: 今日已跑 {st.runs_today(now)} 次"
        if st.last_success_at and now - st.last_success_at < self.limits.min_run_interval_s:
            wait = int((self.limits.min_run_interval_s - (now - st.last_success_at)) / 60)
            return False, f"interval: 距上次成功不足，还差约 {wait} 分钟"
        return True, "due"

    # ---- 运行记录 ----

    def record_run_start(self, st: FeedState, now: float | None = None) -> None:
        now = now or time.time()
        st.runs.append(now)
        st.last_run_at = now
        self.save(st)

    def record_success(self, st: FeedState, new_items: int, now: float | None = None) -> None:
        now = now or time.time()
        st.last_success_at = now
        st.last_status = "ok"
        st.last_error = None
        st.needs_login = False
        st.cooling_until = None
        st.total_new_ever += new_items
        self.save(st)

    def record_login(self, st: FeedState, logged_in: bool, now: float | None = None) -> None:
        now = now or time.time()
        st.needs_login = not logged_in
        st.login_checked_at = now
        if logged_in and st.last_status in ("never", "needs_login"):
            st.last_status = "ok"
        self.save(st)

    def record_block(self, st: FeedState, now: float | None = None) -> str:
        """疑似被拦：进冷却；当日次数打满则停机。返回给 UI 的状态字。"""
        now = now or time.time()
        st.blocks.append(now)
        st.last_status = "blocked"
        st.cooling_until = now + self.limits.cooldown_after_block_s
        if st.blocks_today(now) >= self.limits.max_blocks_per_day:
            st.cooling_until = None     # 停机不走冷却倒计时，必须人工 reset
        self.save(st)
        return st.last_status

    def record_error(self, st: FeedState, message: str) -> None:
        st.last_status = "error"
        st.last_error = message[:500]
        self.save(st)

    def reset_block(self, st: FeedState) -> None:
        st.blocks.clear()
        st.cooling_until = None
        if st.last_status in ("blocked", "suspended"):
            st.last_status = "ok"
        st.last_error = None
        self.save(st)

    # ---- 合并条目 ----

    def merge_items(self, st: FeedState, new_items: list) -> int:
        """把本次抓到的条目并入状态，返回「新增」条数。老条目保留（RSS 才有历史）。"""
        now = time.time()
        added = 0
        for it in new_items:
            if it.guid in st.items:
                cur = st.items[it.guid]
                cur["item"] = it.to_dict()      # 内容可能被编辑过，刷新正文
            else:
                st.items[it.guid] = {"first_seen": now, "item": it.to_dict()}
                added += 1
        # 超出保留上限时按发布时间丢最老的
        if len(st.items) > self.limits.keep_items:
            ranked = sorted(st.items.items(),
                            key=lambda kv: (kv[1]["item"].get("published_at") or 0),
                            reverse=True)
            st.items = dict(ranked[: self.limits.keep_items])
        return added

    def items_sorted(self, st: FeedState) -> list:
        from .models import FeedItem
        ranked = sorted(st.items.values(),
                        key=lambda v: (v["item"].get("published_at") or v["first_seen"]),
                        reverse=True)
        return [FeedItem.from_dict(v["item"]) for v in ranked]

    # ---- 进程互斥 ----

    def acquire_run_lock(self, *, stale_after_s: float = 2 * 3600) -> Path | None:
        """O_EXCL 抢锁；锁文件超过 stale_after_s 视为残留，直接接管。"""
        lock = self.state_dir / ".run.lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return lock
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                age = 0
            if age > stale_after_s:
                lock.unlink(missing_ok=True)
                return self.acquire_run_lock(stale_after_s=stale_after_s)
            return None

    def release_run_lock(self, lock: Path | None) -> None:
        if lock:
            lock.unlink(missing_ok=True)


def human_sleep(lo: float | None = None, hi: float | None = None,
                default: tuple[float, float] = (3.0, 8.0)) -> float:
    """人类节奏停顿：区间内随机。返回实际睡了的秒数（方便日志）。"""
    lo = default[0] if lo is None else lo
    hi = default[1] if hi is None else hi
    seconds = random.uniform(min(lo, hi), max(lo, hi))
    time.sleep(seconds)
    return seconds
