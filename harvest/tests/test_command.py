"""serve 上的采集命令口（`harvest/command.py`）。

这些测试里没有一个真的碰网络或调试浏览器：`Runner` 用桩替代，只验「口」本身 ——
鉴权、信封形状、异步任务的状态流转、忙与参数错的回码。真的 `harvest run` 归 runner 自己的测试。
"""

from __future__ import annotations

import html
import json
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from harvest.command import CommandSurface, envelope, load_or_create_token
from harvest.serve import _QuietHandler  # 只为了确认它默认没有命令口


class _Feed:
    def __init__(self, feed_id: str, enabled: bool = True):
        self.id = feed_id
        self.enabled = enabled


class _Cfg:
    def __init__(self, feeds):
        self.feeds = feeds


class _StubRunner:
    """只实现 CommandSurface 用到的那几样。"""

    def __init__(self, feeds=None, run_delay: float = 0.0, run_error: Exception | None = None):
        self.cfg = _Cfg(feeds or [_Feed("zhihu-a"), _Feed("zhihu-b")])
        self.run_delay = run_delay
        self.run_error = run_error
        self.run_calls: list = []
        self.index_refreshed = 0

    def plan(self, feed_ids=None, *, force=False):
        return [{"feed": f.id, "would_run": f.enabled, "reason": "due" if f.enabled else "disabled"}
                for f in self.cfg.feeds if feed_ids is None or f.id in feed_ids]

    def run(self, feed_ids=None, *, force=False, shutdown_after=False):
        self.run_calls.append(feed_ids)
        time.sleep(self.run_delay)
        if self.run_error:
            raise self.run_error
        rows = [{"feed": f.id, "status": "ok", "new_items": 3} if f.enabled
                else {"feed": f.id, "status": "skipped"} for f in self.cfg.feeds]
        return {"feeds": rows, "seconds": round(self.run_delay, 1)}

    def write_feed_output(self, feed):
        return Path("out") / f"{feed.id}.xml"

    def refresh_index(self):
        self.index_refreshed += 1
        return {"index": "out/index.html", "opml": "out/feeds.opml"}


def _surface(runner=None, token="t-123456"):
    return CommandSurface(runner=runner or _StubRunner(), token=token,
                          base_url="http://192.0.2.34:8099", log=lambda msg: None)


