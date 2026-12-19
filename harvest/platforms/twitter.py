"""Twitter / X（x.com）适配器。

思路（第 2 档，真人浏览器）：
- 打开 https://x.com/<handle>，等推文 article 渲染出来；
- 从 DOM（article[data-testid="tweet"]）提取推文 —— X 的接口都有签名，
  页面 DOM 是唯一不用逆向的稳定来源；
- 默认最多往下滚 1 次（可配），拿不满就算了，保号优先。
"""

from __future__ import annotations

import json

from ..models import ChallengeDetected, FeedItem, LoginRequired, PlatformResult
from .base import BasePlatform, ScrapeContext, parse_iso8601

_HOME = "https://x.com"

#: DOM 提取。time 元素的父级 <a> 就是该推文的永久链接
_EXTRACT_JS = r"""
(() => {
  const out = [];
  document.querySelectorAll('article[data-testid="tweet"]').forEach(a => {
    const t = a.querySelector('time');
    const link = t ? t.closest('a') : null;
    const textEl = a.querySelector('[data-testid="tweetText"]');
    const img = a.querySelector('img[src*="twimg.com/media"]');
    const nameEl = a.querySelector('div[data-testid="User-Name"]');
    const href = link ? link.getAttribute('href') : null;
    out.push({
      href: href,
      time: t ? t.getAttribute('datetime') : null,
      text: textEl ? textEl.innerText : '',
      img: img ? img.src : null,
      author: nameEl ? nameEl.innerText : '',
    });
  });
  return JSON.stringify({items: out.slice(0, 60), url: location.href,
                         title: document.title,
                         hasTimeline: !!document.querySelector('[data-testid="primaryColumn"]')});
})()
"""


def parse_tweets_payload(payload: dict, *, handle: str) -> tuple[list[FeedItem], dict]:
    """DOM 提取结果 → FeedItem 列表。纯函数，离线可测。"""
    raw = payload.get("items") or []
    items: list[FeedItem] = []
    seen: set[str] = set()
    for t in raw:
        href = str(t.get("href") or "")
        if "/status/" not in href:
            continue
        status_id = href.rsplit("/status/", 1)[1].split("/")[0].split("?")[0]
        if not status_id or status_id in seen:
            continue
        seen.add(status_id)
        text = str(t.get("text") or "").strip()
        author_line = str(t.get("author") or "").replace("\n", " · ").strip()
        items.append(FeedItem(
            guid=f"twitter:status:{status_id}",
            url=f"{_HOME}/{handle}/status/{status_id}",
            title=(text[:80] + ("…" if len(text) > 80 else "")) or "(无文本推文)",
            author=author_line or handle,
            published_at=parse_iso8601(t.get("time")),
            content_text=text,
            image_url=str(t.get("img") or ""),
            extra={"kind": "tweet"},
        ))
    meta = {"page_url": payload.get("url"), "page_title": payload.get("title"),
            "raw_count": len(raw), "has_timeline": bool(payload.get("hasTimeline"))}
    return items, meta


def _looks_like_login_wall(meta: dict) -> bool:
    url = str(meta.get("page_url") or "")
    title = str(meta.get("page_title") or "")
    return "login" in url.lower() or "sign in" in title.lower()


class TwitterPlatform(BasePlatform):
    id = "twitter"
    name = "Twitter / X"
    domains = ["x.com", "twitter.com"]
    login_cookie_names = ("auth_token",)
    login_url = f"{_HOME}/login"
    supported_target_types = ("user",)

    def profile_url(self, target: dict) -> str:
        self.validate_target(target)
        handle = str(target["id"]).lstrip("@")
        return f"{_HOME}/{handle}"

    def fetch(self, ctx: ScrapeContext, target: dict, *, max_items: int = 20,
              max_scrolls: int = 1) -> PlatformResult:
        self.validate_target(target)
        handle = str(target["id"]).lstrip("@")
        url = self.profile_url(target)
        ctx.log(f"[twitter] 打开 {url}")
        results = self.run_sequence(ctx, [
            {"do": "navigate", "url": url, "wait_until": "domcontentloaded"},
            {"do": "wait_for_selector", "selector": 'article[data-testid="tweet"]',
             "timeout_s": 25, "optional": True, "continue_on_error": True},
        ], timeout_s=120)
        ctx.sleep(2.5, 5.0)

        data = self.run_sequence(ctx, [{"do": "eval", "expression": _EXTRACT_JS}], timeout_s=60)
        raw = data[0].get("result")
        try:
            payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (json.JSONDecodeError, TypeError):
            payload = {}
        items, meta = parse_tweets_payload(payload if isinstance(payload, dict) else {},
                                           handle=handle)

        # 少量补滚：一次为限，滚完再抓一次并合并（默认 max_scrolls=1）
        if 0 < len(items) < max_items and max_scrolls > 0:
            ctx.sleep(3.0, 6.0)
            ctx.log("[twitter] 内容不足，往下滚一次再抓一批")
            self.run_sequence(ctx, [{"do": "scroll", "delta_y": 2600}], timeout_s=30)
            ctx.sleep(2.0, 4.0)
            data = self.run_sequence(ctx, [{"do": "eval", "expression": _EXTRACT_JS}], timeout_s=60)
            raw = data[0].get("result") if data else None
            try:
                payload = json.loads(raw) if isinstance(raw, str) else {}
            except (json.JSONDecodeError, TypeError):
                payload = {}
            more, meta2 = parse_tweets_payload(payload, handle=handle)
            known = {i.guid for i in items}
            items += [m for m in more if m.guid not in known]
            meta = {**meta, **meta2}

        if not items:
            if _looks_like_login_wall(meta):
                raise LoginRequired("X 页面跳到了登录墙")
            title = str(meta.get("page_title") or "")
            if any(k in title.lower() for k in ("retry", "something went wrong")):
                raise ChallengeDetected(f"X 疑似限流/风控页（title={title!r}）")
            raise RuntimeError("没解析到任何推文：页面可能是空号、DOM 变了或被风控，"
                               "请人工开一次该主页核对。")
        return PlatformResult(items=items[:max_items], meta=meta)


PLATFORM = TwitterPlatform()
