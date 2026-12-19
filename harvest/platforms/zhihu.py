"""知乎（zhihu.com）适配器。

思路（第 2 档，真人浏览器）：
- 导航到任意 zhihu.com 页面取得同源环境后，用**页面内 fetch** 调
  `/api/v4/members/<url_token>/answers`（带 credentials，cookie 自动带上，
  绕开签名问题）；
- Python 侧解析 API JSON —— 纯函数，离线可测。
"""

from __future__ import annotations

import json

from ..models import ChallengeDetected, FeedItem, LoginRequired, PlatformResult
from .base import BasePlatform, ScrapeContext

_HOME = "https://www.zhihu.com"

_FETCH_JS = r"""
(async () => {
  const token = %(token)s;
  const limit = %(limit)d;
  const url = `/api/v4/members/${encodeURIComponent(token)}/answers`
            + `?include=data%%5B*%%5D.is_normal%%2Cexcerpt%%2Ccreated_time%%2Cupdated_time`
            + `&offset=0&limit=${limit}&sort_by=created`;
  try {
    const r = await fetch(url, {credentials: 'include',
                                headers: {'x-requested-with': 'fetch'}});
    const body = await r.text();
    return JSON.stringify({status: r.status, body: body.slice(0, 300000),
                           url: location.href, title: document.title});
  } catch (e) {
    return JSON.stringify({status: 0, error: String(e), url: location.href});
  }
})()
"""

#: 当前登录用户是谁 —— 发现流程靠它把「填 url_token」这件事变成零输入
def render_fetch_js(url_token: str, *, limit: int) -> str:
    """填出 answers 的页内 JS。

    知乎 `include=` 里的 `%5B`/`%2C` 是 URL 编码的字面量，而模板用 `%` 格式化填充，
    所以它们在 `_FETCH_JS` 里必须写成 `%%5B`/`%%2C`。写成单个 `%` 会抛
    `not enough arguments for format string`，每个 feed 都在开头就失败，长得像被风控。
    """
    return _FETCH_JS % {"token": json.dumps(url_token, ensure_ascii=False),
                        "limit": int(limit)}


_ME_JS = r"""
(async () => {
  try {
    const r = await fetch('/api/v4/me?include=url_token,name,headline',
                          {credentials: 'include', headers: {'x-requested-with': 'fetch'}});
    const body = await r.text();
    return JSON.stringify({status: r.status, body: body.slice(0, 50000), url: location.href});
  } catch (e) {
    return JSON.stringify({status: 0, error: String(e), url: location.href});
  }
})()
"""

#: 某人关注的人。列表页拿的是 user card，字段可能裹一层 member/target，所以解析侧两种都认
_FOLLOWEES_JS = r"""
(async () => {
  const token = %(token)s;
  const limit = %(limit)d;
  const url = `/api/v4/members/${encodeURIComponent(token)}/followees`
            + `?offset=0&limit=${limit}&order_by=created`;
  try {
    const r = await fetch(url, {credentials: 'include', headers: {'x-requested-with': 'fetch'}});
    const body = await r.text();
    return JSON.stringify({status: r.status, body: body.slice(0, 200000), url: location.href});
  } catch (e) {
    return JSON.stringify({status: 0, error: String(e), url: location.href});
  }
})()
"""


def _api_body(payload: dict) -> tuple[int, dict | list | None]:
    """信封 → (HTTP 状态, 解析后的 body)。body 解析不出来时返回 None，不抛。"""
    status = payload.get("status")
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = 0
    raw = payload.get("body")
    if isinstance(raw, (dict, list)):
        return status, raw
    try:
        return status, json.loads(raw) if isinstance(raw, str) and raw.strip() else None
    except json.JSONDecodeError:
        return status, None