def _wait_idle(surface, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = surface.status()
        if not st["running"]:
            return st
        time.sleep(0.02)
    raise AssertionError("任务没在超时前结束")


# ---- token ----

def test_token_落在_state_而不是被服务的_out(tmp_path):
    state, out = tmp_path / "state", tmp_path / "out"
    state.mkdir()
    token = load_or_create_token(state)
    assert len(token) >= 12
    assert (state / "command_token").read_text(encoding="utf-8") == token
    # out/ 整个被 HTTP 暴露：token 出现在那里等于没有鉴权
    assert not list(out.glob("*token*"))
    assert not any(token in p.read_text(encoding="utf-8") for p in out.glob("*") if p.is_file())


def test_token_重启服务不换(tmp_path):
    state = tmp_path / "state"
    assert load_or_create_token(state) == load_or_create_token(state)


# ---- 鉴权 ----

@pytest.mark.parametrize("header,expected", [
    ("Bearer t-123456", True),
    ("Bearer wrong", False),
    ("t-123456", False),        # 少了 Bearer 前缀不算
    ("Bearer ", False),
    (None, False),
])
def test_只认_bearer_头(header, expected):
    assert _surface().authorized(header) is expected


def test_空token的命令口拒绝一切():
    assert _surface(token="").authorized("Bearer ") is False


# ---- 信封 ----

def test_信封与_cli_同一个形状():
    body = envelope({"plan": []}, action="plan")
    assert body["protocol"].startswith("harvest/")
    assert body["ok"] is True and body["action"] == "plan" and body["meta"]["version"]
    assert "error" not in body

    bad = envelope({"error": {"code": "BUSY", "message": "m"}, "current": {}},
                   ok=False, action="run")
    assert bad["ok"] is False and bad["error"]["code"] == "BUSY"
    # error 从 data 里搬走了，但别把同级的上下文一起丢掉
    assert "error" not in bad["data"] and bad["data"]["current"] == {}
    assert json.dumps(bad)  # 手机按 JSON 解，能序列化才算数


# ---- 三条命令 ----

def test_plan_不碰网络也不起任务():
    runner = _StubRunner()
    surface = _surface(runner)
    data = surface.plan()
    assert [row["feed"] for row in data["plan"]] == ["zhihu-a", "zhihu-b"]
    assert runner.run_calls == [] and surface.status()["running"] is False


def test_regen_重出产物并刷索引():
    runner = _StubRunner()
    data = _surface(runner).regen()
    # 比 str(Path(...)) 而不是写死斜杠：Windows 上分隔符是反的，钉死了就是假失败
    assert data["outputs"] == {"zhihu-a": str(Path("out") / "zhihu-a.xml"),
                               "zhihu-b": str(Path("out") / "zhihu-b.xml")}
    assert data["opml"] == "out/feeds.opml" and runner.index_refreshed == 1


def test_run_立刻回受理结果靠状态轮询():
    runner = _StubRunner(run_delay=0.2, feeds=[_Feed("zhihu-a"), _Feed("zhihu-b")])
    surface = _surface(runner)
    code, body = surface.start_run(None)
    assert code == 202 and body["data"]["accepted"] is True
    assert surface.status()["running"] is True          # 还没跑完就得说「在跑」

    st = _wait_idle(surface)
    last = st["last"]
    assert last["ok"] is True and last["ran"] == 2 and last["errors"] == 0
    assert last["new_items"] == 6 and st["current"] is None


def test_run_带上_feed_只采那一条():
    runner = _StubRunner()
    surface = _surface(runner)
    code, _ = surface.start_run("zhihu-b")
    assert code == 202
    _wait_idle(surface)
    assert runner.run_calls == [["zhihu-b"]]


def test_不存在的_feed_当场拒掉而不是留给线程():
    surface = _surface()
    code, body = surface.start_run("no-such")
    assert code == 400
    assert body["error"]["code"] == "BAD_FEED"
    assert body["data"]["feeds"] == ["zhihu-a", "zhihu-b"]
    assert surface.status()["running"] is False         # 别留下一个已经失败的任务


def test_一轮在跑时第二次回_busy():
    surface = _surface(_StubRunner(run_delay=0.4))
    assert surface.start_run(None)[0] == 202
    code, body = surface.start_run(None)
    assert code == 409 and body["error"]["code"] == "BUSY"
    assert body["data"]["current"]["action"] == "run"
    _wait_idle(surface)
    # 锁必须还回来，否则一次 Busy 之后这个口就永久死了
    assert surface.start_run(None)[0] == 202
    _wait_idle(surface)


def test_任务里的异常要落进状态而不是吞掉():
    surface = _surface(_StubRunner(run_error=RuntimeError("bridge 没了")))
    assert surface.start_run(None)[0] == 202
    last = _wait_idle(surface)["last"]
    assert last["ok"] is False
    assert last["error"]["code"] == "RUNTIME_ERROR"
    assert "bridge 没了" in last["error"]["message"]
    assert surface.status()["running"] is False


# ---- 配对页 ----

def test_配对页深链百分号编码且不印出_token():
    page = _surface().pair_html()
    # 深链里那个 `base=http://…` 必须整体编码：App 侧按 `?` 切查询串，裸写会被腰斩
    link = "myfeed://relay-sync?base=http%3A%2F%2F192.0.2.34%3A8099&tok=t-123456"
    assert f'href="{html.escape(link, quote=True)}"' in page
    # 二维码图片的 data= 参数二次编码：不然 `&tok=` 会被 qrserver 当成它自己的参数
    assert f'data={quote(link, safe="")}"' in page
    # 页面上没有一行是可直接抄走的 token —— App 那边没有手填入口，摊开只等于泄露
    assert "<code>t-123456</code>" not in page
    assert "--allow-commands" in page      # 风险提示得在页上，让人知道自己开了什么


def test_不传命令口时静态服务不认命令路径():
    # do_POST 靠 self.commands 判空；类属性默认没有，构造一份不接命令的 handler 类型即可确认
    assert _QuietHandler.commands is None


def test_状态里带时间戳给手机算等了多久():
    surface = _surface(_StubRunner(run_delay=0.05))
    surface.start_run(None)
    last = _wait_idle(surface)["last"]
    assert last["started_at"] < last["finished_at"]


def test_并发受理只可能有一个赢家():
    """单飞锁的正确性用线程直接压一次，别只信上面那个 Busy 用例。"""
    surface = _surface(_StubRunner(run_delay=0.3))
    codes = []
    threads = 5
    gate = threading.Barrier(threads)

    def hammer():
        gate.wait()
        codes.append(surface.start_run(None)[0])

    pool = [threading.Thread(target=hammer) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    assert codes.count(202) == 1 and set(codes) == {202, 409}
    _wait_idle(surface)
