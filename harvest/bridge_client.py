"""bridge.py 的进程级客户端 —— harvest 与五档能力之间的唯一通道。

遵循仓库契约：stdin 喂请求 JSON（--request -），stdout 读一个 JSON 信封，
退出码 0..5 语义固定。harvest 自身不做任何 HTTP / 浏览器操作。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: 这些错误码意味着「目标站点在拦我们」—— 调用方应熔断而不是重试
BLOCKING_CODES = {"BLOCKED", "CHALLENGE_DETECTED"}

#: 这些错误码意味着「环境/参数问题」—— 重试也没用，需要人来看
FATAL_CODES = {"BAD_REQUEST", "INVALID_JSON", "UNSUPPORTED_ACTION", "NOT_IMPLEMENTED",
               "MISSING_DEPENDENCY", "BROWSER_NOT_FOUND"}


class BridgeError(RuntimeError):
    """bridge 调用失败。code 与信封 error.code 对齐。"""

    def __init__(self, code: str, message: str, *, hint: str | None = None,
                 detail: dict | None = None, exit_code: int = 1):
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.detail = detail or {}
        self.exit_code = exit_code

    @property
    def is_blocking(self) -> bool:
        return self.code in BLOCKING_CODES

    @property
    def is_fatal(self) -> bool:
        return self.code in FATAL_CODES


@dataclass
class BridgeReply:
    ok: bool
    action: str
    tier: int | None = None
    data: dict = field(default_factory=dict)
    error: dict | None = None
    warnings: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    exit_code: int = 0

    @property
    def blocked(self) -> bool:
        return bool(self.error and self.error.get("code") in BLOCKING_CODES)


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


class BridgeClient:
    """每次调用起一个 bridge.py 子进程；有状态的东西（浏览器、会话）由 bridge 侧持有。"""

    def __init__(self, *, python: str | None = None, default_timeout_s: float = 90.0):
        self.python = python or os.environ.get("CRAWBASE_PYTHON") or sys.executable
        self.default_timeout_s = default_timeout_s

    def call(self, tier: int, action: str, params: dict | None = None, *,
             timeout_s: float | None = None, artifacts_dir: str | Path | None = None) -> BridgeReply:
        request: dict = {
            "protocol": "crawlbase/1",
            "action": action,
            "params": params or {},
            "timeout_s": timeout_s or self.default_timeout_s,
        }
        if artifacts_dir:
            request["artifacts_dir"] = str(artifacts_dir)
        argv = [self.python, str(REPO_ROOT / "bridge.py"), str(tier), "--request", "-"]
        try:
            proc = subprocess.run(
                argv,
                # Windows 子进程 stdin 可能使用 cp936；ASCII JSON 转义保证中文和换行无损。
                input=json.dumps(request, ensure_ascii=True),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=str(REPO_ROOT),
                timeout=(timeout_s or self.default_timeout_s) + 30,
            )
        except subprocess.TimeoutExpired as exc:
            raise BridgeError("TIMEOUT", f"bridge 子进程超时（>{(timeout_s or self.default_timeout_s) + 30:.0f}s）",
                              detail={"tier": tier, "action": action}) from exc

        raw = (proc.stdout or "").strip()
        if not raw:
            stderr_tail = (proc.stderr or "").strip()[-400:]
            raise BridgeError("RUNTIME_ERROR",
                              f"bridge 没有输出 JSON（exit={proc.returncode}）",
                              detail={"stderr_tail": stderr_tail, "tier": tier, "action": action})
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BridgeError("RUNTIME_ERROR", f"bridge 输出不是合法 JSON：{exc}",
                              detail={"stdout_head": raw[:400]}) from exc

        reply = BridgeReply(
            ok=bool(envelope.get("ok")),
            tier=envelope.get("tier"),
            action=str(envelope.get("action") or action),
            data=envelope.get("data") or {},
            error=envelope.get("error"),
            warnings=envelope.get("warnings") or [],
            meta=envelope.get("meta") or {},
            exit_code=proc.returncode,
        )
        if not reply.ok:
            err = reply.error or {}
            raise BridgeError(str(err.get("code") or "RUNTIME_ERROR"),
                              str(err.get("message") or "unknown"),
                              hint=err.get("hint"), detail=err.get("detail"),
                              exit_code=proc.returncode)
        return reply

    # ---- 语义化快捷方式（固定走第 2 档） ----

    def status(self, port: int = 9222) -> dict:
        return self.call(2, "status", {"port": port}, timeout_s=20).data

    def launch(self, *, port: int = 9222, browser: str = "auto",
               profile_mode: str = "persistent", url: str | None = None) -> dict:
        params: dict = {"port": port, "browser": browser, "profile_mode": profile_mode}
        if url:
            params["url"] = url
        return self.call(2, "launch", params, timeout_s=60).data

    def cookies(self, *, port: int = 9222, urls: list[str] | None = None,
                include_values: bool = False) -> list[dict]:
        data = self.call(2, "cookies", {"port": port, "urls": urls or [],
                                        "include_values": include_values}, timeout_s=30).data
        return data.get("cookies") or []

    def sequence(self, steps: list[dict], *, port: int = 9222, timeout_s: float | None = None) -> list[dict]:
        """一次进程调用串多步（navigate → wait → eval …），共用一个 CDP 会话。

        返回按序排列的 results[].data 列表；失败会抛 BridgeError（sequence 首个
        失败步骤即中断，除非该步带 continue_on_error）。
        """
        data = self.call(2, "sequence", {"steps": steps, "port": port},
                         timeout_s=timeout_s).data
        return [r.get("data") or {} for r in (data.get("results") or [])]

    def shutdown(self, port: int = 9222) -> dict:
        return self.call(2, "shutdown", {"port": port}, timeout_s=30).data