def parse_me_payload(payload: dict) -> dict:
    """`/api/v4/me` 的响应 → `{"url_token","name","headline"}`。

    未登录 / 登录过期 / 结构不认识都返回 `{}` —— 让调用方去区分「没登录」和
    「拿到了但字段对不上」，而不是在这里抛。
    """
    status, body = _api_body(payload if isinstance(payload, dict) else {})
    if status in (401, 403) or not isinstance(body, dict):
        return {}
    if isinstance(body.get("error"), dict):
        return {}
    token = str(body.get("url_token") or "").strip()
    if not token:
        return {}
    return {"url_token": token,
            "name": str(body.get("name") or token).strip(),
            "headline": str(body.get("headline") or "").strip()}


def _person_of(entry: dict) -> dict:
    """user card → `{"url_token","name","headline"}`；认不出人时返回 `{}`。"""
    person = entry.get("member") or entry.get("target") or entry.get("user") or entry
    if not isinstance(person, dict):
        return {}
    token = str(person.get("url_token") or "").strip()
    if not token:
        return {}
    return {"url_token": token,
            "name": str(person.get("name") or token).strip(),
            "headline": str(person.get("headline") or "").strip()}


def parse_followees_payload(payload: dict, *, exclude: tuple[str, ...] = ()) -> list[dict]:
    """`/api/v4/members/<token>/followees` → 人清单，保序去重，跳过认不出的项。

    `exclude` 用来滤掉自己（关注列表里一般没有，但 `--source both` 时会有重复）。
    """
    status, body = _api_body(payload if isinstance(payload, dict) else {})
    if status in (401, 403) or not isinstance(body, dict):
        return []
    data = body.get("data")
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    seen: set[str] = set(exclude)
    for entry in data:
        if not isinstance(entry, dict):
            continue
        person = _person_of(entry)
        token = person.get("url_token")
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(person)
    return out



def parse_answers_payload(payload: dict, *, url_token: str) -> tuple[list[FeedItem], dict]:
    """API 响应 → FeedItem 列表。纯函数，离线可测。"""
    status = payload.get("status")
    if status in (401, 403):
        raise LoginRequired(f"知乎 API 返回 {status}，登录态可能失效")

    try:
        body = payload.get("body")
        body = json.loads(body) if isinstance(body, str) else (body or {})
    except json.JSONDecodeError:
        body = {}

    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code = body["error"].get("code")
        if code in (100, 401):     # 100=未登录, 401=登录过期
            raise LoginRequired(f"知乎 API error.code={code}（{body['error'].get('name')}）")
        if code == 404:
            return [], {"api_status": status, "note": "用户不存在（url_token 错误?）"}
        raise ChallengeDetected(f"知乎 API 错误：{body['error'].get('message')}")

    answers = body.get("data") if isinstance(body, dict) else None
    answers = answers if isinstance(answers, list) else []
    items: list[FeedItem] = []
    seen: set[str] = set()
    for a in answers:
        aid = str(a.get("id") or "")
        q = a.get("question") or {}
        qid = str(q.get("id") or "")
        if not aid or aid in seen:
            continue
        seen.add(aid)
        qtitle = str(q.get("title") or a.get("title") or "").strip()
        excerpt = str(a.get("excerpt") or "").strip()
        items.append(FeedItem(
            guid=f"zhihu:answer:{aid}",
            url=f"https://www.zhihu.com/question/{qid}/answer/{aid}" if qid else f"{_HOME}/answer/{aid}",
            title=qtitle or "(无标题回答)",
            author=url_token,
            published_at=float(a["created_time"]) if a.get("created_time") else None,
            content_text=excerpt,
            content_html=f"<p>{excerpt}</p>" if excerpt else "",
            extra={"kind": "answer", "voteup": a.get("voteup_count")},
        ))
    meta = {"api_status": status, "raw_count": len(answers), "page_url": payload.get("url")}
    return items, meta


