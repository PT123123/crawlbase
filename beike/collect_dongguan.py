"""Collect public Beike listings through Desktop/crawlbase's Patchright bridge.

Uses crawlbase's own venv; no HTTP cookie export, CAPTCHA solving or fallback.
"""
from __future__ import annotations

import argparse
import csv
import contextlib
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

ROOT = Path(os.environ.get("HOUSING_ROOT") or Path.cwd()).resolve()
CRAWLBASE = Path(__file__).resolve().parents[1]
if str(CRAWLBASE) not in sys.path:
    sys.path.insert(0, str(CRAWLBASE))
from tier3_stealth_browser.stealth.engines import make_session

BASE = "https://dg.ke.com/ershoufang/"
CITY_SLUG = "dongguan"
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
FILTERS = {"city": "东莞", "propertyType": "普通住宅", "maxTotalPriceYuan": 500000,
           "maxPriceInclusive": True, "elevator": None, "minAreaSqm": None}


def dump(file, value):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


STATE_LABELS = {
    "initializing": "初始化采集任务", "opening_browser": "打开可见 Edge",
    "waiting_login": "等待登录", "waiting_verification": "等待人工验证",
    "navigating": "打开房源结果页", "capturing": "保存页面证据",
    "checking_page": "检查验证状态与筛选", "verifying_filters": "确认筛选条件",
    "saving": "保存房源和检查点", "collecting": "准备采集下一页",
    "paused": "采集已暂停", "complete": "采集完成", "partial": "本批采集结束",
    "blocked": "需要登录或验证", "error": "采集异常",
}


def set_state(run, state, message=None, **details):
    """Persist transitions consumed by the housing collection console."""
    path = run / "state.json"
    try:
        machine = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        machine = {}
    now = datetime.now(SHANGHAI).isoformat()
    label = STATE_LABELS.get(state, state)
    event = {"state": state, "label": label, "message": message or label, "at": now, **details}
    history = machine.get("history", [])
    if not history or any(history[-1].get(key) != value for key, value in event.items() if key != "at"):
        history = (history + [event])[-80:]
    machine.update({"state": state, "label": label, "message": event["message"],
                    "updatedAt": now, "history": history, **details})
    dump(path, machine)


