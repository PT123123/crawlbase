"""RSS 渲染器测试：渲染 → 用标准库重新解析，验证 XML 合法且字段无走样。"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from email.utils import parsedate_to_datetime

import pytest

from harvest.formats.rss import RssFormat, cdata
from harvest.models import FeedItem

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def items() -> list[FeedItem]:
    return [
        FeedItem(guid="xhs:note:1", url="https://www.xiaohongshu.com/explore/1",
                 title="第一篇", author="博主甲", published_at=1727222400.0,
                 content_html="<p>正文 <b>加粗</b></p>", image_url="https://img.example/a.jpg"),
        FeedItem(guid="zhihu:answer:2", url="https://www.zhihu.com/question/1/answer/2",
                 title="正文里含 ]]> 的标题", published_at=1727308800.0,
                 content_text="CDATA 拆转义测试 ]]> 结束"),
        FeedItem(guid="twitter:status:3", url="https://x.com/h/status/3",
                 title="无正文无时间"),   # published_at=None → 用当前时间兜底
    ]


def test_render_and_reparse(items):
    xml = RssFormat().render(feed_cfg={"id": "demo", "title": "演示频道",
                                       "link": "https://example.com",
                                       "description": "测试用"},
                             items=items, feed_url="http://127.0.0.1:8099/demo.xml")
    root = ET.fromstring(xml)      # 能 parse 就说明 XML/CDATA 转义没炸
    channel = root.find("channel")
    assert channel.findtext("title") == "演示频道"
    assert channel.findtext("link") == "https://example.com"

    rss_items = channel.findall("item")
    assert len(rss_items) == 3
    guids = [it.findtext("guid") for it in rss_items]
    assert guids == ["xhs:note:1", "zhihu:answer:2", "twitter:status:3"]

    first = rss_items[0]
    assert first.findtext("link") == "https://www.xiaohongshu.com/explore/1"
    assert first.findtext("{http://purl.org/dc/elements/1.1/}creator") == "博主甲"
    enc = first.find("enclosure")
    assert enc is not None and enc.get("url") == "https://img.example/a.jpg"

    # pubDate 可被 email.utils 反解
    dt = parsedate_to_datetime(first.findtext("pubDate"))
    assert dt.timestamp() == pytest.approx(1727222400.0, abs=1)


def test_cdata_escapes_terminator():
    # CDATA 里出现 ]]> 的标准拆法：]]]]><![CDATA[>
    assert cdata("a ]]> b") == "<![CDATA[a ]]]]><![CDATA[> b]]>"
    assert cdata("plain") == "<![CDATA[plain]]>"


def test_item_without_content_keeps_description(items):
    xml = RssFormat().render(feed_cfg={"id": "d"}, items=[items[2]], feed_url="")
    root = ET.fromstring(xml)
    it = root.find("channel/item")
    assert it.findtext("description") is not None      # 兜底出 description
    assert it.find("enclosure") is None


def test_content_encoded_present(items):
    xml = RssFormat().render(feed_cfg={"id": "d"}, items=[items[0]], feed_url="")
    root = ET.fromstring(xml)
    ns = "{http://purl.org/rss/1.0/modules/content/}"
    assert root.find(f"channel/item/{ns}encoded") is not None


def test_write_roundtrip(tmp_out, items):
    path = RssFormat().write(tmp_out, feed_id="demo",
                             feed_cfg={"id": "demo", "title": "演示"}, items=items)
    assert path.name == "demo.xml"
    ET.fromstring(path.read_text(encoding="utf-8"))


def test_fixture_xhs_notes_render():
    """真实漫游器输出形状的夹具也能渲染成合法 RSS。"""
    from harvest.platforms.xiaohongshu import parse_note_objects
    payload = json.loads((FIXTURES / "xhs_state.json").read_text(encoding="utf-8"))
    items, meta = parse_note_objects(payload, user_home="https://www.xiaohongshu.com/user/profile/t")
    assert len(items) == 3      # 4 条原始里有 1 条重复 guid
    xml = RssFormat().render(feed_cfg={"id": "xhs", "title": "xhs"}, items=items, feed_url="")
    ET.fromstring(xml)
