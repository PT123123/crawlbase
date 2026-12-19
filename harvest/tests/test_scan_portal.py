"""手机侧产物：局域网基址解析、扫码界面、go.html 深链桥接。

要紧的是那组「基址」用例：二维码里的地址必须是手机真能连的，而 myFeed 那侧按
`RelayRules.rebaseUrl` 会把**回环**地址重基到用户填的 PC 地址、相对写法直接拼上去。
所以这里钉两件事 —— OPML 里保持相对（让 App 决定地址），界面与深链用局域网基址。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest.config import load_config
from harvest.formats.portal import ALL_KEY, render_pages
from harvest.netinfo import resolve_base_url, resolve_host
from harvest.runner import Runner


@pytest.fixture
def lan(monkeypatch):
    """把局域网探测钉死，别让测试跟着本机网络走。"""
    monkeypatch.setattr("harvest.netinfo.detect_lan_ip", lambda: "10.1.2.3")
    return "10.1.2.3"


class _Cfg:
    def __init__(self, base: str = "auto", port: int = 8099):
        self.serve_base_url = base
        self.serve_port = port


# ---------------------------------------------------------------- base_url 解析

def test_auto_uses_lan_ip(lan):
    assert resolve_base_url(_Cfg()) == f"http://{lan}:8099"


def test_auto_without_lan_falls_back_to_loopback(monkeypatch):
    monkeypatch.setattr("harvest.netinfo.detect_lan_ip", lambda: None)
    assert resolve_base_url(_Cfg()) == "http://127.0.0.1:8099"


def test_bare_host_gets_the_serve_port(lan):
    assert resolve_base_url(_Cfg(base="192.0.2.34", port=18099)) == "http://192.0.2.34:18099"
    assert resolve_base_url(_Cfg(base="host-pc/")) == "http://host-pc:8099"


def test_full_url_is_taken_as_is():
    assert resolve_base_url(_Cfg(base="https://feed.example.com/harvest/")) == "https://feed.example.com/harvest"


def test_host_follows_the_base(lan):
    # 基址是局域网地址才值得绑 0.0.0.0；填回环就别把端口开到整个网段上
    assert resolve_host("auto", "auto") == "0.0.0.0"
    assert resolve_host("auto", "127.0.0.1") == "127.0.0.1"
    assert resolve_host("auto", f"http://{lan}:8099") == "0.0.0.0"
    # 显式写法一律照收，包括只想在本机看的人
    assert resolve_host("192.0.2.34", "auto") == "192.0.2.34"
    assert resolve_host("0.0.0.0", "127.0.0.1") == "0.0.0.0"


def test_host_falls_back_when_no_lan(monkeypatch):
    monkeypatch.setattr("harvest.netinfo.detect_lan_ip", lambda: None)
    assert resolve_host("auto", "auto") == "127.0.0.1"


def test_config_reads_base_url_and_env(tmp_path, monkeypatch):
    p = tmp_path / "feeds.json"
    p.write_text(json.dumps({
        "serve_base_url": "pc.lan",
        "feeds": [{"id": "f", "platform": "zhihu", "target": {"type": "user", "id": "a"}}]}),
        encoding="utf-8")
    assert load_config(p).serve_base_url == "pc.lan"
    monkeypatch.setenv("HARVEST_BASE_URL", "from-env")
    assert load_config(p).serve_base_url == "from-env"
    p2 = tmp_path / "feeds2.json"
    p2.write_text(json.dumps({
        "feeds": [{"id": "f", "platform": "zhihu", "target": {"type": "user", "id": "a"}}]}),
        encoding="utf-8")
    monkeypatch.delenv("HARVEST_BASE_URL", raising=False)
    assert load_config(p2).serve_base_url == "auto"


# ---------------------------------------------------------------- 界面渲染

def _rows(base="http://10.1.2.3:8099"):
    return [
        {"id": "zhihu-a", "title": "知乎 · 甲", "platform": "zhihu", "enabled": True,
         "ready": True, "status": "ok", "reason": "interval: 还差约 120 分钟",
         "items": 2, "last_success_at": 1_700_000_000,
         "url": f"{base}/zhihu-a.xml",
         "feed_items": [{"guid": "g1", "url": "https://zhihu.com/p/1", "title": "一条回答 <b>",
                         "author": "甲", "published_at": 1_700_000_000, "content_text": "正文"}]},
        {"id": "xhs-b", "title": "小红书 · 乙", "platform": "xiaohongshu", "enabled": True,
         "ready": False, "status": "needs_login", "reason": "needs_login: 先跑 login",
         "items": 0, "last_success_at": None, "url": f"{base}/xhs-b.xml", "feed_items": []},
        {"id": "wx-c", "title": "某号 · 丙", "platform": "zhihu", "enabled": False,
         "ready": False, "status": "never", "reason": "disabled",
         "items": 0, "last_success_at": None, "url": f"{base}/wx-c.xml", "feed_items": []},
    ]


def test_render_pages_emits_three_phone_pages():
    pages = render_pages(base_url="http://10.1.2.3:8099", feeds=_rows())
    assert set(pages) == {"subscribe.html", "go.html", "reader.html"}
    sub = pages["subscribe.html"]
    assert "<svg" in sub, "装了 qrcode 就该出真二维码"
    assert "interval" in sub and "needs_login" in sub, "健康度要把保号状态原样摊开"
    assert "zhihu-a.xml" in sub


def test_unready_feed_gets_no_qr_but_still_shows_in_health():
    sub = render_pages(base_url="http://10.1.2.3:8099", feeds=_rows())["subscribe.html"]
    assert sub.count("<svg") == 2, "整包 + 就绪的那一条，未就绪的不给码"
    assert "needs_login" in sub, "开着但还没导进 App 的源也要在健康度里露出状态"
    assert ("某号 · 丙" in sub) and ("未启用" in sub)


def test_go_page_manifest_carries_relay_base_and_deep_links():
    go = render_pages(base_url="http://10.1.2.3:8099", feeds=_rows())["go.html"]
    assert f'"{ALL_KEY}"' in go and "relay-sync" in go
    assert '"base": "http://10.1.2.3:8099"' in go
    assert "myfeed://subscribe?url=" in go
    # 未就绪的源不进桥接页清单，扫了也只会是个 404
    assert "xhs-b.xml" not in go


def test_manifest_escapes_angle_brackets_in_embedded_json():
    go = render_pages(base_url="http://10.1.2.3:8099",
                      feeds=[{**_rows()[0], "title": "甲</script><b>"}])["go.html"]
    assert "</script><b>" not in go.split("var M=")[1].split(";\nvar k=")[0]


def test_reader_page_renders_items_and_escapes_titles():
    reader = render_pages(base_url="http://10.1.2.3:8099", feeds=_rows())["reader.html"]
    assert "一条回答 &lt;b&gt;" in reader
    assert "https://zhihu.com/p/1" in reader
    assert "小红书" not in reader, "没条目的源不该占一屏"


def test_qr_falls_back_to_text_without_qrcode(monkeypatch):
    monkeypatch.setattr("harvest.formats.portal.qr_svg", lambda data: None)
    sub = render_pages(base_url="http://10.1.2.3:8099", feeds=_rows())["subscribe.html"]
    assert "<svg" not in sub and "二维码不可用" in sub


def test_loopback_base_is_called_out_on_the_page(tmp_path, monkeypatch):
    """探不到局域网地址时，界面自己要说破「扫了也打不开」，而不是静静给一排死码。"""
    monkeypatch.setattr("harvest.netinfo.detect_lan_ip", lambda: None)
    cfg = load_config(_write_cfg(tmp_path), state_dir=tmp_path / "state", out_dir=tmp_path / "out")
    runner = Runner(cfg)
    runner.write_feed_output(cfg.feeds[0])
    runner.refresh_index()
    sub = (cfg.out_dir / "subscribe.html").read_text(encoding="utf-8")
    assert "手机扫码打不开" in sub
    assert "还没有就绪的源" not in sub, "已经有一条就绪了，不该再报这个"


# ---------------------------------------------------------------- 落盘接线

def _write_cfg(tmp_path) -> "Path":
    p = tmp_path / "feeds.json"
    p.write_text(json.dumps({
        "serve_port": 8099, "serve_base_url": "auto",
        "feeds": [
            {"id": "zhihu-a", "platform": "zhihu", "target": {"type": "user", "id": "aaa"},
             "enabled": True, "title": "知乎 · 甲"},
            {"id": "xhs-b", "platform": "xiaohongshu",
             "target": {"type": "user", "id": "your-user-id-here"}, "title": "小红书 · 乙"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    return p


def test_refresh_index_writes_relative_opml_and_lan_pages(tmp_path, lan):
    cfg = load_config(_write_cfg(tmp_path), state_dir=tmp_path / "state", out_dir=tmp_path / "out")
    runner = Runner(cfg)
    runner.write_feed_output(cfg.feeds[0])          # 相当于 run 成功后落的那份文件
    info = runner.refresh_index()

    assert info["base_url"] == f"http://{lan}:8099"
    opml = (cfg.out_dir / "feeds.opml").read_text(encoding="utf-8")
    # OPML 用相对地址：主机由 myFeed 那侧按用户填的 PC 地址重基（RelayRules.rebaseUrl）
    assert 'xmlUrl="zhihu-a.xml"' in opml
    assert lan not in opml, "OPML 里不该出现任何具体主机"

    go = (cfg.out_dir / "go.html").read_text(encoding="utf-8")
    assert f'"url": "http://{lan}:8099/zhihu-a.xml"' in go, "深链里必须是手机能连的绝对地址"

    rss = (cfg.out_dir / "zhihu-a.xml").read_text(encoding="utf-8")
    assert f'href="http://{lan}:8099/zhihu-a.xml"' in rss, "atom:link 自引用跟着基址走"


def test_refresh_index_warns_when_no_lan_and_base_is_loopback(tmp_path, monkeypatch):
    monkeypatch.setattr("harvest.netinfo.detect_lan_ip", lambda: None)
    cfg = load_config(_write_cfg(tmp_path), state_dir=tmp_path / "state", out_dir=tmp_path / "out")
    runner = Runner(cfg)
    runner.write_feed_output(cfg.feeds[0])
    info = runner.refresh_index()
    assert info["base_url"] == "http://127.0.0.1:8099"
    sub = (cfg.out_dir / "subscribe.html").read_text(encoding="utf-8")
    assert "手机扫码打不开" in sub and "还没有能订阅的源" not in sub
