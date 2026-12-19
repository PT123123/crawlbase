"""RSS 2.0 渲染器 —— 标准库手写，零新依赖。

阅读器兼容性要点都做齐了：
- guid(isPermaLink=false) 用稳定 guid，link 用人看的 URL；
- description/content:encoded 走 CDATA，正文里的 ]]> 会被拆开转义；
- pubDate 是 RFC 822 本地时间（含 +08:00 偏移，阅读器都能解析）；
- dc:creator 放作者，atom:link rel=self 放自引用；
- 有图就给 enclosure（type 按 URL 后缀猜，猜不出用 image/jpeg 兜底）。
"""

from __future__ import annotations

from datetime import datetime
from email.utils import formatdate
from xml.sax.saxutils import escape

from ..models import FeedItem
from .base import BaseFormat

_GENERATOR = "crawlbase-harvest/1"


def cdata(text: str) -> str:
    """CDATA 包裹；内容里的 ']]>' 按惯例拆成 ']]]]><![CDATA[>'。"""
    return "<![CDATA[" + (text or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _rfc822(ts: float | None) -> str:
    if not ts:
        ts = datetime.now().timestamp()
    return formatdate(ts, localtime=True)


def _guess_image_mime(url: str) -> str:
    u = (url or "").lower().split("?")[0]
    if u.endswith(".png"):
        return "image/png"
    if u.endswith(".webp"):
        return "image/webp"
    if u.endswith(".gif"):
        return "image/gif"
    return "image/jpeg"


def _item_xml(item: FeedItem, index: int) -> str:
    title = item.title.strip() or "(无标题)"
    # RSS title 是纯文本字段；正文里的换行在多数阅读器里会把标题挤乱
    title = escape(" ".join(title.split()))
    author = escape(" ".join(item.author.split())) if item.author else ""
    lines = [
        "    <item>",
        f"      <title>{title}</title>",
        f"      <link>{escape(item.url)}</link>",
        f"      <guid isPermaLink=\"false\">{escape(item.guid)}</guid>",
        f"      <pubDate>{_rfc822(item.published_at)}</pubDate>",
    ]
    if author:
        lines.append(f"      <dc:creator>{author}</dc:creator>")
    body_html = item.content_html or ""
    if not body_html and item.content_text:
        body_html = f"<p>{escape(item.content_text)}</p>"
    if body_html:
        lines.append(f"      <description>{cdata(body_html)}</description>")
        lines.append(f"      <content:encoded>{cdata(body_html)}</content:encoded>")
    else:
        # 没有正文也要有 description（部分阅读器对缺失字段渲染得很难看）
        lines.append(f"      <description>{cdata(item.content_text)}</description>")
    if item.image_url:
        lines.append(f"      <enclosure url=\"{escape(item.image_url)}\" "
                     f"type=\"{_guess_image_mime(item.image_url)}\" length=\"0\"/>")
    lines.append("    </item>")
    return "\n".join(lines)


class RssFormat(BaseFormat):
    id = "rss"
    file_ext = ".xml"

    def render(self, *, feed_cfg: dict, items: list[FeedItem], feed_url: str = "") -> str:
        title = escape(str(feed_cfg.get("title") or feed_cfg.get("id") or "harvest feed"))
        link = escape(str(feed_cfg.get("link") or ""))
        description = escape(str(feed_cfg.get("description") or ""))
        now = _rfc822(None)
        ch = [
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
            "<rss version=\"2.0\" "
            "xmlns:atom=\"http://www.w3.org/2005/Atom\" "
            "xmlns:dc=\"http://purl.org/dc/elements/1.1/\" "
            "xmlns:content=\"http://purl.org/rss/1.0/modules/content/\">",
            "  <channel>",
            f"    <title>{title}</title>",
            f"    <link>{link}</link>",
            f"    <description>{description}</description>",
            "    <language>zh-cn</language>",
            f"    <generator>{_GENERATOR}</generator>",
            f"    <lastBuildDate>{now}</lastBuildDate>",
        ]
        if feed_url:
            ch.append(f"    <atom:link href=\"{escape(feed_url)}\" rel=\"self\" "
                      "type=\"application/rss+xml\"/>")
        body = [_item_xml(it, i) for i, it in enumerate(items)]
        ch += body
        ch += ["  </channel>", "</rss>", ""]
        return "\n".join(ch)


FORMAT = RssFormat()
