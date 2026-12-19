# -*- coding: utf-8 -*-
"""闲鱼采集控制台（第 2 档：复用已登录 Edge 的 9222 调试端口）。

与 xiaohongshu / beike 并列：只负责“把页面变成 JSONL”，不做比价与出表。

动作：
  python -m xianyu status                      # 数据量与当前任务控制状态
  python -m xianyu search "联想 X230" "戴尔 E5440"
  python -m xianyu detail 812345678 812345679
  python -m xianyu detail --ids-file data/more_ids.json --out more_detail.jsonl
  python -m xianyu doctor                      # 9222 是否连得上

任务控制（与 xiaohongshu 的控制台语义一致，均为协作式）：
  python -m xianyu state                       # 当前任务：running/paused/stopped + 进度
  python -m xianyu pause                       # 在当前条目结束后暂停
  python -m xianyu resume                      # 继续
  python -m xianyu stop                        # 在当前条目结束后停止

统一信封：stdout 一个 JSON，progress 走 stderr。
退出码：0 成功 / 1 运行失败 / 2 参数不合法 / 5 被拦截或需登录。
"""
import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

from .control import Control, JobStopped, alive, control_command

HOME = Path(__file__).resolve().parents[1]
DEFAULT_DATA = Path(os.environ.get("XIANYU_DATA_DIR", HOME / "xianyu" / "data"))
PROTOCOL = "xianyu/1"

DETAIL_FIELDS = ("title", "price", "condition", "desc", "city",
                 "publish_label", "want", "list_price")


def out(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, indent=1))
    sys.exit(code)


def fail(code, message, hint=""):
    out({"protocol": PROTOCOL, "ok": False,
         "error": {"code": code, "message": message, "hint": hint}}, 1 if code != "BAD_REQUEST" else 2)


def data_dir(arg):
    p = Path(arg) if arg else DEFAULT_DATA
    p.mkdir(parents=True, exist_ok=True)
    return p


