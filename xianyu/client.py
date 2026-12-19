# -*- coding: utf-8 -*-
"""闲鱼搜索/详情的裸 CDP 采集层（挂在 crawlbase 第 2 档的 9222 端口）。

属于 crawlbase 的一个平台包，与 xiaohongshu / beike 并列。
业务侧（比价、出表）调用本模块，不直接碰 CDP。


为什么不用 Playwright：Playwright 1.63 的 connect_over_cdp 与本机 Edge 153
在握手后卡死（180s 超时），而 crawlbase 自带的 CDPClient 是纯 websocket，实测可用。

能力：
- search(keyword, pages)：导航 → 拦截 `mtop.taobao.idlemtopsearch.pc.search` 响应
  → 点页码控件翻页，每页 30 条，字段直接取自接口（含 soldPrice / area / userNick / 成色标签）。
- detail(item_id)：打开商品页 → 先拦截 `mtop.taobao.idle.pc.detail`，命中 RGV587
  就退回解析原页 DOM（卖家/地区/想要/浏览/成色/品牌/描述都能拿到）。
- 所有请求走同一个已登录的 Edge，不再维护第二份登录态。
"""
from __future__ import annotations

import base64
import json
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))

from tier2_real_browser_cdp.real_browser.cdp import CDPClient, CDPError  # noqa: E402

SEARCH_API = "idlemtopsearch.pc.search"
DETAIL_API = "idle.pc.detail"
LOGIN_HINTS = ("请登录", "扫码登录")
BLOCK_HINTS = ("滑块", "验证一下", "安全验证", "punish", "访问被拒绝", "验证码")


def item_url(item_id: str) -> str:
    """商品链接的唯一拼法，采集/决策/导出都走这里。"""
    return f"https://www.goofish.com/item?id={item_id}"


def short_title(text: str, limit: int = 120) -> str:
    """接口里的 title 常是整段描述：取第一行非价格文本，卡片才不会被撑爆。"""
    for line in str(text or "").splitlines():
        line = re.sub(r"[¥￥]\s*[\d,]+.*$", "", line.strip()).strip()
        if line:
            return line[:limit]
    return ""


def _parse_price(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).replace(",", "").replace(" ", "")
    if "万" in s:
        try:
            return round(float(s.split("万")[0].strip("¥￥")) * 10000, 1)
        except ValueError:
            return None
    try:
        return float(s.strip("¥￥"))
    except ValueError:
        return None


def _dig(node, keys):
    """递归找第一个命中 keys 的值。"""
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, list):
            stack.extend(n)
        elif isinstance(n, dict):
            for k in keys:
                if n.get(k) not in (None, "", []):
                    return n[k]
            stack.extend(v for v in n.values() if isinstance(v, (dict, list)))
    return None


