"""第五档的动作实现。"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from common.envelope import Request, Result
from common.errors import BadRequest, CrawlError
from common.registry import REPO_ROOT

from . import engines as eng
from .rate import Pacer, pmap
from .session import CookieStore

TIER_DIR = REPO_ROOT / "tier5_protocol"

_TEXT_CT_MARKERS = ("text/", "json", "xml", "javascript", "x-www-form-urlencoded", "csv")


def _ext_for(headers: dict[str, str], url: str) -> str:
    ctype = headers.get("content-type", "").lower()
    if "json" in ctype:
        return ".json"
    if "html" in ctype:
        return ".html"
    if "xml" in ctype:
        return ".xml"
    if "csv" in ctype:
        return ".csv"
    if any(m in ctype for m in _TEXT_CT_MARKERS):
        return ".txt"
    suffix = Path(url.split("?")[0]).suffix
    return suffix if 0 < len(suffix) <= 6 else ".bin"


def _open_session(req: Request) -> CookieStore | None:
    sid = req.param("session")
    if not sid:
        return None
    return CookieStore.open(str(sid), proxy=req.param("proxy"))


def _do_one(req: Request, *, url: str, overrides: dict[str, Any] | None = None,
            store: CookieStore | None = None, base_engine: eng.BaseEngine | None = None) -> dict[str, Any]:
    """执行单个请求，返回紧凑的结果 dict（含 artifact 信息）。"""
    ov = overrides or {}
    pick = lambda k, d=None: ov.get(k, req.param(k, d))  # noqa: E731

    method = str(pick("method", "GET")).upper()
    headers = dict(pick("headers") or {})
    referer = pick("referer")
    if referer:
        headers.setdefault("Referer", str(referer))
    proxy = pick("proxy")
    impersonate = pick("impersonate") or eng.DEFAULT_IMPERSONATE
    timeout = float(pick("timeout_s", 30) or 30)
    max_body = int(pick("max_body_bytes", 8 * 1024 * 1024) or 8 * 1024 * 1024)
    retries = int(pick("retries", 1) or 0)

    engine = base_engine or eng.get_engine(
        eng.pick_engine(pick("engine")),
        proxy=proxy,
        default_headers=(store.headers if store else None),
    )

    json_body = ov.get("json", pick("json"))
    body = ov.get("body", pick("body"))
    if isinstance(body, (dict, list)) and json_body is None:
        json_body = body
        body = None

    cookies = None
    if store:
        cookies = store.as_dict(url)
        if pick("cookies"):
            cookies.update({str(k): str(v) for k, v in (pick("cookies") or {}).items()})
    elif pick("cookies"):
        cookies = {str(k): str(v) for k, v in (pick("cookies") or {}).items()}

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            t0 = time.monotonic()
            res = engine.request(
                method,
                url,
                headers=headers or None,
                params=pick("params"),
                body=body,
                json_body=json_body,
                cookies=cookies,
                impersonate=impersonate,
                timeout=timeout,
                max_body_bytes=max_body,
                allow_redirects=bool(pick("allow_redirects", True)),
            )
            res.elapsed_ms = int((time.monotonic() - t0) * 1000)
            if store:
                store.update_from_response(res.set_cookie, res.url)
            return res.summary(include_text=True, max_text=int(pick("max_text", 2000) or 2000)) | {"_result": res}
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                time.sleep(min(2.0 ** attempt * 0.5, 5.0))
    raise CrawlError(f"请求失败（重试 {retries} 次后）：{type(last_exc).__name__}: {last_exc}",
                     code="CONNECT_FAILED")


def _save_body(res: eng.EngineResult, req: Request, res_obj: Result, *, tag: str = "") -> None:
    out_dir = req.out_dir(TIER_DIR)
    ext = _ext_for(res.headers, res.url)
    digest = hashlib.sha1(res.url.encode("utf-8")).hexdigest()[:10]
    fname = f"{tag or 'fetch'}_{digest}{ext}"
    path = out_dir / fname
    path.write_bytes(res.body)
    res_obj.add_artifact(path, kind="body", url=res.url, content_type=res.headers.get("content-type"))


# --------------------------------------------------------------------------- #
# actions
# --------------------------------------------------------------------------- #

def act_fetch(req: Request, res_obj: Result) -> None:
    url = str(req.require("url"))
    store = _open_session(req)
    result = _do_one(req, url=url, store=store)
    engine_result: eng.EngineResult = result.pop("_result")
    res_obj.set_engine(engine_result.engine)
    if store:
        store.save()
        result["session"] = {"id": store.id, "cookies": len(store.cookies)}

    if req.param("save_body", True):
        _save_body(engine_result, req, res_obj)

    data = dict(result)
    data["ok_status"] = 200 <= engine_result.status < 400
    # 轻量 WAF/挑战页识别，方便上游决定要不要升档
    data["suspicion"] = _suspect(engine_result)
    res_obj.data = data


def act_fetch_batch(req: Request, res_obj: Result) -> None:
    raw_urls = req.require("urls")
    if not isinstance(raw_urls, list) or not raw_urls:
        raise BadRequest("urls 必须是非空数组")

    store = _open_session(req)
    base_engine = eng.get_engine(
        eng.pick_engine(req.param("engine")),
        proxy=req.param("proxy"),
        default_headers=(store.headers if store else None),
    )
    pacer = Pacer(float(req.param("delay_s", 0) or 0), float(req.param("jitter_s", 0) or 0))
    concurrency = int(req.param("concurrency", 4) or 4)
    save_body = bool(req.param("save_body", True))

    def job(item: Any) -> dict[str, Any]:
        if isinstance(item, str):
            url, ov = item, {}
        elif isinstance(item, dict) and "url" in item:
            url, ov = str(item["url"]), {k: v for k, v in item.items() if k != "url"}
        else:
            raise BadRequest(f"urls 元素必须是字符串或含 url 的对象，收到 {type(item).__name__}")
        return _do_one(req, url=url, overrides=ov, store=store, base_engine=base_engine)

    results = pmap(job, raw_urls, concurrency=concurrency, pacer=pacer,
                   stop_on_error=bool(req.param("stop_on_error", False)))

    ok_count = 0
    items: list[dict] = []
    for r in results:
        if r.get("ok"):
            payload = dict(r["value"])
            engine_result: eng.EngineResult = payload.pop("_result")
            if save_body:
                _save_body(engine_result, req, res_obj, tag="batch")
            payload["suspicion"] = _suspect(engine_result)
            payload["index"] = r["index"]
            items.append(payload)
            ok_count += 1
        else:
            items.append({"index": r["index"], "error": r["error"]})

    if store:
        store.save()
    res_obj.set_engine(base_engine.name)
    res_obj.data = {
        "total": len(items),
        "ok": ok_count,
        "failed": len(items) - ok_count,
        "results": items,
    }


def act_probe(req: Request, res_obj: Result) -> None:
    """快速探测：状态码 + 关键响应头 + 服务端特征。"""
    url = str(req.require("url"))
    store = _open_session(req)
    engine = eng.get_engine(eng.pick_engine(req.param("engine")), proxy=req.param("proxy"))
    res = engine.request(
        "GET",
        url,
        headers=req.param("headers"),
        impersonate=req.param("impersonate") or eng.DEFAULT_IMPERSONATE,
        timeout=float(req.param("timeout_s", 15) or 15),
        max_body_bytes=64 * 1024,
    )
    if store:
        store.update_from_response(res.set_cookie, res.url)
        store.save()
    res_obj.set_engine(res.engine)
    hdrs = res.headers
    res_obj.data = {
        "status": res.status,
        "url": res.url,
        "server": hdrs.get("server"),
        "via": hdrs.get("via"),
        "cf_ray": hdrs.get("cf-ray"),
        "cf_mitigated": hdrs.get("cf-mitigated"),
        "x_powered_by": hdrs.get("x-powered-by"),
        "content_type": hdrs.get("content-type"),
        "content_length": hdrs.get("content-length"),
        "elapsed_ms": res.elapsed_ms,
        "impersonate": res.impersonate,
        "suspicion": _suspect(res),
        "headers": hdrs,
    }


def act_impersonate_targets(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("curl_cffi")
    res_obj.data = {
        "targets": eng.list_impersonate_targets(),
        "default": eng.DEFAULT_IMPERSONATE,
        "available_engines": eng.available_engines(),
    }


def act_session_open(req: Request, res_obj: Result) -> None:
    sid = str(req.require("session"))
    store = CookieStore.open(sid, proxy=req.param("proxy"), headers=req.param("headers") or {})
    warmup = req.param("warmup_url")
    if warmup:
        engine = eng.get_engine(eng.pick_engine(req.param("engine")), proxy=store.proxy,
                                default_headers=store.headers)
        r = engine.request("GET", str(warmup), impersonate=req.param("impersonate") or eng.DEFAULT_IMPERSONATE,
                           timeout=float(req.param("timeout_s", 30) or 30))
        store.update_from_response(r.set_cookie, r.url)
        res_obj.data["warmup"] = {"status": r.status, "url": r.url, "set_cookie": len(r.set_cookie)}
    store.save()
    res_obj.set_engine("session")
    res_obj.data = {
        "session": sid,
        "path": str(store.path),
        "cookies": len(store.cookies),
        **(res_obj.data or {}),
    }


def act_session_close(req: Request, res_obj: Result) -> None:
    sid = str(req.require("session"))
    store = CookieStore.open(sid)
    res_obj.set_engine("session")
    res_obj.data = {"session": sid, "deleted": store.delete()}


def act_session_list(req: Request, res_obj: Result) -> None:
    res_obj.set_engine("session")
    res_obj.data = {"sessions": CookieStore.list_sessions()}


def act_session_show(req: Request, res_obj: Result) -> None:
    sid = str(req.require("session"))
    store = CookieStore.open(sid)
    res_obj.set_engine("session")
    res_obj.data = {
        "session": sid,
        "proxy": store.proxy,
        "headers": store.headers,
        "cookies": [
            {k: v for k, v in c.items() if k != "value"} | {"value_len": len(str(c.get("value", "")))}
            for c in store.export()
        ],
    }


# --------------------------------------------------------------------------- #

_CHALLENGE_MARKERS = (
    "just a moment",
    "cf-challenge",
    "cf_chl_",
    "attention required",
    "enable javascript and cookies to continue",
    "checking your browser",
    "ddos protection by",
    "captcha",
    "hcaptcha",
    "recaptcha",
    "geo.captcha-delivery",
    "px-captcha",
    "请开启javascript",
    "请稍候",
    "正在验证",
)


def _suspect(res: eng.EngineResult) -> dict[str, Any]:
    """判断「这次抓取结果像不像是被挡了」，让上层决定是否升档。"""
    reasons: list[str] = []
    score = 0
    if res.status in (401, 403, 429, 503):
        reasons.append(f"status={res.status}")
        score += 2 if res.status in (403, 429) else 1
    server = (res.headers.get("server") or "").lower()
    if "cloudflare" in server or res.headers.get("cf-ray"):
        reasons.append("cloudflare")
        score += 1
    if res.headers.get("cf-mitigated"):
        reasons.append("cf-mitigated")
        score += 3
    if res.headers.get("x-datadome") or "datadome" in (res.headers.get("set-cookie") or ""):
        reasons.append("datadome")
        score += 3
    head = res.body[:8192].decode("utf-8", errors="ignore").lower()
    for m in _CHALLENGE_MARKERS:
        if m in head:
            reasons.append(f"marker:{m}")
            score += 2
            break
    if not res.body:
        reasons.append("empty-body")
        score += 1
    return {"blocked_likely": score >= 2, "score": score, "reasons": reasons}