def append_jsonl(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def count_lines(path):
    if not path.exists():
        return 0
    with open(path, encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def action_status(a):
    d = data_dir(a.data_dir)
    probe = d / "probe_batch.jsonl"
    kws, cards, last_kw = 0, 0, None
    if probe.exists():
        with open(probe, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                kws += 1
                cards += len(rec.get("rows") or [])
                last_kw = rec.get("keyword")
    details = {}
    for p in sorted(d.glob("*detail*.jsonl")):
        details[p.name] = count_lines(p)
    ctl = Control(d).read()
    ctl["alive"] = alive(ctl.get("pid"))
    out({"protocol": PROTOCOL, "action": "status", "ok": True,
         "data": {"data_dir": str(d), "keywords": kws, "cards": cards,
                  "last_keyword": last_kw, "details": details,
                  "total_details": sum(details.values()), "control": ctl}})


def action_doctor(a):
    from .client import XianyuCDP
    t0 = time.time()
    c = XianyuCDP(port=a.port)
    try:
        targets = c.cdp.call("Target.getTargets")
        pages = [t for t in targets.get("targetInfos", []) if t.get("type") == "page"]
        out({"protocol": PROTOCOL, "action": "doctor", "ok": True,
             "data": {"port": a.port, "pages": len(pages),
                      "titles": [p.get("title", "")[:60] for p in pages[:5]],
                      "elapsed_ms": int((time.time() - t0) * 1000)}})
    finally:
        try:
            c.close()
        except Exception:
            pass


def action_state(a):
    d = data_dir(a.data_dir)
    rec = Control(d).read()
    rec["alive"] = alive(rec.get("pid"))
    out({"protocol": PROTOCOL, "action": "state", "ok": True, "data": rec})


def action_control(a):
    ok, message, rec = control_command(data_dir(a.data_dir), a.action)
    if not ok:
        out({"protocol": PROTOCOL, "ok": False,
             "error": {"code": "BAD_REQUEST", "message": message}}, 2)
    rec["alive"] = alive(rec.get("pid"))
    out({"protocol": PROTOCOL, "action": a.action, "ok": True,
         "data": rec, "message": message})


def action_search(a):
    from .client import XianyuCDP
    d = data_dir(a.data_dir)
    dst = d / "probe_batch.jsonl"
    ctl = Control(d, "search")
    ctl.start(total=len(a.keywords))
    client = XianyuCDP(port=a.port)
    rows, stopped = [], None
    try:
        for idx, kw in enumerate(a.keywords):
            ctl.checkpoint()
            try:
                cards, status = client.search(kw, pages=a.pages,
                                              price=(a.price_min, a.price_max) if a.price_max else None)
            except Exception as exc:
                print(f"reconnect: {exc}", file=sys.stderr, flush=True)
                try:
                    client.close()
                except Exception:
                    pass
                time.sleep(5)
                client = XianyuCDP(port=a.port)
                cards, status = client.search(kw, pages=a.pages,
                                              price=(a.price_min, a.price_max) if a.price_max else None)
            if status in ("needs_login", "blocked"):
                print(f"STOP {kw}: {status}", file=sys.stderr, flush=True)
                stopped = status
                break
            rec_rows = [{"id": c["id"], "price": c.get("price"),
                         "title": (c.get("title") or "")[:110],
                         "tags": c.get("tags"), "area": c.get("area")}
                        for c in cards]
            append_jsonl(dst, {"keyword": kw, "status": status,
                               "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "rows": rec_rows})
            rows.append({"keyword": kw, "status": status, "cards": len(rec_rows)})
            ctl.progress(done=idx + 1, total=len(a.keywords), keyword=kw)
            print(f"[{idx + 1}/{len(a.keywords)}] {kw}  {status} n={len(rec_rows)}",
                  file=sys.stderr, flush=True)
            if idx < len(a.keywords) - 1:
                ctl.sleep(random.uniform(a.gap_min, a.gap_max))
    except JobStopped as exc:
        stopped = "stopped"
        print(f"STOP user: {exc}", file=sys.stderr, flush=True)
    finally:
        try:
            client.close()
        except Exception:
            pass
    ctl.finish("stopped" if stopped in ("stopped", "needs_login", "blocked") else "done",
               error=stopped)
    res = {"protocol": PROTOCOL, "action": "search",
           "ok": stopped is None, "data": {"rows": rows, "stopped": stopped,
                                           "saved": str(dst)}}
    out(res, 5 if stopped in ("needs_login", "blocked") else 0)


def action_detail(a):
    from .client import XianyuCDP
    d = data_dir(a.data_dir)
    ids = list(a.ids or [])
    meta = {}
    if a.ids_file:
        raw = json.loads(Path(a.ids_file).read_text(encoding="utf-8"))
        if isinstance(raw, list) and raw and isinstance(raw[0], dict):
            for x in raw:
                iid = str(x["id"])
                ids.append(iid)
                meta[iid] = {k: x.get(k) for k in ("list_price", "list_title", "keyword")}
        else:
            ids += [str(x) for x in raw]
    ids = list(dict.fromkeys(ids))
    if not ids:
        fail("BAD_REQUEST", "没有商品 id", "传 id 或 --ids-file")
    dst = d / (a.out or "detail.jsonl")
    ctl = Control(d, "detail")
    ctl.start(total=len(ids))
    client = XianyuCDP(port=a.port)
    ok_items, failed, stopped = [], [], None
    try:
        for k, iid in enumerate(ids):
            ctl.checkpoint()
            try:
                rec = client.detail(iid)
            except Exception as exc:
                print(f"  reconnect {iid}: {exc}", file=sys.stderr, flush=True)
                try:
                    client.close()
                except Exception:
                    pass
                time.sleep(6)
                client = XianyuCDP(port=a.port)
                try:
                    rec = client.detail(iid)
                except Exception as exc2:
                    failed.append({"id": iid, "error": str(exc2)})
                    print(f"  FAIL {iid}: {exc2}", file=sys.stderr, flush=True)
                    continue
            rec = {**meta.get(iid, {}), "id": iid,
                   **{f: rec.get(f) for f in DETAIL_FIELDS}}
            append_jsonl(dst, rec)
            ok_items.append(iid)
            ctl.progress(done=k + 1, total=len(ids), item_id=iid)
            print(f"[{k + 1}/{len(ids)}] {iid} -> {rec.get('price')}",
                  file=sys.stderr, flush=True)
            if k < len(ids) - 1:
                ctl.sleep(random.uniform(a.gap_min, a.gap_max))
    except JobStopped as exc:
        stopped = "stopped"
        print(f"STOP user: {exc}", file=sys.stderr, flush=True)
    finally:
        try:
            client.close()
        except Exception:
            pass
    ctl.finish("stopped" if stopped else "done", error=stopped)
    out({"protocol": PROTOCOL, "action": "detail",
         "ok": not failed and stopped is None,
         "data": {"ok_ids": ok_items, "failed": failed, "stopped": stopped,
                  "saved": str(dst), "total": len(ok_items)}})


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="xianyu", description="闲鱼搜索与商品详情采集（第 2 档）")
    p.add_argument("--data-dir", default=None,
                   help="数据目录，默认 crawlbase/xianyu/data 或 XIANYU_DATA_DIR")
    p.add_argument("--port", type=int, default=9222)
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("doctor")
    sub.add_parser("state", help="查看当前任务控制状态")
    sub.add_parser("pause", help="暂停当前采集（条目之间生效）")
    sub.add_parser("resume", help="继续当前采集")
    sub.add_parser("stop", help="停止当前采集")
    s = sub.add_parser("search")
    s.add_argument("keywords", nargs="+")
    s.add_argument("--pages", type=int, default=1)
    s.add_argument("--price-min", type=float, default=0)
    s.add_argument("--price-max", type=float, default=None)
    s.add_argument("--gap-min", type=float, default=20.0)
    s.add_argument("--gap-max", type=float, default=28.0)
    dt = sub.add_parser("detail")
    dt.add_argument("ids", nargs="*")
    dt.add_argument("--ids-file")
    dt.add_argument("--out", default="detail.jsonl")
    dt.add_argument("--gap-min", type=float, default=9.0)
    dt.add_argument("--gap-max", type=float, default=14.0)
    srv = sub.add_parser("serve", help="本地实时控制台：进度、样本、暂停/继续/停止")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8777)
    a = p.parse_args(argv)

    if a.action == "status":
        action_status(a)
    elif a.action == "doctor":
        action_doctor(a)
    elif a.action == "state":
        action_state(a)
    elif a.action == "serve":
        from .viewer import serve
        serve(data_dir(a.data_dir), a.host, a.port)
    elif a.action in ("pause", "resume", "stop"):
        action_control(a)
    elif a.action == "search":
        action_search(a)
    elif a.action == "detail":
        action_detail(a)


if __name__ == "__main__":
    main()
