"""Runner 编排逻辑测试 —— BridgeClient 全程打桩，验证状态机与降级行为。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest.bridge_client import BridgeClient, BridgeError, BridgeReply
from harvest.config import load_config
from harvest.models import FeedItem, PlatformResult, LoginRequired, ChallengeDetected
from harvest.platforms.base import BasePlatform
from harvest.runner import Runner
from harvest.formats.rss import RssFormat


class FakeBridge(BridgeClient):
    """按脚本回放的假 bridge：不做任何子进程调用。"""

    def __init__(self, script: dict[str, object]):
        super().__init__()
        self.script = script
        self.calls: list[tuple[int, str, dict]] = []

    def call(self, tier, action, params=None, **kw):
        self.calls.append((tier, action, params or {}))
        handler = self.script.get(action)
        if isinstance(handler, Exception):
            raise handler
        if isinstance(handler, dict):          # 动作的自然 data 形状（status/cookies/launch）
            return BridgeReply(ok=True, tier=tier, action=action, data=handler)
        if handler is None:
            return BridgeReply(ok=True, tier=tier, action=action, data={})
        return BridgeReply(ok=True, tier=tier, action=action,
                           data={"result": json.dumps(handler)})   # eval 型返回


def _cfg(tmp_path) -> object:
    p = tmp_path / "feeds.json"
    p.write_text(json.dumps({
        "state_dir": str(tmp_path / "state"),
        "out_dir": str(tmp_path / "out"),
        "feeds": [{"id": "f1", "platform": "fake", "enabled": True,
                   "target": {"type": "user", "id": "u1"},
                   "title": "测试源"}],
    }, ensure_ascii=False), encoding="utf-8")
    cfg = load_config(p)
    cfg.state_dir = tmp_path / "state"
    cfg.out_dir = tmp_path / "out"
    return cfg


class FakePlatform(BasePlatform):
    id = "fake"
    name = "Fake"
    domains = ["example.com"]
    login_cookie_names = ("sid",)
    login_url = "https://example.com/login"

    def __init__(self, *, logged_in=True, result=None, raise_exc=None):
        self.logged_in = logged_in
        self.result = result or PlatformResult(items=[
            FeedItem(guid="g1", url="https://example.com/1", title="T1", published_at=100.0)])
        self.raise_exc = raise_exc
        self.fetch_called = False

    def profile_url(self, target):
        return "https://example.com/u/1"

    def fetch(self, ctx, target, *, max_items=20):
        self.fetch_called = True
        if self.raise_exc:
            raise self.raise_exc
        return self.result


@pytest.fixture
def fake_platform(monkeypatch):
    p = FakePlatform()
    import harvest.platforms as pl
    monkeypatch.setattr(pl, "discover", lambda force=False: {"fake": p})
    monkeypatch.setattr(pl, "get", lambda pid: {"fake": p}[pid])
    return p


def test_run_happy_path(tmp_path, fake_platform):
    cfg = _cfg(tmp_path)
    bridge = FakeBridge({"status": {"debug_port_open": True},
                         "cookies": {"cookies": [{"name": "sid", "value": "x"}]}})
    runner = Runner(cfg, log=lambda m: None, bridge=bridge)
    data = runner.run()
    feed_res = data["feeds"][0]
    assert feed_res["status"] == "ok" and feed_res["new_items"] == 1
    out = Path(feed_res["output"])
    assert out.is_file()
    import xml.etree.ElementTree as ET
    ET.fromstring(out.read_text(encoding="utf-8"))
    assert (cfg.out_dir / "feeds.opml").is_file()
    assert (cfg.out_dir / "index.html").is_file()
    # 第二次：距离上次成功太近 → 跳过（限速生效）
    data2 = runner.run()
    assert data2["feeds"][0]["status"] == "skipped"


def test_run_without_login_marks_needs_login_and_skips_fetch(tmp_path, monkeypatch):
    p = FakePlatform(logged_in=False)
    monkeypatch.setattr("harvest.platforms.discover", lambda force=False: {"fake": p})
    monkeypatch.setattr("harvest.platforms.get", lambda pid: {"fake": p}[pid])
    cfg = _cfg(tmp_path)
    bridge = FakeBridge({"status": {"debug_port_open": True}, "cookies": {"cookies": []}})
    runner = Runner(cfg, log=lambda m: None, bridge=bridge)
    data = runner.run()
    res = data["feeds"][0]
    assert res["status"] == "needs_login"
    assert not p.fetch_called                      # 没登录绝不去碰页面
    # 之后即便 force 也不跑，直到 login 成功
    plan = runner.plan(force=True)
    assert plan[0]["would_run"] is False


def test_run_challenge_triggers_cooldown(tmp_path, monkeypatch):
    p = FakePlatform(raise_exc=ChallengeDetected("风控页"))
    monkeypatch.setattr("harvest.platforms.discover", lambda force=False: {"fake": p})
    monkeypatch.setattr("harvest.platforms.get", lambda pid: {"fake": p}[pid])
    cfg = _cfg(tmp_path)
    bridge = FakeBridge({"status": {"debug_port_open": True},
                         "cookies": {"cookies": [{"name": "sid", "value": "x"}]}})
    runner = Runner(cfg, log=lambda m: None, bridge=bridge)
    data = runner.run()
    assert data["feeds"][0]["status"] == "blocked"
    st = Runner(cfg).plan()   # 冷却中 → plan 显示不跑
    assert st[0]["would_run"] is False and "cooling" in st[0]["reason"]
    # reset 解锁
    runner._safety(runner._feed("f1")).reset_block(runner._safety(runner._feed("f1")).load("f1"))
    assert runner.plan()[0]["would_run"] is True


def test_run_generic_error_records_error(tmp_path, monkeypatch):
    p = FakePlatform(raise_exc=RuntimeError("页面结构变了"))
    monkeypatch.setattr("harvest.platforms.discover", lambda force=False: {"fake": p})
    monkeypatch.setattr("harvest.platforms.get", lambda pid: {"fake": p}[pid])
    cfg = _cfg(tmp_path)
    bridge = FakeBridge({"status": {"debug_port_open": True},
                         "cookies": {"cookies": [{"name": "sid", "value": "x"}]}})
    runner = Runner(cfg, log=lambda m: None, bridge=bridge)
    data = runner.run()
    res = data["feeds"][0]
    assert res["status"] == "error" and "页面结构变了" in res["error"]


def test_login_failure_launches_browser(tmp_path, monkeypatch):
    """check 命令路径：浏览器没开时自动 launch。"""
    p = FakePlatform(logged_in=True)
    monkeypatch.setattr("harvest.platforms.discover", lambda force=False: {"fake": p})
    monkeypatch.setattr("harvest.platforms.get", lambda pid: {"fake": p}[pid])
    cfg = _cfg(tmp_path)
    bridge = FakeBridge({"status": {"debug_port_open": False},
                         "launch": {"debug_port_open": True},
                         "cookies": {"cookies": [{"name": "sid", "value": "x"}]}})
    runner = Runner(cfg, log=lambda m: None, bridge=bridge)
    checks = runner.check(["f1"])
    assert checks[0]["logged_in"] is True
    actions = [a for _, a, _ in bridge.calls]
    assert "launch" in actions


def test_write_feed_output_uses_configured_format(tmp_path, fake_platform):
    cfg = _cfg(tmp_path)
    runner = Runner(cfg, log=lambda m: None, bridge=FakeBridge({}))
    path = runner.write_feed_output(runner._feed("f1"))
    assert path.suffix == ".xml"
    assert isinstance(runner, object)