def wait_if_paused(run, session):
    control_path = run / "control.json"
    announced = False
    while control_path.exists():
        try:
            control = json.loads(control_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            break
        if control.get("status") != "paused":
            if announced:
                set_state(run, control.get("resumeState") or "collecting", "已从暂停状态恢复")
            return
        if not announced:
            try:
                machine = json.loads((run / "state.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                machine = {}
            control["resumeState"] = machine.get("state", "collecting")
            dump(control_path, control)
            set_state(run, "paused", "控制台请求暂停；Edge 窗口保持打开")
            announced = True
        time.sleep(1)


def classify_gate(url, title, text):
    host = urlparse(url).hostname or ""
    if host == "clogin.ke.com" or title.strip() == "登录":
        return "login", None
    if any(marker in text for marker in ("点击按钮开始验证", "点击验证", "单击开始验证")):
        return "verification", "click"
    if host == "hip.ke.com" or "captcha" in url.lower() or re.search(r"人机验证|安全验证|访问过于频繁|验证码", text):
        return "verification", "captcha"
    if re.search(r"请完成验证|需要验证身份|安全校验", text):
        return "verification", "unknown"
    return None, None


def parse_page(html, url):
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    host = urlparse(url).hostname or ""
    title = soup.title.get_text(strip=True) if soup.title else ""
    blocked = None
    # crawlbase's generic English marker scan misses 人机验证. Never trust ok:true alone.
    expected_host = urlparse(BASE).hostname
    gate, verification_type = classify_gate(url, title, text)
    if gate == "verification" and verification_type == "click":
        blocked = "click_verification_required"
    elif gate == "verification":
        blocked = "captcha_required"
    elif gate == "login":
        blocked = "login_required"
    elif host != expected_host:
        blocked = "unexpected_redirect"
    links = []
    for a in soup.select("a[href]"):
        href = urljoin(url, a["href"])
        if urlparse(href).hostname == urlparse(BASE).hostname and urlparse(href).path.startswith("/ershoufang/"):
            links.append({"text": a.get_text(" ", strip=True), "url": href,
                          "selected": any(c in {"selected", "on", "active", "checked"} for c in a.get("class", []))})
    selected = {a["text"] for a in links if a["selected"]}
    # Beike commonly exposes filter links without a selected class. Its filter tokens in the
    # current route are stable evidence (sf1=ordinary residential, p1=below 500k).
    route = urlparse(url).path.strip("/").split("/")
    listing_route = "/".join(route[1:]) if len(route) > 1 and route[0] == "ershoufang" else ""
    if "sf1" in listing_route:
        selected.add("普通住宅")
    if re.search(r"p1(?:$|[^0-9])", listing_route):
        selected.add("50万以下")
    # Validate both the site's selected filters and each card's numerical price.
    filters_ok = {"普通住宅", "50万以下"}.issubset(selected)
    count_el = soup.select_one(".resultDes .total span, h2.total span")
    total = int(re.sub(r"\D", "", count_el.get_text()) or 0) if count_el else None
    rows, rejected = [], []
    for rank, card in enumerate(soup.select(".sellListContent > li"), 1):
        anchor = card.select_one(".title a[href]")
        if not anchor:
            continue  # advertisements and recommendation widgets
        href = urljoin(url, anchor["href"])
        listing_id = re.search(r"/ershoufang/(\d+)\.html", href)
        info = card.select_one(".houseInfo")
        position = card.select_one(".positionInfo")
        price = card.select_one(".totalPrice span")
        unit = card.select_one(".unitPrice")
        community = position.select_one("a") if position else None
        raw = info.get_text(" ", strip=True) if info else ""
        area = re.search(r"([\d.]+)\s*(?:平米|㎡|m²)", raw)
        amount = re.search(r"[\d.]+", price.get_text()) if price else None
        unit_amount = re.search(r"[\d,]+", unit.get_text()) if unit else None
        total_yuan = round(float(amount[0]) * 10000) if amount else 0
        area_sqm = float(area[1]) if area else 0
        unit_yuan = int(unit_amount[0].replace(",", "")) if unit_amount else 0
        reason = None
        if not listing_id or not community or area_sqm <= 0 or total_yuan <= 0 or unit_yuan <= 0:
            reason = "missing_or_invalid_fields"
        elif total_yuan > FILTERS["maxTotalPriceYuan"]:
            reason = "over_budget_or_recommendation"
        elif abs(total_yuan / area_sqm - unit_yuan) / unit_yuan > .02:
            reason = "price_area_mismatch"
        if reason:
            rejected.append({"url": href, "reason": reason, "raw": card.get_text(" ", strip=True)})
            continue
        floor = card.select_one(".positionInfo")
        rooms = re.search(r"(\d+)室(\d+)厅", raw)
        rows.append({"platform": "贝壳", "city": FILTERS["city"], "listingId": listing_id[1], "url": href,
                     "title": anchor.get_text(" ", strip=True), "community": community.get_text(strip=True),
                     "positionInfo": floor.get_text(" ", strip=True) if floor else None,
                     "rawHouseInfo": raw, "areaSqm": area_sqm, "totalPriceYuan": total_yuan,
                     "unitPriceYuanSqm": unit_yuan, "bedrooms": int(rooms[1]) if rooms else None,
                     "livingRooms": int(rooms[2]) if rooms else None,
                     "elevator": None, "propertyTypeEvidence": "列表页普通住宅筛选；尚未逐套核对产权",
                     "availability": "页面挂牌快照，未联系确认", "sourceUrl": url, "pagePosition": rank})
    if total is not None:
        rows = rows[:total]
    return {"url": url, "title": title, "blocked": blocked, "verificationType": verification_type,
            "selectedFilters": sorted(selected),
            "filtersVerified": filters_ok, "displayedTotal": total,
            "rows": rows, "rejected": rejected, "links": links}


def bridge(args, action, params, folder):
    request = {"protocol": "crawlbase/1", "action": action, "params": {
        "engine": "patchright", "headless": False, "browser": "edge",
        "user_data_dir": str(args.profile), "timeout_s": 30, **params},
        "artifacts_dir": str(folder.resolve())}
    request_file = folder / "request.json"
    dump(request_file, request)
    python = args.crawlbase / ".venv" / "Scripts" / "python.exe"
    proc = subprocess.run([str(python), str(args.crawlbase / "bridge.py"), "3", action,
                           "--request", str(request_file)], capture_output=True, encoding="utf-8",
                          errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=700 if action == "wait_for_human" else 100)
    (folder / "stderr.txt").write_text(proc.stderr, encoding="utf-8")
    response = json.loads(proc.stdout)
    dump(folder / "response.json", response)
    if not response.get("ok"):
        raise RuntimeError(json.dumps(response.get("error"), ensure_ascii=False))
    return response


def wait_for_filtered_page(session, args, folder, target_url=None):
    """Wait in the already-visible persistent Edge window for a filtered Beike page.

    Reuse the collection session so the page the user verifies is the same page later
    parsed by the collector. Keep the window alive between pagination requests.
    """
    deadline = time.monotonic() + 4 * 3600
    site_host = urlparse(BASE).hostname
    target_url = target_url or BASE + "sf1/"
    target_path = urlparse(target_url).path.rstrip("/")
    session.navigate(target_url, wait_until="domcontentloaded")
    set_state(args.output, "waiting_login", "等待贝壳登录或人工完成页面验证", pageUrl=target_url)
    print(f"Edge窗口已打开贝壳页面 {target_url}；请在此窗口完成登录/验证。等待最多4小时。", flush=True)
    while time.monotonic() < deadline:
        wait_if_paused(args.output, session)
        try:
            probe = json.loads(session.eval("JSON.stringify({url:location.href,title:document.title||'',text:document.body?.innerText||'',"
                                             "ready:location.hostname===" + json.dumps(site_host)
                                             + "&&location.pathname.replace(/\\/$/,'')===" + json.dumps(target_path)
                                             + "&&!!document.querySelector('.sellListContent')})"))
            gate, verification_type = classify_gate(probe["url"], probe["title"], probe["text"])
            if gate:
                set_state(args.output, "waiting_login" if gate == "login" else "waiting_verification",
                          "等待贝壳账号登录" if gate == "login" else "等待本人完成贝壳验证",
                          pageUrl=probe["url"], verificationType=verification_type)
            if probe["ready"] and gate is None:
                break
        except Exception:
            # SSO and challenge flows navigate across origins; leave the same window open.
            pass
        time.sleep(2)
    else:
        raise TimeoutError("等待普通住宅筛选页超过4小时")
    html = session.content()
    current_url = session.eval("location.href")
    page = parse_page(html, current_url)
    page["capturedAt"] = datetime.now(SHANGHAI).isoformat()
    page["url"] = current_url
    if page["blocked"] or urlparse(current_url).hostname != site_host:
        raise RuntimeError(f"筛选页状态未通过校验: {page['blocked'] or current_url}")
    dump(folder / "manual-login-page.json", page)
    (folder / "manual-login-page.html").write_text(html, encoding="utf-8")
    (folder / "manual-login-page.png").write_bytes(session.screenshot(full_page=False))
    # Keep authentication cookies beside the ignored persistent profile, not in shareable captures.
    state_path = args.profile / f"beike-{CITY_SLUG}-auth.json"
    session.save_state(state_path)
    print(f"筛选页已加载，登录态已保存：{state_path}", flush=True)


def navigate_with_retries(session, url, wait_until="domcontentloaded"):
    """Retry brief network changes while keeping the same visible browser session."""
    for attempt in range(3):
        try:
            return session.navigate(url, wait_until=wait_until)
        except Exception as exc:
            message = str(exc).lower()
            transient = any(marker in message for marker in
                            ("err_network_changed", "err_connection_reset", "err_connection_closed", "timed out"))
            if not transient or attempt == 2:
                raise
            delay = 4 * (attempt + 1)
            print(f"短暂网络错误，{delay}秒后重试 {url}（{attempt + 1}/2）", flush=True)
            time.sleep(delay)


def collect(args):
    run = args.output
    run.mkdir(parents=True, exist_ok=True)
    pages, unique = [], {}
    merged_from = [Path(p).resolve() for p in getattr(args, "merge_from", [])]
    for source in merged_from:
        previous = json.loads(source.read_text(encoding="utf-8"))
        if previous.get("filters") != FILTERS:
            raise ValueError(f"合并来源筛选条件不匹配：{source}")
        pages.extend(previous.get("pages", []))
        for row in previous.get("listings", []):
            unique.setdefault(str(row["listingId"]), row)
    batch_page_offset = len(pages)
    challenge_retries = set()
    start_page = getattr(args, "start_page", 1)
    districts = json.loads(args.district_file.read_text(encoding="utf-8")) if getattr(args, "district_file", None) else []
    district_index = 0
    district_results = []
    district_ids = set()
    district_total = None
    status = "starting"
    set_state(run, "initializing", "创建检查点并启动采集器", status=status)
    dump(run / "checkpoint.json", {"filters": FILTERS, "status": status,
         "listingCount": len(unique), "mergedFrom": [str(path) for path in merged_from],
         "pages": [{k: v for k, v in p.items() if k not in {"rows", "links"}} for p in pages],
         "listings": sorted(unique.values(), key=lambda r: (r["totalPriceYuan"], -r["areaSqm"])),
         "districtResults": district_results})
    if getattr(args, "start_url", None):
        next_url = args.start_url
    elif districts:
        next_url = districts[0]["url"]
    else:
        next_url = BASE if start_page == 1 else f"{BASE}pg{start_page}sf1p1"
    # Use one persistent, headed Patchright Edge window for the entire batch.
    # The generic crawlbase `grab` action intentionally closes its browser per request,
    # which makes CAPTCHA handoff and visible verification unreliable for this workflow.
    session = make_session("patchright", timeout=30)
    try:
        set_state(run, "opening_browser", "启动可见 Edge 与 Patchright 会话", status=status)
        session.launch(headless=False, browser_prefer="edge", user_data_dir=str(args.profile))
        if args.login:
            wait_for_filtered_page(session, args, run / "manual-login")
    except Exception as exc:
        with contextlib.suppress(Exception):
            session.close()
        status = "login_wait_failed"
        set_state(run, "error", f"登录或首次验证阶段失败：{exc}", status=status, errorType=type(exc).__name__)
        dump(run / "error.json", {"type": type(exc).__name__, "message": str(exc)})
        result = {"filters": FILTERS, "status": status, "listingCount": len(unique),
                  "pages": pages, "listings": sorted(unique.values(), key=lambda r: (r["totalPriceYuan"], -r["areaSqm"]))}
        dump(run / "listings.json", result)
        print(json.dumps({"status": status, "listingCount": len(unique), "output": str(run),
                          "error": str(exc)}, ensure_ascii=False), flush=True)
        return 1
    try:
        # Each result page can need one human CAPTCHA pass plus its successful retry.
        # Reserve up to two requests per verified page so challenges do not truncate a batch.
        for request_number in range(1, args.max_pages * 2 + 4):
            wait_if_paused(run, session)
            folder = run / f"request-{request_number:03d}"
            set_state(run, "navigating", "打开房源结果页", status=status,
                      requestNumber=request_number, pageUrl=next_url)
            print(f"采集 {next_url}", flush=True)
            folder.mkdir(parents=True, exist_ok=True)
            dump(folder / "request.json", {"engine": "patchright", "headless": False,
                 "browser": "edge", "url": next_url, "user_data_dir": str(args.profile)})
            navigate_with_retries(session, next_url)
            time.sleep(2)
            set_state(run, "capturing", "读取页面内容和截图", requestNumber=request_number, pageUrl=next_url)
            current_url = session.eval("location.href")
            html = session.content()
            (folder / "content.html").write_text(html, encoding="utf-8")
            screenshot_path = folder / "screenshot.png"
            screenshot_path.write_bytes(session.screenshot(full_page=False))
            page = parse_page(html, current_url)
            page["capturedAt"] = datetime.now(SHANGHAI).isoformat()
            page["htmlSha256"] = hashlib.sha256(html.encode()).hexdigest()
            page["evidence"] = [str(screenshot_path)]
            dump(folder / "parsed.json", page)
            pages.append(page)
            set_state(run, "checking_page", "检查登录、验证码和筛选条件",
                      requestNumber=request_number, pageUrl=current_url,
                      blocked=page["blocked"], filtersVerified=page["filtersVerified"],
                      pageListingCount=len(page["rows"]))
            if page["blocked"]:
                if page["blocked"] == "captcha_required" and args.login and next_url not in challenge_retries:
                    challenge_retries.add(next_url)
                    set_state(run, "waiting_verification", "检测到验证，等待本人完成后重试",
                              requestNumber=request_number, pageUrl=next_url, verificationType="captcha")
                    wait_for_filtered_page(session, args, run / "manual-verification" / f"page-{request_number:03d}", next_url)
                    time.sleep(random.uniform(5, 8))
                    continue
                status = page["blocked"]
                set_state(run, "blocked", "采集暂停：页面需要人工登录或验证",
                          status=status, requestNumber=request_number, pageUrl=current_url)
                break
            if not page["filtersVerified"]:
                set_state(run, "verifying_filters", "筛选条件未确认，查找站点筛选入口",
                          requestNumber=request_number, pageUrl=current_url)
                # Follow the actual site's filter href, rather than inventing URL tokens.
                missing = next((name for name in ("普通住宅", "50万以下") if name not in page["selectedFilters"]), None)
                link = next((a for a in page["links"] if a["text"] == missing), None)
                if not link or link["url"] == next_url:
                    status = "filter_verification_failed"
                    set_state(run, "partial", "无法确认普通住宅及价格筛选条件", status=status)
                    break
                next_url = link["url"]
            else:
                for row in page["rows"]:
                    row["capturedAt"] = page["capturedAt"]
                    if districts:
                        row["district"] = districts[district_index]["name"]
                    unique.setdefault(row["listingId"], row)
                    if districts:
                        district_ids.add(str(row["listingId"]))
                if districts:
                    district_total = page["displayedTotal"]
                checkpoint_rows = sorted(unique.values(), key=lambda r: (r["totalPriceYuan"], -r["areaSqm"]))
                set_state(run, "saving", f"保存本页数据与 {len(checkpoint_rows)} 套去重房源",
                          requestNumber=request_number, pageUrl=current_url,
                          listingCount=len(checkpoint_rows), pageListingCount=len(page["rows"]))
                dump(run / "checkpoint.json", {
                    "filters": FILTERS, "status": "collecting", "listingCount": len(checkpoint_rows),
                    "mergedFrom": [str(path) for path in merged_from],
                    "pages": [{k: v for k, v in p.items() if k not in {"rows", "links"}} for p in pages],
                    "listings": checkpoint_rows, "districtResults": district_results,
                })
                if page["displayedTotal"] is None:
                    status = "result_count_missing"
                    break
                if page["displayedTotal"] == 0:
                    if districts:
                        district_results.append({"name": districts[district_index]["name"], "displayedTotal": 0,
                                                 "parsedUnique": 0, "capturedAt": page["capturedAt"]})
                        district_index += 1
                        if district_index < len(districts):
                            next_url = districts[district_index]["url"]
                            district_ids, district_total = set(), None
                            time.sleep(random.uniform(5, 10))
                            continue
                        status = "complete"
                    else:
                        status = "complete"
                    break
                if not page["rows"]:
                    status = "empty_or_selector_changed"
                    break
                nxt = next((a for a in page["links"] if a["text"] == "下一页"), None)
                if not nxt:
                    # Some district result pages expose only numbered pagination links.
                    current_page = re.search(r"/pg(\d+)sf1p1(?:/|$)", urlparse(page["url"]).path)
                    wanted = str(int(current_page[1]) + 1) if current_page else "2"
                    nxt = next((a for a in page["links"] if a["text"].strip() == wanted), None)
                if not nxt:
                    if districts:
                        district_results.append({"name": districts[district_index]["name"],
                                                 "displayedTotal": district_total,
                                                 "parsedUnique": len(district_ids),
                                                 "capturedAt": page["capturedAt"]})
                        district_index += 1
                        if district_index < len(districts):
                            next_url = districts[district_index]["url"]
                            district_ids, district_total = set(), None
                            time.sleep(random.uniform(5, 10))
                            continue
                        status = "complete"
                    else:
                        status = "complete" if len(unique) == page["displayedTotal"] else "partial_no_next_link"
                    break
                if sum(p["filtersVerified"] for p in pages[batch_page_offset:]) >= args.max_pages:
                    status = "partial_page_limit"
                    break
                if nxt["url"] in {p["url"] for p in pages}:
                    status = "repeated_page"
                    break
                next_url = nxt["url"]
                set_state(run, "collecting", "本页已保存，准备采集下一页",
                          requestNumber=request_number, pageUrl=next_url,
                          listingCount=len(checkpoint_rows))
            time.sleep(random.uniform(5, 10))
        else:
            status = "request_limit"
    except Exception as exc:
        status = "runtime_error"
        set_state(run, "error", f"采集运行异常：{exc}", status=status, errorType=type(exc).__name__)
        dump(run / "error.json", {"type": type(exc).__name__, "message": str(exc)})
    rows = sorted(unique.values(), key=lambda r: (r["totalPriceYuan"], -r["areaSqm"]))
    final_state = ("complete" if status == "complete" else
                   "blocked" if status in {"captcha_required", "click_verification_required", "verification_required", "login_required", "unexpected_redirect"} else
                   "error" if status in {"runtime_error", "login_wait_failed"} else "partial")
    page_count = sum(bool(page.get("filtersVerified")) for page in pages[batch_page_offset:])
    set_state(run, final_state, f"批次状态：{status}", status=status,
              listingCount=len(rows), pageCount=page_count)
    dump(run / "checkpoint.json", {"filters": FILTERS, "status": status,
         "listingCount": len(rows), "mergedFrom": [str(path) for path in merged_from],
         "pages": [{k: v for k, v in p.items() if k not in {"rows", "links"}} for p in pages],
         "listings": rows, "districtResults": district_results})
    result = {"filters": FILTERS, "status": status, "listingCount": len(rows),
              "mergedFrom": [str(path) for path in merged_from],
              "districtResults": district_results,
              "pages": [{k: v for k, v in p.items() if k not in {"rows", "links"}} for p in pages], "listings": rows}
    dump(run / "listings.json", result)
    if rows:
        with (run / "listings.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    if districts:
        dump(run / "district-results.json", district_results)
    report = [f"# 贝壳{FILTERS['city']}：普通住宅、50万元以下", "", f"状态：{status}；记录 {len(rows)} 套。",
              "", "面积、电梯不限。平台‘50万以下’可能包含50万整，逐条数值校验上限为500000元。",
              "挂牌快照不代表已确认在售；普通住宅筛选不替代产权查验。", ""]
    confirmed_pages = [p for p in pages if p["filtersVerified"]]
    batch_confirmed_pages = [p for p in pages[batch_page_offset:] if p["filtersVerified"]]
    if confirmed_pages:
        report.extend([f"贝壳筛选页显示 {confirmed_pages[0]['displayedTotal']} 套；本轮成功读取 "
                       f"{len(batch_confirmed_pages)} 页，累计去重 {len(rows)} 套。状态 {status} 表示需重新验证后续采。",
                       "", "### 已抓取的 ≥70㎡ 低价房源", ""])
        larger = [r for r in rows if r["areaSqm"] >= 70]
        for row in larger:
            report.append(f"- [{row['community']}]({row['url']})：{row['totalPriceYuan']/10000:g}万，"
                          f"{row['areaSqm']:g}㎡，{row['unitPriceYuanSqm']}元/㎡；{row['rawHouseInfo']}")
        if not larger:
            report.append("本次成功读取的页面未发现≥70㎡房源。")
        report.extend(["", "### 本页全部记录", ""])
    for row in rows:
        report.append(f"- [{row['community']}]({row['url']})：{row['totalPriceYuan']/10000:g}万，{row['areaSqm']:g}㎡，{row['unitPriceYuanSqm']}元/㎡；{row['rawHouseInfo']}")
    if not rows:
        report.append("未取得通过筛选校验的房源，未将首页未筛选结果或历史房源当作本轮新记录。")
    if district_results:
        report.extend(["", "### 镇街覆盖核对", ""])
        for area in district_results:
            report.append(f"- {area['name']}：贝壳显示 {area['displayedTotal']} 套，解析去重 {area['parsedUnique']} 套")
        report.append(f"镇街结果显示合计：{sum(x['displayedTotal'] or 0 for x in district_results)} 套。")
    (run / "report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    print(json.dumps({"status": status, "listingCount": len(rows), "output": str(run)}, ensure_ascii=False), flush=True)
    print("本批记录已写盘；Edge窗口保持打开供你查看。按回车后关闭采集会话。", flush=True)
    try:
        input()
    except EOFError:
        pass
    with contextlib.suppress(Exception):
        session.close()
    return 0 if status == "complete" else 5 if status in {
        "captcha_required", "click_verification_required", "verification_required", "login_required",
    } else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crawlbase", type=Path, default=Path.home() / "Desktop" / "crawlbase")
    parser.add_argument("--profile", type=Path, default=ROOT / ".local" / "beike-profile")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "browser-captures" /
                        (f"beike-{CITY_SLUG}-" + datetime.now(SHANGHAI).strftime("%Y-%m-%d-%H%M%S")))
    parser.add_argument("--max-pages", type=int, default=3)
    parser.add_argument("--start-page", type=int, default=1,
                        help="从贝壳筛选结果页码开始采集（用于分批续采）")
    parser.add_argument("--start-url", type=str, default=None,
                        help="从已验证的完整筛选结果 URL 开始采集")
    parser.add_argument("--district-file", type=Path, default=None,
                        help="按贝壳镇街筛选 URL 逐组采集，用于覆盖单筛选最多100页的结果上限")
    parser.add_argument("--merge-from", type=Path, action="append", default=[],
                        help="将先前批次 listings.json 合并进本轮累计结果；可重复指定")
    parser.add_argument("--login", action="store_true", help="打开独立浏览器等待本人登录/验证，然后采集")
    args = parser.parse_args()
    if not 1 <= args.max_pages <= 150:
        parser.error("max-pages 必须在1到150之间")
    if args.start_page < 1:
        parser.error("start-page 必须大于等于1")
    args.output = args.output.resolve()
    args.profile = args.profile.resolve()
    args.crawlbase = args.crawlbase.resolve()
    args.profile.mkdir(parents=True, exist_ok=True)
    return collect(args)


if __name__ == "__main__":
    sys.exit(main())
