"""crawlbase 公共契约层。

所有 tier 共用同一套「JSON 进 / JSON 出」协议，便于被其他 Agent 以子进程方式调用。

设计约束（务必遵守）：
1. **stdout 只允许出现一个 JSON 对象**，其他一律走 stderr。
2. 任何异常都必须被翻译成结构化错误信封，绝不允许 traceback 直冲 stdout。
3. 进程退出码语义固定，见 errors.ExitCode。
"""

from .envelope import PROTOCOL, Result, emit_error, emit_ok, run_cli
from .errors import CrawlError, ExitCode, exit_code_for

__all__ = [
    "PROTOCOL",
    "Result",
    "run_cli",
    "emit_ok",
    "emit_error",
    "CrawlError",
    "ExitCode",
    "exit_code_for",
]
