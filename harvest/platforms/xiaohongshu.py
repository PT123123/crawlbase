"""小红书（xiaohongshu.com）适配器。

思路（第 2 档，真人浏览器）：
- 目标页是用户主页 https://www.xiaohongshu.com/user/profile/<id>；
- 页面数据在 window.__INITIAL_STATE__ 里，用一段防御性的 JS 漫游器把
  「长得像笔记」的对象收集出来（站方字段常变，靠结构特征而不是固定路径）；
- Python 侧只做解析与成条 —— 这部分是离线可测的（parse_note_objects）。
"""

from __future__ import annotations

import json

from ..models import ChallengeDetected, FeedItem, PlatformResult
from .base import BasePlatform, ScrapeContext, parse_iso8601

#: 站方把笔记藏在不固定的路径里，按「结构特征」收集：有 id + 有标题文本
_WALKER_JS = r"""
(() => {
  const out = [];
  const seen = new Set();
  function walk(v, depth) {
    if (!v || depth > 9) return;
    if (Array.isArray(v)) { for (const x of v) walk(x, depth + 1); return; }
    if (typeof v !== 'object') return;
    if (seen.has(v)) return;
    seen.add(v);
    const nid = v.noteId != null ? v.noteId : (v.id != null && v.type ? v.id : null);
    const title = v.displayTitle != null ? v.displayTitle : v.title;
    if (nid != null && typeof title === 'string' && title.length) {
      const cover = v.cover || {};
      out.push({
        id: String(nid),
        title: title,
        type: v.type || null,
        time: v.time != null ? v.time : (v.publishTime != null ? v.publishTime : null),
        cover: cover.url || cover.urlDefault || cover.urlPre || null,
        user: v.user ? (v.user.nickname || v.user.nickName || v.user.name || null) : null,
        xsec: v.xsec_token || v.xsecToken || null,
        likes: (v.interactInfo && (v.interactInfo.likedCount != null
                 ? v.interactInfo.likedCount : null)) || null,
      });
    }
    for (const k of Object.keys(v)) walk(v[k], depth + 1);
  }
  walk(window.__INITIAL_STATE__, 0);
  return JSON.stringify({items: out.slice(0, 80), url: location.href, title: document.title});
})()
"""


def _plain(value, *keys: str) -> str:
    """漫游器通常已给字符串；兼容站方返回 dict 的情况（如 {"nickname": ...}）。"""
    if value is None:
        return ""
    if isinstance(value, dict):
        for k in keys:
            if value.get(k):
                return str(value[k])
        return ""
    return str(value)


def parse_note_objects(payload: dict, *, user_home: str) -> tuple[list[FeedItem], dict]:
    """JS 漫游器产出 → FeedItem 列表。纯函数，离线可测。"""
    notes = payload.get("items") or []
    items: list[FeedItem] = []
    seen_ids: set[str] = set()
    for n in notes:
        nid = str(n.get("id") or "").strip()
        if not nid or nid in seen_ids:
            continue
        seen_ids.add(nid)
        xsec = n.get("xsec")
        # 新版链接需要 xsec_token 才能直达；没有 token 也给链接（可能跳主页，但 guid 稳定）
        url = f"https://www.xiaohongshu.com/explore/{nid}"
        if xsec:
            url += f"?xsec_token={xsec}&xsec_source=pc_user"
        ts = n.get("time")
        if isinstance(ts, (int, float)) and ts > 10**12:
            ts = ts / 1000.0
        elif not isinstance(ts, (int, float)):
            ts = parse_iso8601(str(ts) if ts else None)
        items.append(FeedItem(
            guid=f"xhs:note:{nid}",
            url=url,
            title=_plain(n.get("title")).strip() or "(无标题笔记)",
            author=_plain(n.get("user"), "nickname", "nickName", "name"),
            published_at=ts,
            content_text=_plain(n.get("title")).strip(),
            image_url=_plain(n.get("cover"), "url", "urlDefault", "urlPre"),
            extra={"kind": _plain(n.get("type")) or "note", "likes": n.get("likes")},
        ))
    meta = {"page_url": payload.get("url"), "page_title": payload.get("title"),
            "raw_count": len(notes)}
    return items, meta


class XiaohongshuPlatform(BasePlatform):
    id = "xiaohongshu"
    name = "小红书"
    domains = ["www.xiaohongshu.com", "xiaohongshu.com"]
    login_cookie_names = ("web_session",)
    login_url = "https://www.xiaohongshu.com/explore"
    supported_target_types = ("user",)

    def profile_url(self, target: dict) -> str:
        self.validate_target(target)
        return f"https://www.xiaohongshu.com/user/profile/{target['id']}"

    def fetch(self, ctx: ScrapeContext, target: dict, *, max_items: int = 20) -> PlatformResult:
        url = self.profile_url(target)
        ctx.log(f"[xiaohongshu] 打开 {url}")
        results = self.run_sequence(ctx, [
            {"do": "navigate", "url": url, "wait_until": "domcontentloaded"},
            {"do": "wait_for", "expression": "!!window.__INITIAL_STATE__",
             "timeout_s": 20, "optional": True, "continue_on_error": True},
        ], timeout_s=120)
        ctx.sleep(2.0, 5.0)      # 像人扫一眼页面再动手
        data = self.run_sequence(ctx, [{"do": "eval", "expression": _WALKER_JS}], timeout_s=60)
        raw = data[0].get("result")
        try:
            payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (json.JSONDecodeError, TypeError):
            payload = {}
        items, meta = parse_note_objects(payload if isinstance(payload, dict) else {},
                                         user_home=url)

        # 漫游器空手而归：要么页面结构变了，要么被风控墙了。宁可停也不硬试。
        if not items:
            title = str((payload or {}).get("title") or "")
            if any(k in title for k in ("验证", "安全确认", "访问过于频繁")):
                raise ChallengeDetected(f"小红书疑似风控页（title={title!r}）")
            raise RuntimeError(
                f"没解析到任何笔记（raw_count={meta['raw_count']}）。"
                "可能是 __INITIAL_STATE__ 结构变化或登录态失效，请人工开一次页面核对。")
        return PlatformResult(items=items[:max_items], meta=meta)


PLATFORM = XiaohongshuPlatform()