class XianyuCDP:
    def __init__(self, port: int = 9222, timeout: float = 45.0):
        self.cdp = CDPClient(port=port, timeout=timeout).connect()
        self.tab = self.cdp.new_tab("about:blank")
        self.sid = self.cdp.attach(self.tab)
        self.cdp.call("Page.enable", session_id=self.sid)
        self.cdp.call("Network.enable", {}, session_id=self.sid)

    # ---------------- 底层 ----------------
    def _pump(self, seconds: float, api: str) -> list[dict]:
        """边等边取响应体，避免 body 被回收。"""
        out, end = [], time.time() + seconds
        while time.time() < end:
            time.sleep(0.4)
            try:
                self.cdp.evaluate(self.sid, "1")
            except CDPError:
                pass
            for ev in self.cdp.drain_events():
                if ev.get("method") != "Network.responseReceived":
                    continue
                p = ev.get("params") or {}
                url = (p.get("response") or {}).get("url", "")
                if "/h5/mtop." not in url or api not in url:
                    continue
                try:
                    body = self.cdp.call("Network.getResponseBody",
                                         {"requestId": p.get("requestId")}, session_id=self.sid)
                except CDPError:
                    continue
                txt = body.get("body", "")
                if body.get("base64Encoded"):
                    txt = base64.b64decode(txt).decode("utf-8", "ignore")
                try:
                    out.append(json.loads(txt[txt.find("{"):txt.rfind("}") + 1]))
                except ValueError:
                    continue
        return out

    def _text(self, expr: str):
        return self.cdp.evaluate(self.sid, expr)

    def _block_reason(self) -> str | None:
        """登录墙与风控分开报：needs_login 要人去扫码，blocked 要停手冷却。"""
        try:
            body = self._text("document.body.innerText.slice(0,800)") or ""
            url = self._text("location.href") or ""
        except CDPError:
            return None
        if "login" in url or any(w in body for w in LOGIN_HINTS):
            return "needs_login"
        if any(w in body for w in BLOCK_HINTS):
            return "blocked"
        return None

    # ---------------- 搜索 ----------------
    def search(self, keyword: str, pages: int = 2, price=None) -> tuple[list[dict], str]:
        """返回 (商品列表, 状态)。状态 ok / empty / needs_login / blocked。

        price=(lo, hi) 时带闲鱼价格区间筛选，避免只拿到默认排序的高价卡片。
        """
        url = "https://www.goofish.com/search?q=" + quote(keyword, safe="")
        self.cdp.call("Page.navigate", {"url": url}, session_id=self.sid)
        if price:
            time.sleep(2.5)
            self._apply_price(price[0], price[1])
        got = self._items(self._pump(6.5, SEARCH_API))
        reason = self._block_reason()
        if not got and reason:
            return [], reason

        for page in range(2, pages + 1):
            clicked = self._text(f"""(()=>{{const b=[...document.querySelectorAll('[class*="search-pagination-page-box"]')]
                .find(e=>e.textContent.trim()==='{page}'); if(!b) return 'no-box'; b.click(); return 'clicked';}})()""")
            if clicked != "clicked":
                break
            time.sleep(random.uniform(2.5, 4.0))
            fresh = self._items(self._pump(6.0, SEARCH_API))
            known = {i["id"] for i in got}
            fresh = [i for i in fresh if i["id"] not in known]
            if not fresh:
                break
            got.extend(fresh)
            reason = self._block_reason()
            if reason:
                return got, reason
        return got, "ok" if got else "empty"

    def _apply_price(self, lo, hi):
        """在搜索页的价格筛选框里填区间并点确定（闲鱼没有可用的 URL 价格参数）。"""
        fill = """(()=>{
const set=(el,v)=>{const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
  s.call(el,String(v));el.dispatchEvent(new Event('input',{bubbles:true}));
  el.dispatchEvent(new Event('change',{bubbles:true}));};
const title=[...document.querySelectorAll('span[class*="search-select-title"]')]
  .find(e=>e.innerText.trim()==='价格');
if(title) title.click();
const inp=[...document.querySelectorAll('input[class*="search-price-input"]')];
if(inp.length<2) return 'no-input';
set(inp[0], %s); set(inp[1], %s); return 'ok';})()""" % (lo, hi)
        click = """(()=>{
const b=[...document.querySelectorAll('button')].find(b=>{
  if(b.innerText.trim()!=='确定') return false;
  const p=b.parentElement, pp=p&&p.parentElement;
  return (p&&p.innerText.includes('价格'))||(pp&&pp.innerText.includes('价格'));});
if(!b) return 'no-btn'; b.click(); return 'ok';})()"""
        for _ in range(3):
            try:
                if self._text(fill) == "ok":
                    time.sleep(0.4)
                    self.cdp._events.clear()
                    self._text(click)
                    time.sleep(3.0)
                    return True
            except Exception:
                pass
            time.sleep(1.5)
        return False

    @staticmethod
    def _items(payloads: list[dict]) -> list[dict]:
        rec: dict[str, dict] = {}
        for node in _walk(payloads):
            dp = node.get("detailParams") if isinstance(node.get("detailParams"), dict) else node
            iid = str(dp.get("itemId") or "")
            if not iid.isdigit():
                continue
            r = rec.setdefault(iid, {"id": iid, "title": "", "price": None,
                                     "area": None, "seller": None, "tags": ""})
            raw_title = r["title"] or str(dp.get("title") or dp.get("desc") or "")
            r["title_full"] = raw_title.strip()
            r["title"] = short_title(raw_title)
            r["price"] = r["price"] if r["price"] is not None else _parse_price(
                dp.get("soldPrice") or dp.get("price"))
            r["area"] = r["area"] or node.get("area") or dp.get("area")
            r["seller"] = r["seller"] or dp.get("userNick") or node.get("userNick")
            r["tags"] = r["tags"] or _tags(node)
        return [r for r in rec.values() if r["title"] and r["price"] is not None]

    # ---------------- 详情 ----------------
    def detail(self, item_id: str) -> dict:
        """详情接口带风控（RGV587/滑块），接口失败就退回解析商品原页 DOM。

        实测：`mtop.taobao.idle.pc.detail` 常返回 FAIL_SYS_USER_VALIDATE，
        但页面本身仍渲染完整信息（卖家/地区/想要/浏览/成色/描述）。
        只有页面也变成验证页时才返回 {"blocked": True}。
        """
        self.cdp.call("Page.navigate", {"url": item_url(item_id)}, session_id=self.sid)
        payloads = self._pump(5.0, DETAIL_API)
        if payloads:
            node = payloads[0]
            ret = node.get("ret") or []
            if ret and "SUCCESS" in str(ret[0]):
                desc = _dig(node, ("desc", "description", "itemDesc"))
                api = {
                    "source": "api",
                    "desc": str(desc)[:1200] if desc else "",
                    "seller": _dig(node, ("nick", "userNick", "sellerNick")),
                    "seller_id": _dig(node, ("sellerId", "userId")),
                    "credit": _dig(node, ("creditLevel", "zhimaLevel", "sellerCredit")),
                    "want": _dig(node, ("wantCnt", "wantCount", "collectCnt")),
                    "publish": _dig(node, ("gmtCreate", "publishTime", "createTime")),
                    "city": _dig(node, ("city", "area", "location")),
                    "tags": _tags(node),
                }
                # 接口的 desc 有时是活动横幅；等页面渲染完再从 DOM 补齐/纠正
                dom = self._dom_detail(8.0)
                if dom.get("blocked"):
                    return dom
                for key, val in dom.items():
                    if val in (None, ""):
                        continue
                    if key == "desc":
                        if len(str(val)) > len(str(api.get("desc") or "")):
                            api["desc"] = val
                    elif key == "seller" and "*" in str(api.get("seller") or ""):
                        api["seller"] = val          # 接口会把昵称打码，DOM 里是全的
                    elif api.get(key) in (None, ""):
                        api[key] = val
                api["source"] = "api+dom"
                return api
        return self._dom_detail()

    def _dom_detail(self, seconds: float = 9.0) -> dict:
        """从商品原页 DOM 的内联文本里抽详情；页面没渲染完就轮询。"""
        end = time.time() + seconds
        while time.time() < end:
            try:
                raw = self._text("(document.body&&document.body.innerText)||''") or ""
            except CDPError:
                raw = ""
            if raw:
                if any(w in raw for w in ("访问被拒绝", "拖动下方滑块", "验证码拦截")):
                    return {"blocked": True, "ret": ["CAPTCHA"]}
                if any(w in raw for w in ("宝贝不存在", "已下架", "你访问的页面不存在")):
                    return {"removed": True}
                if "人想要" in raw or "浏览" in raw:
                    parsed = _parse_detail_text(raw, self._text("document.title") or "")
                    # 只接受真的像一个商品页的解析结果，避免把推荐位/导航当成详情
                    if parsed.get("seller") or parsed.get("title") or parsed.get("want") is not None:
                        return parsed
            time.sleep(0.8)
        return {}


    def close(self):
        try:
            self.cdp.close_tab(self.tab.id)
        except Exception:
            pass
        self.cdp.close()


