"""配置加载 / 格式与平台注册 / bridge 客户端（mock 子进程）的测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest.config import ConfigError, load_config
from harvest.bridge_client import BridgeClient, BridgeError


def _write_cfg(tmp_path, **overrides) -> Path:
    base = {
        "browser": "edge", "port": 9223, "serve_port": 8123,
        "limits": {"daily_cap": 2},
        "feeds": [
            {"id": "f1", "platform": "zhihu", "target": {"type": "user", "id": "someone"},
             "enabled": True, "title": "F1"}
        ],
    }
    base.update(overrides)
    p = tmp_path / "feeds.json"
    p.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    return p


def test_load_config_ok(tmp_path):
    cfg = load_config(_write_cfg(tmp_path))
    assert cfg.browser == "edge" and cfg.port == 9223
    assert cfg.limits_for(cfg.feeds[0])["daily_cap"] == 2
    assert cfg.feeds[0].channel_title() == "F1"


def test_placeholder_target_auto_disabled(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({
        "feeds": [{"id": "f", "platform": "zhihu",
                   "target": {"type": "user", "id": "your-user-id-here"}}]}), "utf-8")
    cfg = load_config(p)
    assert cfg.feeds[0].enabled is False


def test_duplicate_id_rejected(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"feeds": [
        {"id": "f", "platform": "zhihu", "target": {"type": "user", "id": "a"}},
        {"id": "f", "platform": "zhihu", "target": {"type": "user", "id": "b"}}]}), "utf-8")
    with pytest.raises(ConfigError, match="重复"):
        load_config(p)


def test_tier_whitelist_enforced(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"feeds": [
        {"id": "f", "platform": "zhihu", "tier": 4,
         "target": {"type": "user", "id": "a"}}]}), "utf-8")
    with pytest.raises(ConfigError, match="只能走第 2 档"):
        load_config(p)


def test_bad_platform_or_format_rejected(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"feeds": [
        {"id": "f", "platform": "zhihu", "format": "csv",
         "target": {"type": "user", "id": "a"}}]}), "utf-8")
    with pytest.raises(ConfigError, match="format"):
        load_config(p)


def test_example_config_is_valid():
    """仓库自带的 feeds.example.json 必须始终能通过校验。"""
    example = Path(__file__).resolve().parent.parent / "config" / "feeds.example.json"
    cfg = load_config(example)
    assert {f.platform for f in cfg.feeds} == {"xiaohongshu", "zhihu", "twitter"}
    assert all(f.enabled is False for f in cfg.feeds)   # 示例默认全关


# ---------- bridge 客户端（mock 子进程，不打网络） ----------

class _FakeProc:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = ""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _patch_run(monkeypatch, stdout: str, returncode: int = 0):
    calls = []
    def fake_run(argv, **kw):
        calls.append(argv)
        return _FakeProc(stdout, returncode)
    monkeypatch.setattr("harvest.bridge_client.subprocess.run", fake_run)
    return calls


def test_bridge_ok_reply(monkeypatch):
    envelope = {"ok": True, "tier": 2, "action": "eval", "data": {"result": "hello"},
                "meta": {"elapsed_ms": 5}}
    calls = _patch_run(monkeypatch, json.dumps(envelope))
    reply = BridgeClient().call(2, "eval", {"expression": "1+1"})
    assert reply.data["result"] == "hello"
    # stdin 请求文件 + 档位被正确放进 argv
    assert calls[0][2] == "2" and "--request" in calls[0]


def test_bridge_error_raises_with_code(monkeypatch):
    envelope = {"ok": False, "error": {"code": "TIMEOUT", "message": "超时", "hint": "调大"}}
    _patch_run(monkeypatch, json.dumps(envelope), returncode=1)
    with pytest.raises(BridgeError) as ei:
        BridgeClient().call(2, "navigate", {"url": "https://x"})
    assert ei.value.code == "TIMEOUT" and not ei.value.is_blocking


def test_bridge_blocking_code_flagged(monkeypatch):
    envelope = {"ok": False, "error": {"code": "CHALLENGE_DETECTED", "message": "挑战页"}}
    _patch_run(monkeypatch, json.dumps(envelope), returncode=5)
    with pytest.raises(BridgeError) as ei:
        BridgeClient().call(2, "grab", {})
    assert ei.value.is_blocking


def test_bridge_garbage_stdout(monkeypatch):
    _patch_run(monkeypatch, "", returncode=3)
    with pytest.raises(BridgeError) as ei:
        BridgeClient().call(2, "status", {})
    assert ei.value.code == "RUNTIME_ERROR"


def test_sequence_extracts_step_data(monkeypatch):
    envelope = {"ok": True, "data": {"results": [
        {"do": "navigate", "data": {"url": "u"}},
        {"do": "eval", "data": {"result": "{\"a\":1}"}},
    ]}}
    _patch_run(monkeypatch, json.dumps(envelope))
    out = BridgeClient().sequence([{"do": "navigate"}, {"do": "eval"}])
    assert out[0] == {"url": "u"} and out[1]["result"].startswith("{")


# ---------- 输出格式注册表 ----------

def test_formats_registry():
    from harvest import formats
    assert "rss" in formats.available()
    assert formats.get("rss").file_ext == ".xml"
    with pytest.raises(KeyError):
        formats.get("nope")


def test_opml_export():
    from harvest.formats.opml import export_opml
    import xml.etree.ElementTree as ET
    xml = export_opml([{"id": "a", "title": "甲", "link": "u"},
                       {"id": "b", "title": "乙", "link": "u"}],
                      base_url="http://127.0.0.1:8099")
    root = ET.fromstring(xml)
    outlines = root.findall("body/outline")
    assert len(outlines) == 2
    assert outlines[0].get("xmlUrl") == "http://127.0.0.1:8099/a.xml"
