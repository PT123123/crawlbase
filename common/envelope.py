"""请求 / 响应信封 —— 所有档位共用的对外契约。

调用方式（其他 Agent 视角）：

    python <tier>/cli.py --request req.json
    python <tier>/cli.py --action fetch --param url=https://example.com --pretty
    echo '{"action":"capabilities"}' | python <tier>/cli.py --request -

stdout 恒为一个 JSON 对象：

    {
      "protocol": "crawlbase/1",
      "ok": true,
      "tier": 5,
      "tier_name": "protocol",
      "engine": "curl_cffi",
      "action": "fetch",
      "data": {...},
      "artifacts": [{"kind":"html","path":"...","bytes":1234}],
      "warnings": [],
      "meta": {"elapsed_ms": 812}
    }

失败时 ok=false，并给出 error.code / error.message / error.hint，退出码见 errors.ExitCode。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .errors import BadRequest, CrawlError, ExitCode, exit_code_for

PROTOCOL = "crawlbase/1"

#: 强制 UTF-8，避免 Windows 控制台默认 GBK 把中文/emoji 打成问号
def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def _default_artifacts_dir(tier_dir: Path) -> Path:
    """产物默认落在 <repo>/.artifacts/tierN/ 下，不污染用户目录。"""
    repo = tier_dir.parent
    name = f"tier{tier_dir.name.split('_', 1)[0].removeprefix('tier')}"
    d = repo / ".artifacts" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Request:
    """一次调用的入参。handler 通过 `req.param(...)` 取值。"""

    action: str
    params: dict[str, Any] = field(default_factory=dict)
    artifacts_dir: Path | None = None
    timeout_s: float = 60.0
    dry_run: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def param(self, key: str, default: Any = None) -> Any:
        if key in self.params:
            return self.params[key]
        return default

    def require(self, key: str) -> Any:
        if key not in self.params or self.params[key] in (None, ""):
            raise BadRequest(
                f"缺少必填参数 {key!r}",
                hint=f"在请求里加 {{\"params\": {{\"{key}\": ...}}}}，或用 --param {key}=VALUE",
            )
        return self.params[key]

    def out_dir(self, tier_dir: Path) -> Path:
        d = self.artifacts_dir or _default_artifacts_dir(tier_dir)
        d.mkdir(parents=True, exist_ok=True)
        return d


class Result:
    """响应构造器。handler 往里写 data / artifacts / warnings / meta。"""

    def __init__(self, tier: int, tier_name: str, action: str):
        self.tier = tier
        self.tier_name = tier_name
        self.action = action
        self.engine: str | None = None
        self.data: dict[str, Any] = {}
        self.artifacts: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.meta: dict[str, Any] = {}

    def set_engine(self, name: str) -> None:
        self.engine = name

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def add_artifact(self, path: str | os.PathLike, kind: str, **extra: Any) -> dict[str, Any]:
        p = Path(path)
        item: dict[str, Any] = {"kind": kind, "path": str(p.resolve())}
        try:
            item["bytes"] = p.stat().st_size
        except OSError:
            pass
        item.update(extra)
        self.artifacts.append(item)
        return item

    def to_dict(self, *, ok: bool, elapsed_ms: int, error: dict | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "protocol": PROTOCOL,
            "ok": ok,
            "tier": self.tier,
            "tier_name": self.tier_name,
            "engine": self.engine,
            "action": self.action,
            "meta": {**self.meta, "elapsed_ms": elapsed_ms},
        }
        if ok:
            out["data"] = self.data
            if self.artifacts:
                out["artifacts"] = self.artifacts
            if self.warnings:
                out["warnings"] = self.warnings
        else:
            out["error"] = error or {"code": "RUNTIME_ERROR", "message": "unknown"}
        return out


Handler = Callable[[Request, Result], None]


# --------------------------------------------------------------------------- #
# CLI 装配
# --------------------------------------------------------------------------- #

def _parse_params_from_kv(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in pairs:
        if "=" not in raw:
            raise BadRequest(f"--param 需要 k=v 形式，收到 {raw!r}")
        k, v = raw.split("=", 1)
        try:  # 允许 --param timeout=30 / --param flag=true / --param list=[1,2]
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def _load_request(args: argparse.Namespace, tier_dir: Path) -> Request:
    payload: dict[str, Any] = {}
    if args.request:
        if args.request == "-":
            raw_text = sys.stdin.read()
        else:
            raw_text = Path(args.request).read_text(encoding="utf-8")
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise BadRequest(f"请求 JSON 解析失败：{exc}") from exc
        if not isinstance(payload, dict):
            raise BadRequest("请求 JSON 顶层必须是对象（object）")

    params: dict[str, Any] = dict(payload.get("params") or {})
    if args.params:
        try:
            inline = json.loads(args.params)
        except json.JSONDecodeError as exc:
            raise BadRequest(f"--params 不是合法 JSON：{exc}") from exc
        if not isinstance(inline, dict):
            raise BadRequest("--params 必须是 JSON 对象")
        params.update(inline)
    params.update(_parse_params_from_kv(args.param or []))

    action = args.action or payload.get("action")
    if not action:
        raise BadRequest(
            "未指定 action",
            hint="用 --action NAME、--list-actions 查看可用动作，或写进请求 JSON 的 action 字段",
        )

    art = args.artifacts_dir or payload.get("artifacts_dir")
    timeout = args.timeout or payload.get("timeout_s") or 60.0

    return Request(
        action=str(action),
        params=params,
        artifacts_dir=Path(art) if art else None,
        timeout_s=float(timeout),
        dry_run=bool(args.dry_run or payload.get("dry_run")),
        raw=payload,
    )


def _load_capability(tier_dir: Path) -> dict[str, Any]:
    f = tier_dir / "capability.json"
    if f.is_file():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _dump(obj: dict[str, Any], pretty: bool) -> None:
    _force_utf8()
    if pretty:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    sys.stdout.write("\n")
    sys.stdout.flush()


def run_cli(
    *,
    tier: int,
    tier_name: str,
    tier_dir: Path | str,
    actions: dict[str, Handler],
    summary: str = "",
) -> int:
    """标准入口：解析参数 -> 分发 handler -> 输出 JSON 信封 -> 返回退出码。"""
    _force_utf8()
    tier_dir = Path(tier_dir)
    cap = _load_capability(tier_dir)

    parser = argparse.ArgumentParser(
        prog=f"tier{tier}/{tier_name}",
        description=summary or cap.get("summary", ""),
        add_help=True,
    )
    parser.add_argument("--request", help="请求 JSON 文件路径，'-' 表示从 stdin 读")
    parser.add_argument("--action", help="动作名")
    parser.add_argument("--params", help="内联 JSON 对象形式的参数")
    parser.add_argument("--param", action="append", metavar="K=V", help="单个参数，可重复；V 会尝试按 JSON 解析")
    parser.add_argument("--artifacts-dir", help="产物输出目录（截图/HTML 等）")
    parser.add_argument("--timeout", type=float, help="超时秒数")
    parser.add_argument("--dry-run", action="store_true", help="只做参数校验与依赖探测，不真正执行")
    parser.add_argument("--pretty", action="store_true", help="美化 JSON 输出")
    parser.add_argument("--list-actions", action="store_true", help="列出本档支持的 action")
    parser.add_argument("--capabilities", action="store_true", help="输出本档的 capability.json")
    args = parser.parse_args()

    res: Result | None = None
    t0 = time.monotonic()

    try:
        if args.capabilities:
            _dump(
                {
                    "protocol": PROTOCOL,
                    "ok": True,
                    "tier": tier,
                    "data": cap or {"_missing": "capability.json 未找到"},
                    "meta": {"elapsed_ms": int((time.monotonic() - t0) * 1000)},
                },
                args.pretty,
            )
            return int(ExitCode.OK)

        if args.list_actions and not args.action:
            # capabilities 由公共层兜底，各档不必自己实现，但列出来才方便调用方发现
            _dump(
                {
                    "protocol": PROTOCOL,
                    "ok": True,
                    "tier": tier,
                    "data": {"actions": sorted(set(actions) | {"capabilities"})},
                    "meta": {"elapsed_ms": int((time.monotonic() - t0) * 1000)},
                },
                args.pretty,
            )
            return int(ExitCode.OK)

        req = _load_request(args, tier_dir)
        res = Result(tier, tier_name, req.action)

        # action == capabilities 永远可用（由公共层兜底，各档不必自己实现）
        if req.action == "capabilities":
            res.data = cap or {"_missing": "capability.json 未找到"}
            res.set_engine("common")
        else:
            handler = actions.get(req.action)
            if handler is None:
                raise BadRequest(
                    f"{tier_name} 档不支持 action={req.action!r}",
                    code="UNSUPPORTED_ACTION",
                    hint=f"可用动作：{', '.join(sorted(actions))}",
                    detail={"supported": sorted(actions)},
                )
            if req.dry_run:
                res.data = {"dry_run": True, "action": req.action, "params": req.params}
                res.warn("dry-run：未真正执行")
            else:
                handler(req, res)

        elapsed = int((time.monotonic() - t0) * 1000)
        _dump(res.to_dict(ok=True, elapsed_ms=elapsed), args.pretty)
        return int(ExitCode.OK)

    except CrawlError as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        _emit_failure(exc, tier, tier_name, res, elapsed, args, trace=traceback.format_exc())
        return int(exc.exit_code)
    except KeyboardInterrupt:
        elapsed = int((time.monotonic() - t0) * 1000)
        _emit_failure(
            CrawlError("被中断", code="RUNTIME_ERROR"), tier, tier_name, res, elapsed, args, trace=None
        )
        return int(ExitCode.RUNTIME_ERROR)
    except Exception as exc:  # noqa: BLE001 —— 最后一层兜底，保证 stdout 永远是合法 JSON
        elapsed = int((time.monotonic() - t0) * 1000)
        wrapped = CrawlError(f"{type(exc).__name__}: {exc}")
        _emit_failure(wrapped, tier, tier_name, res, elapsed, args, trace=traceback.format_exc())
        return int(exit_code_for(exc))


def _emit_failure(
    exc: CrawlError,
    tier: int,
    tier_name: str,
    res: Result | None,
    elapsed: int,
    args: argparse.Namespace,
    *,
    trace: str | None,
) -> None:
    if trace:
        sys.stderr.write(trace)
        if not trace.endswith("\n"):
            sys.stderr.write("\n")
    if res is None:
        res = Result(tier, tier_name, getattr(args, "action", None) or "?")
    if os.environ.get("CRAWBASE_DEBUG"):
        exc.detail = {**(exc.detail or {}), "traceback": trace} if trace else exc.detail
    _dump(res.to_dict(ok=False, elapsed_ms=elapsed, error=exc.to_dict()), args.pretty)


def emit_ok(payload: dict[str, Any], *, pretty: bool = False) -> None:  # 兼容/工具用途
    _dump({"protocol": PROTOCOL, "ok": True, **payload}, pretty)


def emit_error(code: str, message: str, *, pretty: bool = False) -> None:
    _dump({"protocol": PROTOCOL, "ok": False, "error": {"code": code, "message": message}}, pretty)