def _count(raw: str | None) -> int | None:
    if not raw:
        return None
    s = raw.replace(",", "")
    try:
        return int(float(s.replace("万", "")) * 10000) if "万" in s else int(float(s))
    except ValueError:
        return None


def _attr_value(lines: list[str], label: str) -> str | None:
    """原页把「品牌：」渲染成逐字一行，这里把单个字拼回标签再取下一行。"""
    seq = list(label)
    for i in range(len(lines) - len(seq) - 1):
        if lines[i:i + len(seq)] == seq:
            j = i + len(seq)
            if lines[j] in (":", "：") and j + 1 < len(lines):
                return lines[j + 1]
    return None


def _parse_detail_text(raw: str, page_title: str = "") -> dict:
    """从商品原页 innerText 抽字段；页面结构见 2026-11-09 实测样本。"""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    cut = len(lines)
    for i, line in enumerate(lines):
        if line in ("聊一聊", "立即购买", "为你推荐", "收藏"):
            cut = i
            break
    core = lines[:cut]
    text = "\n".join(core)

    seller = city = publish = None
    for i, line in enumerate(core):
        if line.endswith("来过"):
            publish = line
            if i >= 1:
                city = core[i - 1]
            if i >= 2:
                seller = core[i - 2]
            break

    price = None
    for i, line in enumerate(core):
        if line in ("¥", "￥"):
            buf = ""
            for nxt in core[i + 1:i + 4]:
                if re.fullmatch(r"[\d.]+", nxt):
                    buf += nxt
                else:
                    break
            price = _parse_price(buf) if buf else None
            break

    def first(pattern):
        m = re.search(pattern, text)
        return m.group(1) if m else None

    anchor = next((i for i, l in enumerate(core) if re.fullmatch(r"[\d.]+万?\s*浏览", l)), None)
    title = None
    desc = ""
    if anchor is not None and anchor + 1 < len(core):
        title = core[anchor + 1]
        starts = set()
        for label in ("品牌", "成色", "功能状态"):
            seq = list(label)
            for i in range(len(core) - len(seq) + 1):
                if core[i:i + len(seq)] == seq:
                    starts.add(i)
        end = next((i for i in sorted(starts) if i > anchor + 1), len(core))
        noise = ("以旧换新", "来自「", "满足条件时，买家可退货", "验货宝", "闲鱼小法庭")
        body = [l for l in core[anchor + 2:end]
                if not re.fullmatch(r"[：:，,。.\-—]+", l) and not any(n in l for n in noise)]
        desc = "\n".join(body)

    if not title:
        title = (page_title or "").split("_闲鱼")[0].strip() or None

    return {
        "source": "dom",
        "title": title,
        "desc": desc[:1200],
        "price": price,
        "seller": seller,
        "city": city,
        "publish": None,
        "publish_label": publish,
        "want": _count(first(r"([\d.]+万?)\s*人想要")),
        "views": _count(first(r"([\d.]+万?)\s*浏览")),
        "rate": _count(first(r"好评率\s*(\d+)%")),
        "years": _count(first(r"来闲鱼\s*(\d+)\s*年")),
        "sold": _count(first(r"卖出\s*([\d.]+万?)\s*件")),
        "brand": _attr_value(core, "品牌"),
        "condition": _attr_value(core, "成色"),
        "func_status": _attr_value(core, "功能状态"),
    }


def _walk(payloads):
    stack = list(payloads)
    while stack:
        n = stack.pop()
        if isinstance(n, list):
            stack.extend(n)
        elif isinstance(n, dict):
            dp = n.get("detailParams")
            if str(n.get("itemId") or "").isdigit() or (
                    isinstance(dp, dict) and str(dp.get("itemId") or "").isdigit()):
                yield n
            stack.extend(v for v in n.values() if isinstance(v, (dict, list)))


def _tags(node) -> str:
    tags = []
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, list):
            stack.extend(n)
        elif isinstance(n, dict):
            data = n.get("data")
            if isinstance(data, dict) and data.get("content"):
                tags.append(str(data["content"])[:12])
            stack.extend(v for v in n.values() if isinstance(v, (dict, list)))
    seen, out = set(), []
    for t in tags:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return " / ".join(out[:4])
