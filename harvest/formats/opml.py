"""OPML 导出 —— 把所有 feed 列成一份订阅清单，方便外部阅读器一次性导入。

这不算一种「条目格式」（BaseFormat 渲染的是单 feed 的条目流），
而是对整个 feeds 配置的索引，所以独立成模块。
"""

from __future__ import annotations

from xml.sax.saxutils import escape


def export_opml(feeds_cfg: list[dict], *, base_url: str = "", title: str = "crawlbase harvest") -> str:
    """feeds_cfg：feeds.json 的 feeds 数组。base_url 形如 http://127.0.0.1:8099。"""
    lines = [
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
        "<opml version=\"2.0\">",
        "  <head>",
        f"    <title>{escape(title)}</title>",
        "  </head>",
        "  <body>",
    ]
    for f in feeds_cfg:
        fid = str(f.get("id") or "").strip()
        if not fid:
            continue
        xml_url = f"{base_url.rstrip('/')}/{fid}.xml" if base_url else f"{fid}.xml"
        lines.append(
            f"    <outline type=\"rss\" text=\"{escape(str(f.get('title') or fid))}\" "
            f"title=\"{escape(str(f.get('title') or fid))}\" "
            f"xmlUrl=\"{escape(xml_url)}\" "
            f"htmlUrl=\"{escape(str(f.get('link') or ''))}\"/>"
        )
    lines += ["  </body>", "</opml>", ""]
    return "\n".join(lines)
