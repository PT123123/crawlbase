"""安全中枢测试：限速、每日配额、冷却、停机、熔断、条目合并 —— 全离线。"""

from __future__ import annotations

import time

import pytest

from harvest.models import FeedItem
from harvest.safety import Limits, Safety, FeedState, day_start


NOW = time.time() - 3600.0   # 锚在真实时钟 1h 前：save() 会剪 48h 外的记录，别用远古固定值


def _safety(tmp_state, **limit_overrides) -> Safety:
    base = Limits(min_run_interval_s=3600, daily_cap=4,
                  cooldown_after_block_s=600, max_blocks_per_day=2)
    for k, v in limit_overrides.items():
        setattr(base, k, v)
    return Safety(base, tmp_state)


def test_first_run_is_due(tmp_state):
    s = _safety(tmp_state)
    due, reason = s.should_run(FeedState(feed_id="f"), now=NOW)
    assert due and reason == "due"


def test_daily_cap(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f", runs=[NOW - 100] * 4)
    due, reason = s.should_run(st, now=NOW)
    assert not due and "daily_cap" in reason


def test_min_interval_after_success(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f", last_success_at=NOW - 600)   # 10 分钟前成功
    due, reason = s.should_run(st, now=NOW)
    assert not due and "interval" in reason
    due, _ = s.should_run(st, now=NOW + 3601)
    assert due


def test_needs_login_blocks_even_force(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f", needs_login=True)
    due, reason = s.should_run(st, now=NOW, force=True)
    assert not due and "needs_login" in reason


def test_disabled_blocks(tmp_state):
    s = _safety(tmp_state)
    due, reason = s.should_run(FeedState(feed_id="f"), now=NOW, enabled=False)
    assert not due and reason == "disabled"


def test_cooling_after_block_and_reset(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f")
    s.record_run_start(st, now=NOW)
    s.record_block(st, now=NOW)
    assert st.last_status == "blocked"
    due, reason = s.should_run(st, now=NOW + 60)
    assert not due and "cooling" in reason
    due, _ = s.should_run(st, now=NOW + 601)      # 冷却 600s 后恢复
    assert due
    s.reset_block(st)
    due, _ = s.should_run(st, now=NOW + 10)
    assert due


def test_second_block_same_day_suspends(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f")
    s.record_block(st, now=NOW)
    s.record_block(st, now=NOW + 300)
    due, reason = s.should_run(st, now=NOW + 360, force=True)   # force 不豁免停机
    assert not due and "suspended" in reason
    s.reset_block(st)
    due, _ = s.should_run(st, now=NOW + 400)
    assert due


def test_force_bypasses_limits_but_not_login(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f", last_success_at=NOW - 10)
    due, reason = s.should_run(st, now=NOW, force=True)
    assert due and reason == "forced"


def test_state_roundtrip_and_48h_pruning(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f")
    s.record_run_start(st, now=NOW - 100 * 3600)   # 100 小时前
    s.record_run_start(st, now=NOW)
    s.record_success(st, new_items=1, now=NOW)
    reloaded = s.load("f")
    assert len(reloaded.runs) == 1                 # 48h 外的被剪掉
    assert reloaded.last_status == "ok"
    assert reloaded.total_new_ever == 1


def test_merge_items_counts_and_dedup(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="f")
    a = FeedItem(guid="g1", url="u1", title="t1", published_at=100)
    b = FeedItem(guid="g2", url="u2", title="t2", published_at=200)
    assert s.merge_items(st, [a, b]) == 2
    # 同 guid 再来（内容被编辑）→ 不算新增，但刷新正文
    a2 = FeedItem(guid="g1", url="u1", title="t1-改", published_at=100)
    assert s.merge_items(st, [a2]) == 0
    assert s.items_sorted(st)[0].guid == "g2"
    assert st.items["g1"]["item"]["title"] == "t1-改"


def test_merge_items_evicts_oldest_beyond_keep(tmp_state):
    s = _safety(tmp_state)
    s.limits.keep_items = 3
    st = FeedState(feed_id="f")
    for i in range(5):
        s.merge_items(st, [FeedItem(guid=f"g{i}", url="u", title=str(i),
                                    published_at=1000 + i)])
    assert len(st.items) == 3
    assert {g for g in st.items} == {"g2", "g3", "g4"}


def test_state_file_sanitizes_feed_id(tmp_state):
    s = _safety(tmp_state)
    st = FeedState(feed_id="bad/../id with spaces")
    s.record_run_start(st, now=NOW)
    assert s._path("bad/../id with spaces").is_file()


def test_day_start_is_midnight():
    ds = day_start(1_790_000_000.0)
    local = time.localtime(ds)
    assert (local.tm_hour, local.tm_min, local.tm_sec) == (0, 0, 0)
