"""限速与并发编排。

第五档最容易犯的错是「把所有请求 0 延迟并发打出去」——那样 TLS 指纹伪装得再真也会被行为分析干掉。
这里提供统一的 delay + jitter 策略，让调用方可以用一个参数把节奏调成「不那么整齐」。
"""

from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable


class Pacer:
    """线程安全的节流器：保证任意两次「取票」之间至少间隔 delay(+jitter)。"""

    def __init__(self, delay_s: float = 0.0, jitter_s: float = 0.0):
        self.delay = max(0.0, float(delay_s))
        self.jitter = max(0.0, float(jitter_s))
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self.delay <= 0 and self.jitter <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next_at:
                sleep_for = self._next_at - now
            else:
                sleep_for = 0.0
            gap = self.delay + (random.uniform(0, self.jitter) if self.jitter else 0.0)
            self._next_at = max(now, self._next_at) + gap
        if sleep_for > 0:
            time.sleep(sleep_for)


def pmap(
    fn: Callable[[Any], Any],
    items: Iterable[Any],
    *,
    concurrency: int = 4,
    pacer: Pacer | None = None,
    stop_on_error: bool = False,
) -> list[dict]:
    """保序并发映射，返回 [{index, ok, value|error}]。"""
    items = list(items)
    results: list[dict] = [{} for _ in items]
    if concurrency <= 1:
        for i, item in enumerate(items):
            if pacer:
                pacer.wait()
            try:
                results[i] = {"index": i, "ok": True, "value": fn(item)}
            except Exception as exc:  # noqa: BLE001
                results[i] = {"index": i, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
                if stop_on_error:
                    break
        return results

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = {}
        for i, item in enumerate(items):
            if pacer:
                pacer.wait()
            futures[pool.submit(fn, item)] = i
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = {"index": i, "ok": True, "value": fut.result()}
            except Exception as exc:  # noqa: BLE001
                results[i] = {"index": i, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return [r for r in results if r]
