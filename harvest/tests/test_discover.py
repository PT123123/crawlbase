"""自动发现的编排与落盘测试 —— 全程假 bridge，不碰浏览器也不碰网络。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest import platforms
from harvest.config import ConfigError, DEFAULT_CONFIG_PATH, load_config
from harvest.discover import (
    apply_to_config,
    discover,
    feed_id_for,
    feeds_from_people,
    merge_feeds,
    person_to_feed,
    run_discovery,
    unique_people,
)
from harvest.models import LoginRequired
from harvest.platforms.base import ScrapeContext

FIXTURES = Path(__file__).parent / "fixtures"


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _is_filename_ok(fid: str) -> bool:
    import re
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+", fid))


class FakeBridge:
    """只认知乎站内 API 的假 bridge：sequence 里的 eval 按表达式决定回哪份夹具。"""

    def __init__(self, *, logged_in: bool = True):
        self.logged_in = logged_in
        self.evals: list[str] = []

    def status(self, *, port: int = 0, **_: object) -> dict:
        return {"port": port, "debug_port_open": True}

    def cookies(self, *, port: int = 0, urls=None, include_values: bool = True) -> list[dict]:
        if not self.logged_in:
            return [{"name": "d_c0", "value": "device-only"}]   # 设备号不算登录
        return [{"name": "z_c0", "value": "fake-not-a-real-token"},
                {"name": "d_c0", "value": "device"}]

    def sequence(self, steps: list[dict], *, port: int = 0, timeout_s: float = 0) -> list[dict]:
        out = []
        for step in steps:
            do = step.get("do")
            if do == "eval":
                expr = str(step.get("expression") or "")
                kind = "followees" if "followees" in expr else "me"
                self.evals.append(kind)
                out.append({"result": json.dumps(_payload(f"zhihu_{kind}.json"))})
            elif do == "wait_for":
                out.append({"found": True})
            else:
                out.append({"url": step.get("url"), "waited": step.get("wait_until")})
        return out


def _ctx(bridge: FakeBridge) -> ScrapeContext:
    return ScrapeContext(bridge, port=9222, browser="auto", log=lambda m: None)


def _tmp_config(tmp_path):
    """拿真例子当底本，写到 tmp_path：这样测试的形状和线上配置同源。"""
    raw = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["feeds"] = [{"id": "zhihu-example", "platform": "zhihu",
                    "target": {"type": "user", "id": "your-url-token-here"},
                    "enabled": False}]
    p = tmp_path / "feeds.json"
    p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return load_config(p, state_dir=tmp_path / "state", out_dir=tmp_path / "out")


# ---------- id 与条目形状 ----------

def test_feed_id_is_stable_and_filename_safe():
    assert feed_id_for("zhihu", "big-man_9527") == "zhihu-big-man_9527"
    assert feed_id_for("zhihu", "abc") == feed_id_for("zhihu", "abc")   # 重跑不产生新条目
    assert _is_filename_ok(feed_id_for("zhihu", "user/with?slash"))


def test_feed_id_falls_back_to_hash_when_target_has_no_ascii():
    fid = feed_id_for("zhihu", "中文名字")            # 非 ASCII 会被换成横线
    assert _is_filename_ok(fid) and fid != "zhihu-"
    assert fid == feed_id_for("zhihu", "中文名字")     # 仍然是稳定的


def test_person_to_feed_shape():
    feed = person_to_feed(platforms.get("zhihu"),
                          {"url_token": "abc", "name": "甲", "discovered_via": "followees"})
    assert feed["id"] == "zhihu-abc"
    assert feed["target"] == {"type": "user", "id": "abc"}
    assert feed["link"] == "https://www.zhihu.com/people/abc"
    assert feed["format"] == "rss" and feed["enabled"] is True
    assert feed["title"] == "知乎 · 甲"
    assert "关注" in feed["description"]


def test_person_to_feed_needs_a_token():
    with pytest.raises(ValueError):
        person_to_feed(platforms.get("zhihu"), {"name": "没 token"})


# ---------- 合并 ----------

def test_merge_appends_then_updates_in_place():
    existing = [{"id": "zhihu-example", "platform": "zhihu",
                 "target": {"type": "user", "id": "your-url-token-here"}, "enabled": False}]
    incoming = feeds_from_people(platforms.get("zhihu"),
                                 [{"url_token": "abc", "name": "甲", "discovered_via": "self"}])

    merged, added, updated = merge_feeds(existing, incoming)
    assert (added, updated) == (1, 0) and len(merged) == 2
    assert merged[0]["id"] == "zhihu-example"        # 例子那行不该被动过

    again, added2, updated2 = merge_feeds(merged, incoming)
    assert (added2, updated2) == (0, 1) and len(again) == 2


def test_merge_keeps_user_title_and_their_opt_out():
    zhihu = platforms.get("zhihu")
    incoming = feeds_from_people(zhihu, [{"url_token": "abc", "name": "甲",
                                          "discovered_via": "self"}])
    mine = [{**incoming[0], "title": "老王的回答", "enabled": False, "description": "手写的说明"}]

    merged, added, updated = merge_feeds(mine, incoming)
    assert (added, updated) == (0, 1)
    row = merged[0]
    assert row["title"] == "老王的回答"               # 用户起过的名不动
    assert row["enabled"] is False                   # 用户明确关掉的不再擅自打开
    assert row["link"] == incoming[0]["link"]         # 机器该管的字段照刷


def test_unique_people_keeps_order_and_first_tag():
    people = [{"url_token": "a", "discovered_via": "self"},
              {"url_token": "b", "discovered_via": "followees"},
              {"url_token": "a", "discovered_via": "followees"},
              {"url_token": "", "discovered_via": "followees"}]
    assert [(p["url_token"], p["discovered_via"]) for p in unique_people(people)] == [
        ("a", "self"), ("b", "followees")]


# ---------- 发现流程 ----------

def test_discover_self_and_followees():
    bridge = FakeBridge()
    people = discover(platforms.get("zhihu"), _ctx(bridge), source="both", limit=20)
    assert [p["url_token"] for p in people] == ["test-user", "author-a", "author-b", "author-c"]
    assert people[0]["discovered_via"] == "self"
    assert people[1]["discovered_via"] == "followees"
    assert bridge.evals == ["me", "followees"]       # 一次登录态两次站内调用


def test_discover_source_self_only():
    people = discover(platforms.get("zhihu"), _ctx(FakeBridge()), source="self")
    assert [p["url_token"] for p in people] == ["test-user"]


def test_discover_refuses_without_login():
    with pytest.raises(LoginRequired):
        discover(platforms.get("zhihu"), _ctx(FakeBridge(logged_in=False)), source="both")


def test_discover_rejects_platform_without_discovery():
    with pytest.raises(ValueError):
        discover(platforms.get("xiaohongshu"), _ctx(FakeBridge()), source="both")


def test_discover_rejects_bad_source():
    with pytest.raises(ValueError):
        discover(platforms.get("zhihu"), _ctx(FakeBridge()), source="everything")


# ---------- 端到端：run_discovery + 落盘 ----------

def test_run_discovery_apply_writes_config(tmp_path):
    cfg = _tmp_config(tmp_path)
    data = run_discovery(cfg, platform_id="zhihu", source="both", limit=20,
                         apply=True, bridge=FakeBridge(), log=lambda m: None)

    assert data["self"] == "test-user"
    assert data["written"]["added"] == 4 and data["written"]["updated"] == 0

    reloaded = load_config(cfg.path, state_dir=cfg.state_dir, out_dir=cfg.out_dir)
    assert [f.id for f in reloaded.feeds] == ["zhihu-example", "zhihu-test-user",
                                             "zhihu-author-a", "zhihu-author-b",
                                             "zhihu-author-c"]
    by_id = {f.id: f for f in reloaded.feeds}
    assert by_id["zhihu-test-user"].enabled is True
    assert by_id["zhihu-test-user"].target == {"type": "user", "id": "test-user"}
    assert by_id["zhihu-author-a"].link == "https://www.zhihu.com/people/author-a"
    assert by_id["zhihu-example"].enabled is False
    # 顶层那些 _说明/_target_id_取法 键与 limits 不能被写盘弄丢
    raw = json.loads(cfg.path.read_text(encoding="utf-8"))
    assert "_说明" in raw and raw["limits"]["daily_cap"] == 4


def test_run_discovery_dry_run_touches_nothing(tmp_path):
    cfg = _tmp_config(tmp_path)
    before = cfg.path.read_text(encoding="utf-8")
    data = run_discovery(cfg, platform_id="zhihu", source="self", apply=False,
                         bridge=FakeBridge(), log=lambda m: None)
    assert data["written"] is None and "hint" in data
    assert cfg.path.read_text(encoding="utf-8") == before


def test_run_discovery_reports_needs_login(tmp_path):
    cfg = _tmp_config(tmp_path)
    with pytest.raises(LoginRequired):
        run_discovery(cfg, platform_id="zhihu", bridge=FakeBridge(logged_in=False))


def test_apply_to_config_refuses_missing_file(tmp_path):
    with pytest.raises(ConfigError):
        apply_to_config(tmp_path / "nope.json", [])


def test_cli_discover_apply_envelope(tmp_path, monkeypatch, capsys):
    """整条 CLI 路径：信封格式、退出码、产物文件与 OPML 是否只列启用项。"""
    cfg = _tmp_config(tmp_path)
    monkeypatch.setenv("HARVEST_CONFIG", str(cfg.path))
    monkeypatch.setenv("HARVEST_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HARVEST_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr("harvest.runner.BridgeClient", lambda *a, **k: FakeBridge())

    from harvest.cli import main
    code = main(["discover", "--source", "self", "--apply"])
    assert code == 0

    envelope = json.loads(capsys.readouterr().out)
    assert envelope["ok"] is True and envelope["action"] == "discover"
    assert envelope["data"]["written"]["added"] == 1
    assert envelope["data"]["next"] == "python -m harvest run"
    assert (tmp_path / "out" / "zhihu-test-user.xml").is_file()

    opml = (tmp_path / "out" / "feeds.opml").read_text(encoding="utf-8")
    assert "zhihu-test-user.xml" in opml
    assert "zhihu-example" not in opml          # 关掉的例子不进 OPML


def test_cli_discover_without_login(tmp_path, monkeypatch, capsys):
    cfg = _tmp_config(tmp_path)
    monkeypatch.setenv("HARVEST_CONFIG", str(cfg.path))
    monkeypatch.setattr("harvest.runner.BridgeClient",
                        lambda *a, **k: FakeBridge(logged_in=False))

    from harvest.cli import main
    code = main(["discover"])
    assert code == 3
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["error"]["code"] == "NEEDS_LOGIN"
    assert "login" in envelope["error"]["hint"]
