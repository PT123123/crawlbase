"""请求耗时窗口统计：每个接口只保留最近 N 条样本，只观测，不改变请求行为。

打点为线程局部 + 全局环形缓冲；无请求上下文时（采集进程、测试直接调用）所有
打点都是空操作。窗口大小可用环境变量 XHS_PERF_WINDOW 覆盖（默认 100）。
"""
import os
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager

WINDOW = max(10, min(1000, int(os.environ.get('XHS_PERF_WINDOW') or 100)))
_lock = threading.Lock()
_totals = {}  # 接口标签 -> deque[(时间戳, 总耗时ms, 响应字节, 状态码)]
_steps = {}   # (接口标签, 步骤名) -> deque[(时间戳, 耗时ms)]
_state = threading.local()


def _ring(table, key):
    ring = table.get(key)
    if ring is None:
        ring = table[key] = deque(maxlen=WINDOW)
    return ring


def begin(label):
    # 每个请求开头都要调用（包括不入窗的接口传 None），避免连接复用时读到上一条请求的状态。
    _state.label = label
    _state.t0 = time.perf_counter()
    _state.spans = {}
    _state.bytes = 0


def set_bytes(size):
    if getattr(_state, 'label', None):
        _state.bytes = size


@contextmanager
def span(name):
    if not getattr(_state, 'label', None):
        yield
        return
    start = time.perf_counter()
    try:
        yield
    finally:
        _state.spans[name] = _state.spans.get(name, 0.0) + (time.perf_counter() - start) * 1000


def finish():
    label = getattr(_state, 'label', None)
    if not label:
        return
    total_ms = (time.perf_counter() - _state.t0) * 1000
    now = time.time()
    spans = _state.spans
    size, status = _state.bytes, getattr(_state, 'status', 0)
    with _lock:
        _ring(_totals, label).append((now, total_ms, size, status))
        for name, ms in spans.items():
            _ring(_steps, (label, name)).append((now, ms))
    _state.label = None


def set_status(status):
    if getattr(_state, 'label', None):
        _state.status = status


def _stats(samples, with_bytes=False):
    if not samples:
        return None
    n = len(samples)
    ms = sorted(s[1] for s in samples)

    def pct(q):
        return ms[min(n - 1, int(round(q * (n - 1))))]

    out = {'count': n, 'last_ms': round(samples[-1][1], 2), 'avg_ms': round(sum(ms) / n, 2),
           'p50_ms': round(pct(0.5), 2), 'p95_ms': round(pct(0.95), 2), 'max_ms': round(ms[-1], 2),
           'first_at': samples[0][0], 'last_at': samples[-1][0]}
    if with_bytes:
        out['bytes_last'] = samples[-1][2]
        out['bytes_avg'] = round(sum(s[2] for s in samples) / n)
        out['errors'] = sum(1 for s in samples if s[3] and s[3] >= 400)
    return out


def snapshot():
    with _lock:
        endpoints = {}
        for label, samples in _totals.items():
            entry = _stats(samples, with_bytes=True)
            steps = {name: _stats(ring) for (lab, name), ring in _steps.items() if lab == label}
            if steps:
                entry['steps'] = steps
            endpoints[label] = entry
    return {'window': WINDOW, 'generated_at': time.time(), 'endpoints': endpoints}


def series():
    # 画图用的原始样本序列：不做聚合，交给前端按需计算。
    with _lock:
        endpoints = {}
        for label, samples in _totals.items():
            steps = {name: [[s[0], round(s[1], 2)] for s in ring]
                     for (lab, name), ring in _steps.items() if lab == label}
            endpoints[label] = {'samples': [[s[0], round(s[1], 2)] for s in samples], 'steps': steps}
    return {'window': WINDOW, 'generated_at': time.time(), 'endpoints': endpoints}


def reset():
    with _lock:
        _totals.clear()
        _steps.clear()