class ZhihuPlatform(BasePlatform):
    id = "zhihu"
    name = "知乎"
    domains = ["www.zhihu.com", "zhihu.com"]
    #: z_c0 是真正的登录凭据；d_c0 只是设备号，不能当登录依据
    login_cookie_names = ("z_c0",)
    login_url = "https://www.zhihu.com/signin"
    supported_target_types = ("user",)

    def profile_url(self, target: dict) -> str:
        self.validate_target(target)
        return f"https://www.zhihu.com/people/{target['id']}"

    def fetch(self, ctx: ScrapeContext, target: dict, *, max_items: int = 20) -> PlatformResult:
        self.validate_target(target)
        url_token = str(target["id"])
        # 先保证当前标签页在同源上（取 cookie/防 CORS），再页内 fetch API
        ctx.log(f"[zhihu] 就近打开 {_HOME} 并页内调用 answers API（url_token={url_token}）")
        self._ensure_same_origin(ctx)
        expr = render_fetch_js(url_token, limit=max_items)
        data = self.run_sequence(ctx, [{"do": "eval", "expression": expr}], timeout_s=60)
        raw = data[0].get("result")
        try:
            payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (json.JSONDecodeError, TypeError):
            payload = {"status": 0, "error": "eval 返回不是 JSON"}

        items, meta = parse_answers_payload(payload if isinstance(payload, dict) else {},
                                            url_token=url_token)
        # 知乎登录墙常见形态：API 200 但 data 里全是空 + 指向登录
        if not items and meta.get("api_status") == 200:
            title = str(payload.get("title") or "")
            if "登录" in title or "signin" in str(payload.get("url") or ""):
                raise LoginRequired("知乎页面出现登录墙")
        return PlatformResult(items=items, meta=meta)


    # ---- 自动发现：让人不必手抄 url_token ----

    def whoami(self, ctx: ScrapeContext) -> dict:
        """当前登录账号 -> url_token/name/headline 字典；未登录返回空字典。"""
        self._ensure_same_origin(ctx)
        payload = self._eval_json(ctx, _ME_JS)
        person = parse_me_payload(payload)
        ctx.log(f"[zhihu] /api/v4/me -> {person.get('url_token') or '未登录'}")
        return person

    def followees(self, ctx: ScrapeContext, url_token: str, *, limit: int = 20) -> list[dict]:
        """某人关注的人。登录失效要抛出来，不能假装「他没关注谁」。"""
        self._ensure_same_origin(ctx)
        expr = _FOLLOWEES_JS % {"token": json.dumps(url_token, ensure_ascii=False),
                                "limit": int(limit)}
        payload = self._eval_json(ctx, expr)
        status, _ = _api_body(payload)
        if status in (401, 403):
            raise LoginRequired(f"知乎关注列表返回 {status}，登录态可能失效")
        if status and status >= 400:
            raise ChallengeDetected(f"知乎关注列表返回 HTTP {status}")
        people = parse_followees_payload(payload, exclude=(url_token,))
        ctx.log(f"[zhihu] {url_token} 的关注列表解析出 {len(people)} 人")
        return people

    def _ensure_same_origin(self, ctx: ScrapeContext) -> None:
        """把标签页停在首页：只有同源才能带着 cookie 调站内 API。"""
        self.run_sequence(ctx, [
            {"do": "navigate", "url": _HOME, "wait_until": "domcontentloaded"},
            {"do": "wait_for", "expression": "document.readyState === 'complete'",
             "timeout_s": 15, "optional": True, "continue_on_error": True},
        ], timeout_s=90)
        ctx.sleep(2.0, 4.0)

    @classmethod
    def _eval_json(cls, ctx: ScrapeContext, expr: str) -> dict:
        """跑一段页内 JS，把返回的字符串解成 dict；解不动就按请求失败处理。"""
        data = cls.run_sequence(ctx, [{"do": "eval", "expression": expr}], timeout_s=60)
        raw = data[0].get("result") if data else None
        if isinstance(raw, dict):
            return raw
        try:
            payload = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
        except (json.JSONDecodeError, TypeError):
            return {"status": 0, "error": "not json"}
        return payload if isinstance(payload, dict) else {}


PLATFORM = ZhihuPlatform()
