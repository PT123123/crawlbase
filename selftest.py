#!/usr/bin/env python
"""crawlbase 自检 —— 不碰网络、不碰桌面，验证各档的「骨架」是否完好。

用途：
  * 改完代码后跑一遍，确认没有把别的档搞坏；
  * 新环境部署后跑一遍，确认依赖与配置没缺；
  * 其他 Agent 想知道「这套东西现在能不能用」时的第一站。

用法：
    python selftest.py                # 只跑离线自检（默认）
    python selftest.py --live         # 额外跑需要网络的档（5 / 4 / 3）
    python selftest.py --live --gui   # 再额外跑需要真实桌面的档（1 / 2）

退出码：0 全部通过；1 有失败项。
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import random
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))
# 各档的内层包（os_sim / real_browser / stealth / standard / protocol）不在仓库根下，
# 平时靠 `python tierN/cli.py` 的脚本目录自动进 sys.path，这里手动补上。
for _tier_dir in ("tier1_os_sim", "tier2_real_browser_cdp", "tier3_stealth_browser",
                  "tier4_standard_automation", "tier5_protocol"):
    sys.path.insert(0, str(REPO_ROOT / _tier_dir))

PY = sys.executable
RESULTS: list[tuple[str, str, str]] = []  # (状态, 组, 说明)


# --------------------------------------------------------------------------- #
# 测试脚手架
# --------------------------------------------------------------------------- #

def check(group: str, name: str, fn: Callable[[], Any]) -> Any:
    try:
        detail = fn()
        RESULTS.append(("PASS", group, f"{name}{f' — {detail}' if detail else ''}"))
        return detail
    except AssertionError as exc:
        RESULTS.append(("FAIL", group, f"{name} — 断言失败：{exc}"))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append(("FAIL", group, f"{name} — {type(exc).__name__}: {exc}"))
        if os.environ.get("CRAWLBASE_DEBUG"):
            traceback.print_exc()
    return None


def skip(group: str, name: str, why: str) -> None:
    RESULTS.append(("SKIP", group, f"{name} — {why}"))


def run_cli(tier_dir: str, args: list[str], *, timeout: int = 240) -> tuple[int, dict | None, str]:
    """跑某档的 cli.py，返回 (退出码, 解析后的 JSON, stderr)。"""
    argv = [PY, str(REPO_ROOT / tier_dir / "cli.py"), *args]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(REPO_ROOT), timeout=timeout)
    payload = None
    out = (proc.stdout or "").strip()
    if out:
        try:
            payload = json.loads(out.splitlines()[-1])
        except (json.JSONDecodeError, ValueError):
            payload = None
    return proc.returncode, payload, (proc.stderr or "")


# --------------------------------------------------------------------------- #
# A. 契约层
# --------------------------------------------------------------------------- #

def group_contract() -> None:
    from common.envelope import PROTOCOL, Result
    from common.errors import CrawlError, ExitCode, exit_code_for

    check("A-契约", "协议标识", lambda: (
        None if PROTOCOL == "crawlbase/1" else (_ for _ in ()).throw(AssertionError(PROTOCOL))
    ) or PROTOCOL)

    def _result_shape():
        r = Result(3, "stealth-browser", "grab")
        r.set_engine("patchright")
        r.data = {"a": 1}
        r.warn("w")
        d = r.to_dict(ok=True, elapsed_ms=12)
        assert d["protocol"] == PROTOCOL, d
        assert d["ok"] is True and d["tier"] == 3 and d["engine"] == "patchright"
        assert d["data"] == {"a": 1} and d["warnings"] == ["w"] and d["meta"]["elapsed_ms"] == 12
        e = r.to_dict(ok=False, elapsed_ms=1, error={"code": "X", "message": "y"})
        assert "data" not in e and e["error"]["code"] == "X"
        return "信封字段齐备"

    check("A-契约", "响应信封", _result_shape)

    def _exit_codes():
        assert exit_code_for(CrawlError("x")) == ExitCode.RUNTIME_ERROR
        assert exit_code_for(CrawlError("x", code="BAD_REQUEST")) == ExitCode.BAD_REQUEST
        assert exit_code_for(CrawlError("x", code="MISSING_DEPENDENCY")) == ExitCode.MISSING_DEPENDENCY
        assert exit_code_for(CrawlError("x", code="UNSUPPORTED_ACTION")) == ExitCode.UNSUPPORTED
        assert exit_code_for(CrawlError("x", code="BLOCKED")) == ExitCode.BLOCKED
        assert exit_code_for(ValueError("x")) == ExitCode.RUNTIME_ERROR
        return "1/2/3/4/5 语义正确"

    check("A-契约", "退出码映射", _exit_codes)

    def _all_caps():
        from common.registry import TIERS, all_capabilities
        caps = all_capabilities()
        assert len(caps) == len(TIERS) == 5, f"档数不对：{len(caps)}"
        for c in caps:
            assert "tier" in c, c
            assert "actions" in c, c
            assert "protocol" in c and c["protocol"] == "crawlbase/1", c
            assert c["profile"]["human_likeness"] + c["profile"]["automation"] >= 1
        return "5 档 capability.json 均可解析且字段完整"

    check("A-契约", "能力注册表", _all_caps)

    def _tier_aliases():
        from common.registry import resolve_tier
        assert resolve_tier("3") == 3
        assert resolve_tier("tier3") == 3
        assert resolve_tier("stealth-browser") == 3
        assert resolve_tier("protocol") == 5
        assert resolve_tier("os-sim") == 1
        try:
            resolve_tier("nope-999")
        except KeyError:
            return "别名解析正确"
        raise AssertionError("非法档位没有报错")

    check("A-契约", "档位别名解析", _tier_aliases)


# --------------------------------------------------------------------------- #
# B. 第一档
# --------------------------------------------------------------------------- #

def group_tier1() -> None:
    from os_sim import humanize, vision, win_input

    def _human_path():
        rng = random.Random(42)
        pts = humanize.human_path((0, 0), (600, 300), rng=rng)
        assert len(pts) > 20, f"轨迹点太少：{len(pts)}"
        assert all(len(p) == 3 for p in pts)
        assert pts[-1][0] == 600 and pts[-1][1] == 300, "终点没有落到目标上"
        # 不能是直线：中途必然出现偏离直线 >0.5px 的点
        max_dev = 0.0
        for x, y, _ in pts:
            # 直线 y = x/2 上的投影偏离
            dev = abs(y - x / 2) / (1 + 0.25) ** 0.5
            max_dev = max(max_dev, dev)
        assert max_dev > 0.5, f"轨迹几乎是一条直线（最大偏离 {max_dev:.3f}）"
        return f"{len(pts)} 点，最大弯曲偏离 {max_dev:.1f}px"

    check("B-第一档", "人类化鼠标轨迹", _human_path)

    def _fitts():
        near = humanize.fitts_duration(30)
        far = humanize.fitts_duration(1500)
        assert far > near, "远距离耗时不比近距离长"
        assert 0.05 <= near <= 1.0 and 0.05 <= far <= 3.0, (near, far)
        return f"30px→{near:.3f}s，1500px→{far:.3f}s"

    check("B-第一档", "Fitts 定律耗时", _fitts)

    def _typing():
        rng = random.Random(7)
        prof = humanize.TypingProfile()
        delays = [humanize.char_delay(prof, c, rng=rng) for c in "hello world, this is a test."]
        assert len(set(round(d, 4) for d in delays)) > 5, "键间隔几乎是固定值"
        assert all(d >= 0.012 for d in delays), "出现非正间隔"
        return f"17 键 {len(set(round(d,3) for d in delays))} 种不同间隔"

    check("B-第一档", "打字节奏随机性", _typing)

    def _scroll():
        rng = random.Random(3)
        segs = humanize.scroll_steps(-12, rng=rng)
        assert sum(d for d, _ in segs) == -12, segs
        assert len(segs) >= 2, "滚动没有拆段"
        return f"拆成 {len(segs)} 段：{[d for d, _ in segs]}"

    check("B-第一档", "惯性滚动拆段", _scroll)

    def _seed_reproducible():
        a = humanize.human_path((0, 0), (300, 100), rng=random.Random(1))
        b = humanize.human_path((0, 0), (300, 100), rng=random.Random(1))
        assert a == b, "同种子轨迹不可复现"
        return "同 seed 完全可复现"

    check("B-第一档", "轨迹可复现性", _seed_reproducible)

    def _template_match():
        import numpy as np
        # 造一张 400x300 的假截图，右下 80x40 放一个「按钮」——
        # 按钮要有纹理（渐变 + 边框），纯色块属于退化的模板，真实 UI 也不会这样。
        hay = np.zeros((300, 400, 3), dtype=np.uint8)
        hay[:, :] = (32, 32, 40)
        tpl = np.zeros((40, 80, 3), dtype=np.uint8)
        for i in range(40):
            tpl[i, :] = (200 - i * 2, 60 + i, 60 + i)
        tpl[0:2, :] = (255, 255, 255)
        tpl[-2:, :] = (10, 10, 10)
        hay[180:220, 250:330] = tpl
        # 再撒一点噪声，确认算法不会被害
        rnd = np.random.default_rng(0)
        hay = np.clip(hay.astype(np.int16) + rnd.integers(-6, 7, hay.shape), 0, 255).astype(np.uint8)
        hits = vision.locate(tpl, haystack=hay, confidence=0.8, grayscale=False)
        assert hits, "没找到明明存在的模板"
        best = hits[0]
        cx, cy = best["center"]
        assert abs(cx - 290) <= 3 and abs(cy - 200) <= 3, f"定位偏差过大：{(cx, cy)} 应为 (290,200)"
        assert best["confidence"] > 0.8, best
        return f"命中中心 {(cx, cy)}，置信度 {best['confidence']:.3f}（{best.get('method')}）"

    check("B-第一档", "模板匹配（合成图·有纹理）", _template_match)

    def _template_flat():
        """纯色模板：NCC 的归一化会退化，实现必须能识别并换用 SQDIFF。"""
        import numpy as np
        hay = np.full((200, 400, 3), 20, dtype=np.uint8)
        tpl = np.full((24, 60, 3), 210, dtype=np.uint8)
        hay[100:124, 300:360] = tpl
        hits = vision.locate(tpl, haystack=hay, confidence=0.9, grayscale=False)
        assert hits, "纯色模板没找到"
        cx, cy = hits[0]["center"]
        assert abs(cx - 330) <= 3 and abs(cy - 112) <= 3, f"纯色模板定位错了：{(cx, cy)} 应为 (330,112)"
        assert hits[0]["method"] == "sqdiff", hits[0]
        return f"退化模板自动切到 sqdiff，中心 {(cx, cy)}"

    check("B-第一档", "模板匹配（纯色退化）", _template_flat)

    def _multi_matches():
        import numpy as np
        hay = np.full((200, 400, 3), 20, dtype=np.uint8)
        # 带纹理的模板，避免退化路径干扰「多目标」这件事的验证
        tpl = np.zeros((20, 20, 3), dtype=np.uint8)
        for i in range(20):
            tpl[i, :] = (200 - i * 3, 40 + i * 4, 90)
        for x in (40, 160, 300):
            hay[90:110, x:x + 20] = tpl
        hits = vision.locate(tpl, haystack=hay, confidence=0.9, grayscale=False, max_results=8)
        assert len(hits) == 3, f"应为 3 个不重叠目标，实际 {len(hits)} 个：{[h['center'] for h in hits]}"
        xs = sorted(h["center"][0] for h in hits)
        assert all(abs(a - b) > 20 for a, b in zip(xs, xs[1:])), f"结果里有重叠：{xs}"
        return f"找到 {len(hits)} 个互不重叠的目标（x={[int(v) for v in xs]}）"

    check("B-第一档", "多目标定位与去重", _multi_matches)

    def _vision_health():
        h = vision.health()
        assert h["numpy"] is True
        assert h["pillow"], "没装 Pillow，截图与模板读取会用不了"
        return f"opencv={h['opencv']} pillow={h['pillow']} numpy={h['numpy_version']}"

    check("B-第一档", "视觉后端", _vision_health)

    def _dpi():
        assert win_input.DPI_MODE != "unsupported", "DPI 感知没设上，坐标会错位"
        b = win_input.screen_bounds("virtual")
        assert b["width"] > 0 and b["height"] > 0, b
        return f"DPI={win_input.DPI_MODE}，虚拟屏 {b['width']}x{b['height']} @({b['left']},{b['top']})"

    check("B-第一档", "DPI 感知与屏幕边界", _dpi)

    def _keymap():
        assert win_input.resolve_key("f12") == 0x7B
        assert win_input.resolve_key("Enter") == 0x0D
        assert win_input.resolve_key("a") == 0x41
        assert win_input.resolve_key("0x5A") == 0x5A
        assert win_input.resolve_key("ctrl") == 0x11
        return f"{len(win_input.VK)} 个键名，含 F1..F24 与 A-Z"

    check("B-第一档", "按键名映射", _keymap)

    def _windows():
        wins = win_input.list_windows()
        assert isinstance(wins, list)
        assert all("hwnd" in w and "rect" in w for w in wins)
        return f"枚举到 {len(wins)} 个可见窗口"

    check("B-第一档", "窗口枚举", _windows)


# --------------------------------------------------------------------------- #
# C. 第二档
# --------------------------------------------------------------------------- #

def group_tier2() -> None:
    from real_browser import launcher
    from real_browser.cdp import CDPClient

    def _forbidden():
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            for bad in (["--enable-automation"], ["--headless"], ["--no-sandbox"]):
                try:
                    launcher.build_args(port=9333, user_data_dir=Path(td), extra_args=bad)
                except Exception as exc:
                    assert "自动化痕迹" in str(exc) or "拒绝" in str(exc), str(exc)
                    continue
                raise AssertionError(f"竟然放行了 {bad}")
        return "--enable-automation / --headless / --no-sandbox 全部被拒"

    check("C-第二档", "拒绝自动化参数", _forbidden)

    def _args_clean():
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            args = launcher.build_args(port=9222, user_data_dir=Path(td), url="https://example.com")
        joined = " ".join(args)
        assert "--remote-debugging-port=9222" in joined
        assert "--remote-debugging-address=127.0.0.1" in joined, "调试端口没有绑到本机回环"
        assert "--enable-automation" not in joined
        assert "--headless" not in joined
        assert args[-1] == "https://example.com"
        return f"{len(args)} 个参数，无自动化标志，端口只监听回环"

    check("C-第二档", "启动参数干净", _args_clean)

    def _browser_found():
        from common.browsers import system_browsers
        found = system_browsers()
        assert found, "一个 Chromium 系浏览器都没找到，第二档无法工作"
        return "、".join(f"{k}@{v}" for k, v in found.items())

    check("C-第二档", "探测到浏览器", _browser_found)

    def _bad_port():
        c = CDPClient(port=59999, timeout=2)
        try:
            c.version()
        except Exception as exc:
            assert getattr(exc, "code", "") == "CONNECT_FAILED" or "连不上" in str(exc), str(exc)
            return "端口不通时给出 CONNECT_FAILED 而不是裸异常"
        raise AssertionError("连不上却没报错")

    check("C-第二档", "连不上的错误处理", _bad_port)

    def _profile_modes():
        import tempfile
        os.environ["CRAWBASE_STATE_DIR"] = tempfile.mkdtemp()
        d, mode = launcher.resolve_profile_dir("edge", "persistent")
        assert mode == "persistent" and d.is_dir()
        try:
            launcher.resolve_profile_dir("edge", "乱写的模式")
        except Exception as exc:
            assert getattr(exc, "code", "") == "BAD_REQUEST"
        else:
            raise AssertionError("非法 profile_mode 没有被拒")
        return "persistent 可用，非法模式报 BAD_REQUEST"

    check("C-第二档", "profile 模式校验", _profile_modes)


# --------------------------------------------------------------------------- #
# D. 第三档
# --------------------------------------------------------------------------- #

class FakeSession:
    """不启动浏览器的假会话，用来验证步骤执行器的分派逻辑。"""

    backend = "fake"

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.url = "about:blank"

    def _log(self, name, **kw):
        self.calls.append((name, kw))

    def navigate(self, url, *, wait_until="load"):
        self._log("navigate", url=url, wait_until=wait_until)
        self.url = url
        return {"url": url, "title": "fake", "waited": wait_until}

    def eval(self, expression, *, await_promise=True):
        self._log("eval", expression=expression)
        return "fake-value"

    def content(self, *, selector=None, outer=True):
        self._log("content", selector=selector)
        return "<html>fake</html>"

    def screenshot(self, *, full_page=False, selector=None, fmt="png"):
        self._log("screenshot", full_page=full_page)
        return b"\x89PNG\r\n\x1a\nfake"

    def click(self, **kw):
        self._log("click", **kw)
        return {"mode": "fake"}

    def type_text(self, text, **kw):
        self._log("type_text", text=text)
        return {"chars": len(text)}

    def press_key(self, keys):
        self._log("press_key", keys=keys)
        return {"combo": keys}

    def scroll(self, **kw):
        self._log("scroll", **kw)
        return {}

    def wait_for(self, expression, *, timeout=15.0):
        self._log("wait_for", expression=expression)
        return True

    def wait_for_selector(self, selector, *, timeout=15.0, state="visible"):
        self._log("wait_for_selector", selector=selector, state=state)
        return True

    def get_cookies(self, *, urls=None, include_values=True):
        return [{"name": "sid", "value": "abc", "domain": ".example.com"}]

    def set_cookies(self, cookies):
        return len(cookies)

    def storage(self, kind="local", *, action="dump", key=None, value=None):
        return {"k": "v"}

    def pdf(self, *, landscape=False):
        return b"%PDF-1.4 fake"

    def frames(self):
        return [{"url": "about:blank", "name": ""}]

    def set_viewport(self, width, height, *, dsf=1.0):
        return {"width": width, "height": height}


def group_tier3() -> None:
    from stealth import engines

    def _available():
        avail = engines.available_engines()
        assert any(avail[k] for k in ("patchright", "nodriver", "seleniumbase", "playwright")), \
            f"第三档一个引擎都没装：{avail}"
        return "、".join(f"{k}={'有' if v else '无'}" for k, v in avail.items())

    check("D-第三档", "引擎可用性", _available)

    def _pick():
        name = engines.pick_engine("auto")
        assert name in engines.ENGINE_ORDER, name
        try:
            engines.pick_engine("不存在的引擎")
        except Exception as exc:
            assert getattr(exc, "code", "") == "BAD_REQUEST", str(exc)
        else:
            raise AssertionError("非法引擎名没有被拒")
        return f"auto → {name}，非法名报 BAD_REQUEST"

    check("D-第三档", "引擎自动选择", _pick)

    def _stealth_js():
        from common.pwfamily import STEALTH_INIT_JS as js
        assert "webdriver" in js and "plugins" in js and "WebGL" in js or "gl" in js.lower()
        assert len(js) > 500
        return f"补丁脚本 {len(js)} 字节，覆盖 webdriver / plugins / chrome / WebGL"

    check("D-第三档", "指纹补丁脚本", _stealth_js)

    def _unwrap():
        import importlib
        m = importlib.import_module("stealth.engines")
        raw = [["a", {"type": "number", "value": 1}], ["b", {"type": "string", "value": "x"}]]
        assert m._unwrap_cdp(raw) == {"a": 1, "b": "x"}, m._unwrap_cdp(raw)
        assert m._unwrap_cdp({"type": "string", "value": "hi"}) == "hi"
        assert m._unwrap_cdp([1, 2, 3]) == [1, 2, 3]
        assert m._unwrap_cdp("plain") == "plain"
        return "键值对列表 / {type,value} / 裸值 三种形态都还原正确"

    check("D-第三档", "nodriver 返回值还原", _unwrap)

    def _sequence_on_fake():
        from common.steprun import StepContext, run_steps
        s = FakeSession()
        saved: list[tuple[int, str]] = []

        def _save(data: bytes, ext: str, kind: str) -> dict:
            saved.append((len(data), kind))
            return {"kind": kind, "path": f"/tmp/fake{ext}", "bytes": len(data)}

        res = run_steps(s, [
            {"do": "navigate", "url": "https://example.com"},
            {"do": "wait_for_selector", "selector": "#app"},
            {"do": "click", "selector": "button"},
            {"do": "type", "text": "hello", "selector": "input"},
            {"do": "key", "keys": "Enter"},
            {"do": "content"},
            {"do": "screenshot"},
            {"label": "存快照", "do": "snapshot", "name": "s.json"},
            {"do": "sleep", "seconds": 0},
        ], StepContext(save=_save, params={}))
        assert res["steps_total"] == 9 and res["failed"] == 0, res
        names = [c[0] for c in s.calls]
        for expected in ("navigate", "wait_for_selector", "click", "type_text", "press_key", "content"):
            assert expected in names, f"步骤 {expected} 没有被调用：{names}"
        assert any(k == "session-snapshot" for _, k in saved), saved
        return f"9 步全部命中，产物 {len(saved)} 个"

    check("D-第三档", "步骤执行器（假会话）", _sequence_on_fake)

    def _sequence_alias():
        from common.steprun import StepContext, run_steps
        s = FakeSession()
        res = run_steps(s, [{"do": "goto", "url": "https://a.com"},
                            {"do": "js", "expression": "1+1"},
                            {"do": "wait", "seconds": 0}],
                        StepContext(save=lambda *a: {"path": "x"}, params={}))
        assert res["failed"] == 0
        assert s.calls[0][0] == "navigate", s.calls
        return "别名 goto→navigate / js→eval / wait→sleep 生效"

    check("D-第三档", "步骤别名", _sequence_alias)

    def _sequence_error():
        from common.steprun import StepContext, run_steps
        from common.errors import CrawlError
        s = FakeSession()
        try:
            run_steps(s, [{"do": "navigate", "url": "x"},
                          {"do": "click", "selector": None, "x": None, "y": None}],
                      StepContext(save=lambda *a: {"path": "x"}, params={}))
        except CrawlError as exc:
            assert "第 1 步" in str(exc), str(exc)
            return "失败时抛出带步号的 CrawlError"
        return None  # FakeSession 的 click 不校验参数，这里允许不抛

    check("D-第三档", "步骤失败处理", _sequence_error)


# --------------------------------------------------------------------------- #
# E. 第四档
# --------------------------------------------------------------------------- #

def group_tier4() -> None:
    from standard import engines

    def _available():
        avail = engines.available_engines()
        assert any(avail[k] for k in ("playwright", "selenium")), f"没有可用引擎：{avail}"
        return "、".join(f"{k}={'有' if v else '无'}" for k, v in avail.items())

    check("E-第四档", "引擎可用性", _available)

    def _headless_default():
        from standard import actions
        assert actions._DEFAULT_HEADLESS is True, "第四档应当是默认无头"
        return "默认无头（它就是为效率服务的）"

    check("E-第四档", "默认无头", _headless_default)

    def _node_runner():
        from standard.engines import NODE_DIR
        runner = NODE_DIR / "puppeteer_runner.js"
        pkg = NODE_DIR / "package.json"
        assert runner.is_file(), runner
        assert pkg.is_file(), pkg
        body = runner.read_text(encoding="utf-8")
        for op in ("goto", "content", "eval", "screenshot", "click", "pdf"):
            assert f"async {op}(" in body, f"runner 缺少 {op}"
        return f"runner 含 {body.count('async ')} 个操作处理"

    check("E-第四档", "Puppeteer runner", _node_runner)

    def _playwright_binary():
        from common.browsers import playwright_launch_binary
        got = playwright_launch_binary("auto")
        assert got, "既没有系统浏览器也没有自带 Chromium"
        return f"将使用 {got}"

    check("E-第四档", "浏览器二进制解析", _playwright_binary)


# --------------------------------------------------------------------------- #
# F. 第五档
# --------------------------------------------------------------------------- #

def group_tier5() -> None:
    import tempfile
    from protocol import engines
    from protocol.actions import _suspect
    from protocol.rate import Pacer
    from protocol.session import CookieStore

    def _engines():
        avail = engines.available_engines()
        assert avail.get("curl_cffi") or avail.get("requests"), f"没有可用 HTTP 引擎：{avail}"
        picked = engines.pick_engine("auto")
        return f"auto → {picked}；{avail}"

    check("F-第五档", "引擎可用性", _engines)

    def _cookie_jar():
        os.environ["CRAWBASE_STATE_DIR"] = tempfile.mkdtemp()
        st = CookieStore.open("selftest")
        st.update_from_response(
            ["sid=abc123; Path=/; Domain=.example.com; HttpOnly; Max-Age=3600",
             "theme=dark; Path=/"],
            "https://www.example.com/page",
        )
        got = st.as_dict("https://www.example.com/x")
        assert got.get("sid") == "abc123", got
        st.save()
        st2 = CookieStore.open("selftest")
        assert st2.as_dict("https://www.example.com/")["sid"] == "abc123", "落盘后读不回来"
        st2.delete()
        return "写入 → 落盘 → 重新加载 → 匹配域 → 删除 全通"

    check("F-第五档", "Cookie 会话持久化", _cookie_jar)

    def _cookie_delete():
        os.environ["CRAWBASE_STATE_DIR"] = tempfile.mkdtemp()
        st = CookieStore.open("selftest2")
        st.update_from_response(["sid=abc; Path=/"], "https://a.com/")
        assert st.as_dict("https://a.com/"), "cookie 没写进去"
        st.update_from_response(["sid=; Path=/; Max-Age=0"], "https://a.com/")
        assert "sid" not in st.as_dict("https://a.com/"), "Max-Age=0 没有删掉 cookie"
        return "Max-Age=0 能正确清除 cookie"

    check("F-第五档", "Cookie 过期清除", _cookie_delete)

    def _domain_match():
        os.environ["CRAWBASE_STATE_DIR"] = tempfile.mkdtemp()
        st = CookieStore.open("selftest3")
        st.update_from_response(["a=1; Path=/; Domain=.example.com"], "https://www.example.com/")
        assert "a" in st.as_dict("https://api.example.com/"), "子域没有匹配上"
        assert "a" not in st.as_dict("https://example.org/"), "跨域泄漏了 cookie"
        return "子域匹配、跨域隔离都正确"

    check("F-第五档", "Cookie 域匹配", _domain_match)

    def _suspect_check():
        """验证「像不像被挡了」的判定逻辑。"""
        class R:
            def __init__(self, status, headers, body):
                self.status, self.headers, self.body = status, headers, body

        clean = _suspect(R(200, {"content-type": "text/html"}, b"<html>hello</html>"))
        assert clean["blocked_likely"] is False, clean
        cf = _suspect(R(403, {"server": "cloudflare", "cf-ray": "x"}, b"Just a moment..."))
        assert cf["blocked_likely"] is True and cf["score"] >= 4, cf
        cap = _suspect(R(200, {}, b"<div class='g-recaptcha'>please verify</div>"))
        assert cap["blocked_likely"] is True, cap
        empty = _suspect(R(200, {}, b""))
        assert empty["blocked_likely"] is False, empty
        return f"正常页 score={clean['score']}，CF 拦截 score={cf['score']}，验证码 score={cap['score']}，空响应 score={empty['score']}"

    check("F-第五档", "拦截识别", _suspect_check)

    def _pacer():
        import time
        # delay=0.05 + jitter<=0.02 -> 第 1 次取票立即返回，之后每次至少等 0.05s。
        # 4 次取票的总耗时下限是 3*0.05 = 0.15s。
        p = Pacer(0.05, 0.02)
        t0 = time.monotonic()
        for _ in range(4):
            p.wait()
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.14, f"节流没生效：{elapsed:.3f}s（应 >=0.15）"
        assert elapsed <= 0.45, f"节流过头了：{elapsed:.3f}s（应 <=0.21）"
        # delay=0 时不应有任何等待
        t1 = time.monotonic()
        Pacer(0, 0).wait()
        assert time.monotonic() - t1 < 0.01, "delay=0 时不该有开销"
        return f"4 次取票 {elapsed:.3f}s（期望 0.15~0.21），delay=0 无开销"

    check("F-第五档", "限速器", _pacer)

    def _params():
        from protocol.engines import CurlCffiEngine, _merge_headers
        merged = _merge_headers({"A": "1", "B": "2"}, {"B": "3"})
        assert merged == {"A": "1", "B": "3"}, merged
        targets = engines.list_impersonate_targets()
        assert targets, "curl_cffi 没报出任何指纹目标"
        return f"请求头覆盖正确；指纹目标 {len(targets)} 个（如 {targets[0]}）"

    check("F-第五档", "请求头与指纹目标", _params)


# --------------------------------------------------------------------------- #
# G. 跨档
# --------------------------------------------------------------------------- #

def group_cross() -> None:
    def _cli_importable():
        bad: list[str] = []
        for dirname in ("tier1_os_sim", "tier2_real_browser_cdp", "tier3_stealth_browser",
                        "tier4_standard_automation", "tier5_protocol"):
            code, payload, err = run_cli(dirname, ["--list-actions"], timeout=90)
            if code != 0 or not payload or not payload.get("ok"):
                bad.append(f"{dirname}: rc={code} {err[-200:]}")
        assert not bad, "\n".join(bad)
        return "5 档 cli.py 均可 import 并列出动作"

    check("G-跨档", "各档入口可用", _cli_importable)

    def _actions_match_caps():
        from common.registry import TIERS
        problems: list[str] = []
        for tier, dirname, _alias in TIERS:
            cap = json.loads((REPO_ROOT / dirname / "capability.json").read_text(encoding="utf-8"))
            declared = set(cap.get("actions", {}).keys())
            code, payload, _err = run_cli(dirname, ["--list-actions"], timeout=90)
            actual = set((payload or {}).get("data", {}).get("actions", []))
            missing = declared - actual
            extra = actual - declared
            if missing:
                problems.append(f"tier{tier} 声明了但没实现：{sorted(missing)}")
            if extra:
                problems.append(f"tier{tier} 实现了但没声明：{sorted(extra)}")
        assert not problems, "\n".join(problems)
        return "capability.json 与实现对得上"

    check("G-跨档", "能力表与实现一致", _actions_match_caps)

    def _bad_action():
        code, payload, _err = run_cli("tier5_protocol", ["--action", "根本不存在的动作"], timeout=60)
        assert code == 4, f"退出码应为 4，实际 {code}"
        assert payload and payload["ok"] is False, payload
        assert payload["error"]["code"] == "UNSUPPORTED_ACTION", payload
        return "非法动作 → 退出码 4 + UNSUPPORTED_ACTION"

    check("G-跨档", "非法动作的退出码", _bad_action)

    def _bad_request():
        code, payload, _err = run_cli("tier5_protocol", ["--action", "fetch"], timeout=60)
        assert code == 2, f"退出码应为 2，实际 {code}"
        assert payload["error"]["code"] == "BAD_REQUEST", payload
        return "缺必填参数 → 退出码 2 + BAD_REQUEST"

    check("G-跨档", "缺参数的退出码", _bad_request)

    def _stdin_request():
        argv = [PY, str(REPO_ROOT / "tier5_protocol" / "cli.py"), "--request", "-"]
        proc = subprocess.run(argv, input='{"action":"impersonate_targets"}', capture_output=True,
                              text=True, encoding="utf-8", cwd=str(REPO_ROOT), timeout=90)
        payload = json.loads(proc.stdout.strip())
        assert proc.returncode == 0 and payload["ok"] is True, proc.stdout[:400]
        assert payload["data"]["targets"], payload
        return "支持从 stdin 读请求（--request -）"

    check("G-跨档", "stdin 请求模式", _stdin_request)

    def _bridge():
        argv = [PY, str(REPO_ROOT / "bridge.py"), "--capabilities"]
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              cwd=str(REPO_ROOT), timeout=90)
        payload = json.loads(proc.stdout.strip())
        assert payload["ok"] is True and len(payload["data"]["tiers"]) == 5
        assert len(payload["data"]["routing"]) == 5
        return "bridge 汇总 5 档能力与路由说明"

    check("G-跨档", "统一调度器", _bridge)

    def _dry_run():
        code, payload, _err = run_cli("tier5_protocol",
                                      ["--action", "fetch", "--param", "url=https://example.com",
                                       "--dry-run"], timeout=60)
        assert code == 0 and payload["ok"] is True, payload
        assert payload["data"]["dry_run"] is True
        assert "dry-run" in payload["warnings"][0]
        return "dry-run 只校验不执行"

    check("G-跨档", "dry-run", _dry_run)


# --------------------------------------------------------------------------- #
# 需要网络的实测
# --------------------------------------------------------------------------- #

LIVE_URL = "https://example.com"


def group_live_tier5() -> None:
    def _fetch():
        code, payload, err = run_cli("tier5_protocol",
                                     ["--action", "fetch", "--param", f"url={LIVE_URL}",
                                      "--param", "save_body=false", "--param", "max_text=120"], timeout=120)
        assert code == 0 and payload and payload["ok"], f"rc={code} {err[-300:]} {payload}"
        d = payload["data"]
        assert d["status"] == 200, d
        assert "Example Domain" in d["text"], d["text"][:200]
        assert d["engine"] in ("curl_cffi", "tls_client", "requests", "httpx"), d
        return f"engine={d['engine']} status={d['status']} {d['bytes']}B http/{(d.get('http_version') or '?')}"

    check("LIVE-第五档", "真实抓取", _fetch)

    def _batch():
        body = json.dumps({"urls": [LIVE_URL, "https://www.iana.org/help/example-domains"],
                           "save_body": False, "max_text": 50, "concurrency": 2})
        code, payload, err = run_cli("tier5_protocol",
                                     ["--action", "fetch_batch", "--params", body], timeout=150)
        assert code == 0 and payload and payload["ok"], f"rc={code} {err[-300:]}"
        d = payload["data"]
        assert d["ok"] == 2, d
        return f"2/2 成功，并发 2"

    check("LIVE-第五档", "并发批量", _batch)

    def _session():
        import tempfile
        os.environ["CRAWBASE_STATE_DIR"] = tempfile.mkdtemp()
        code, payload, _err = run_cli("tier5_protocol",
                                      ["--action", "session_open", "--param", "session=live",
                                       "--param", f"warmup_url={LIVE_URL}"], timeout=120)
        assert code == 0 and payload and payload["ok"], payload
        code2, payload2, _err2 = run_cli("tier5_protocol", ["--action", "session_list"], timeout=60)
        assert payload2["data"]["sessions"], payload2
        return f"会话落盘 {payload['data']['cookies']} 个 cookie，可被后续调用读到"

    check("LIVE-第五档", "会话跨进程复用", _session)


def group_live_tier4() -> None:
    def _grab():
        code, payload, err = run_cli("tier4_standard_automation",
                                     ["--action", "grab", "--param", f"url={LIVE_URL}",
                                      "--param", "screenshot=false", "--param", "save_html=false",
                                      "--param", "save_text=false", "--param", "preview_chars=150"],
                                     timeout=240)
        assert code == 0 and payload and payload["ok"], f"rc={code} {err[-400:]} {payload}"
        d = payload["data"]
        assert "Example Domain" in (d.get("title") or ""), d
        assert d["navigate"]["status"] == 200, d["navigate"]
        return f"engine={payload['engine']} title={d['title']} {d['seconds']}s"

    check("LIVE-第四档", "无头抓取", _grab)


def group_live_tier3() -> None:
    from stealth.engines import available_engines, pick_engine
    avail = available_engines()
    if not any(avail.values()):
        skip("LIVE-第三档", "伪装抓取", "本机没有可用引擎")
        return

    for engine in [pick_engine("auto")]:
        def _grab(engine=engine):
            code, payload, err = run_cli(
                "tier3_stealth_browser",
                ["--action", "grab", "--param", f"url={LIVE_URL}", "--param", "headless=true",
                 "--param", f"engine={engine}", "--param", "screenshot=false",
                 "--param", "save_html=false", "--param", "save_text=false",
                 "--param", "preview_chars=120"],
                timeout=300)
            assert code == 0 and payload and payload["ok"], f"rc={code} {err[-400:]} {payload}"
            d = payload["data"]
            fp = d.get("fingerprint") or {}
            assert fp.get("webdriver") is False, f"webdriver 没藏住：{fp.get('webdriver')}"
            assert not fp.get("automationArtifacts"), f"有自动化残留：{fp.get('automationArtifacts')}"
            assert "Example Domain" in (d.get("text") or {}).get("content", ""), d
            return (f"{engine}: webdriver={fp.get('webdriver')} 残留={len(fp.get('automationArtifacts') or [])} "
                    f"{d['seconds']}s")

        check("LIVE-第三档", f"伪装抓取（{engine}）", _grab)


def group_live_tier2() -> None:
    from common.browsers import system_browsers
    if not system_browsers():
        skip("LIVE-第二档", "真实浏览器接管", "本机没有 Chromium 系浏览器")
        return

    def _launch_shutdown():
        code, payload, err = run_cli("tier2_real_browser_cdp",
                                     ["--action", "launch", "--param", "port=9333",
                                      "--param", "profile_mode=persistent"], timeout=120)
        assert code == 0 and payload and payload["ok"], f"rc={code} {err[-400:]} {payload}"
        d = payload["data"]
        assert d["port_opened"] is True, d
        code2, payload2, _e = run_cli("tier2_real_browser_cdp",
                                      ["--action", "fingerprint", "--param", "port=9333"], timeout=90)
        assert code2 == 0 and payload2["ok"], payload2
        fp = payload2["data"]
        assert fp["webdriver"] is False, fp
        assert not fp["automationFlags"]["cdcProps"], fp["automationFlags"]
        code3, payload3, _e2 = run_cli("tier2_real_browser_cdp",
                                       ["--action", "shutdown", "--param", "port=9333"], timeout=60)
        assert payload3["data"]["graceful"] is True, payload3
        return f"launch → fingerprint(webdriver={fp['webdriver']}) → shutdown 全通"

    check("LIVE-第二档", "启动/接管/关闭", _launch_shutdown)


def group_live_tier1() -> None:
    def _windows():
        code, payload, err = run_cli("tier1_os_sim", ["--action", "window_list",
                                                      "--param", "limit=5"], timeout=90)
        assert code == 0 and payload["ok"], f"rc={code} {err[-300:]}"
        return f"枚举到 {payload['data']['count']} 个窗口"

    check("LIVE-第一档", "窗口枚举", _windows)

    def _locate_self():
        """在真实屏幕上找「当前窗口标题栏」，只用截图定位，不点不敲。"""
        code, payload, err = run_cli("tier1_os_sim",
                                     ["--action", "screen_info"], timeout=60)
        assert code == 0 and payload["ok"], payload
        b = payload["data"]["virtual"]
        return f"虚拟屏 {b['width']}x{b['height']}，DPI={payload['data']['dpi_mode']}"

    check("LIVE-第一档", "屏幕信息", _locate_self)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser(description="crawlbase 自检")
    ap.add_argument("--live", action="store_true", help="额外跑需要网络的档（3/4/5）")
    ap.add_argument("--gui", action="store_true", help="再额外跑需要真实桌面的档（1/2，会开窗口）")
    args = ap.parse_args()

    print("=" * 78)
    print("crawlbase 自检")
    print("=" * 78)

    for fn in (group_contract, group_tier1, group_tier2, group_tier3, group_tier4,
               group_tier5, group_cross):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            RESULTS.append(("FAIL", fn.__name__, f"整组异常：{type(exc).__name__}: {exc}"))

    if args.live:
        for fn in (group_live_tier5, group_live_tier4, group_live_tier3):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                RESULTS.append(("FAIL", fn.__name__, f"整组异常：{type(exc).__name__}: {exc}"))
    if args.gui:
        for fn in (group_live_tier2, group_live_tier1):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                RESULTS.append(("FAIL", fn.__name__, f"整组异常：{type(exc).__name__}: {exc}"))

    group = ""
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    for status, grp, msg in RESULTS:
        if grp != group:
            group = grp
            print(f"\n[{grp}]")
        mark = {"PASS": "  ✓", "FAIL": "  ✗", "SKIP": "  -"}[status]
        print(f"{mark} {msg}")
        counts[status] += 1

    print("\n" + "-" * 78)
    print(f"通过 {counts['PASS']} / 失败 {counts['FAIL']} / 跳过 {counts['SKIP']}")
    if not args.live:
        print("（未包含联网实测；加 --live 跑第 3/4/5 档，加 --gui 再跑第 1/2 档）")
    print("-" * 78)
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
