"""平台适配器解析逻辑测试 —— 全部用夹具，不发一个网络请求。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest.models import ChallengeDetected, LoginRequired
from harvest.platforms.xiaohongshu import parse_note_objects
from harvest.platforms.zhihu import (
    parse_answers_payload,
    parse_followees_payload,
    parse_me_payload,
    render_fetch_js,
)
from harvest.platforms.twitter import parse_tweets_payload, _looks_like_login_wall

FIXTURES = Path(__file__).parent / "fixtures"


def test_zhihu_answers_js_renders_with_percent_literals():
    """知乎 include= 参数里的 `%5B`/`%2C` 是字面量，模板用 `%` 格式化 —— 少写一个 `%`
    就抛 `not enough arguments for format string`，21 个 feed 全部在最开头崩，
    长得却像被风控。解析类测试完全不碰这一步，所以单独钉住。
    """
    js = render_fetch_js("test-url-token", limit=20)
    assert "data%5B*%5D.is_normal%2Cexcerpt" in js   # URL 编码原样交给浏览器
    assert "const token = \"test-url-token\";" in js
    assert "const limit = 20;" in js
    assert "%%" not in js                           # 转义只存在于模板，不进成品


def test_zhihu_answers_js_quotes_hostile_token():
    """token 里有引号也不能把 JS 字符串撑破。"""
    js = render_fetch_js("a\"b", limit=5)
    assert "const token = \"a\\\"b\";" in js


# ---------- 小红书 ----------

def test_xhs_parse_notes():
    payload = json.loads((FIXTURES / "xhs_state.json").read_text(encoding="utf-8"))
    items, meta = parse_note_objects(payload, user_home="https://www.xiaohongshu.com/user/profile/t")
    assert meta["raw_count"] == 4
    assert len(items) == 3                      # 重复 guid 去重
    first = next(i for i in items if i.guid == "xhs:note:6612345678901234")
    assert first.title == "第一篇笔记标题"
    assert first.author == "博主甲"
    assert first.published_at == 1727222400.0   # 毫秒 → 秒
    assert first.image_url == "https://sns-img.xhscdn.com/abc.jpg"
    # 有 xsec_token 时链接带 token，guid 仍稳定
    assert "xsec_token=XCtoken123" in first.url
    no_time = next(i for i in items if "6811223344556677" in i.guid)
    assert no_time.published_at is None         # 缺时间不崩


def test_xhs_empty_payload():
    items, meta = parse_note_objects({"items": [], "url": "u", "title": "t"}, user_home="x")
    assert items == [] and meta["raw_count"] == 0


# ---------- 知乎 ----------

def test_zhihu_parse_answers():
    payload = json.loads((FIXTURES / "zhihu_answers.json").read_text(encoding="utf-8"))
    items, meta = parse_answers_payload(payload, url_token="test-user")
    assert meta["api_status"] == 200 and meta["raw_count"] == 2
    a, b = items
    assert a.guid == "zhihu:answer:5566778899"
    assert a.url == "https://www.zhihu.com/question/123456789/answer/5566778899"
    assert a.published_at == 1727222400.0
    assert a.content_html == "<p>这个问题要从法律和伦理两个层面看……</p>"
    assert b.author == "test-user"


def test_zhihu_401_raises_login_required():
    with pytest.raises(LoginRequired):
        parse_answers_payload({"status": 401, "body": {"error": {"code": 401}}}, url_token="x")


def test_zhihu_api_error_100_raises_login_required():
    body = {"error": {"code": 100, "name": "NotLogin", "message": "请登录"}}
    with pytest.raises(LoginRequired):
        parse_answers_payload({"status": 200, "body": body}, url_token="x")


def test_zhihu_404_user():
    payload = {"status": 200, "body": {"error": {"code": 404, "message": "用户不存在"}}}
    items, meta = parse_answers_payload(payload, url_token="x")
    assert items == [] and "用户不存在" in meta["note"]


# ---------- 推特 ----------

def test_twitter_parse_tweets():
    payload = json.loads((FIXTURES / "twitter_dom.json").read_text(encoding="utf-8"))
    items, meta = parse_tweets_payload(payload, handle="testhandle")
    assert meta["raw_count"] == 3
    assert len(items) == 2                      # 重复 status 去重
    t = items[0]
    assert t.guid == "twitter:status:1840000000000000001"
    assert t.url == "https://x.com/testhandle/status/1840000000000000001"
    assert t.published_at is not None and t.image_url.startswith("https://pbs.twimg.com/")
    assert "Test Handle" in t.author
    assert items[1].guid == "twitter:status:1840000000000000002"


def test_twitter_login_wall_detection():
    assert _looks_like_login_wall({"page_url": "https://x.com/login", "page_title": ""})
    assert _looks_like_login_wall({"page_url": "", "page_title": "Sign in to X"})
    assert not _looks_like_login_wall({"page_url": "https://x.com/who", "page_title": "Home / X"})


def test_twitter_href_without_status_is_skipped():
    items, _ = parse_tweets_payload({"items": [{"href": "/testhandle", "text": "x"}]}, handle="h")
    assert items == []


# ---------- 平台注册表 ----------

def test_registry_discovers_three_platforms():
    from harvest import platforms
    ids = platforms.available()
    assert {"xiaohongshu", "zhihu", "twitter"} <= set(ids)
    p = platforms.get("xiaohongshu")
    assert p.name == "小红书"
    assert p.profile_url({"type": "user", "id": "abc"}) == \
        "https://www.xiaohongshu.com/user/profile/abc"


def test_twitter_handle_normalization():
    from harvest import platforms
    p = platforms.get("twitter")
    assert p.profile_url({"type": "user", "id": "@who"}) == "https://x.com/who"


def test_platform_rejects_bad_target():
    from harvest import platforms
    with pytest.raises(Exception):
        platforms.get("zhihu").profile_url({"type": "user"})


# ---------- 知乎：自动发现用的两个解析 ----------

def test_zhihu_parse_me():
    payload = json.loads((FIXTURES / "zhihu_me.json").read_text(encoding="utf-8"))
    assert parse_me_payload(payload) == {
        "url_token": "test-user", "name": "答题者", "headline": "把网页变成订阅"}


def test_zhihu_parse_me_anonymous_is_empty():
    # 这份夹具是真机探针抓回来的：未登录时首页跳 /signin，/api/v4/me 返 401 + code 100
    payload = json.loads((FIXTURES / "zhihu_me_anon.json").read_text(encoding="utf-8"))
    assert parse_me_payload(payload) == {}


def test_zhihu_parse_me_tolerates_junk():
    assert parse_me_payload({}) == {}
    assert parse_me_payload({"status": 200, "body": "not json"}) == {}
    assert parse_me_payload({"status": 200, "body": {"name": "没有 token"}}) == {}


def test_zhihu_parse_followees_dedupes_and_skips_unknown():
    payload = json.loads((FIXTURES / "zhihu_followees.json").read_text(encoding="utf-8"))
    people = parse_followees_payload(payload, exclude=("test-user",))
    assert [p["url_token"] for p in people] == ["author-a", "author-b", "author-c"]
    assert people[0]["headline"] == "写代码的"
    assert people[1]["headline"] == ""          # 缺字段不崩，补空串


def test_zhihu_parse_followees_empty_on_bad_status():
    assert parse_followees_payload({"status": 401, "body": {}}) == []
    assert parse_followees_payload({"status": 200, "body": {"data": []}}) == []
