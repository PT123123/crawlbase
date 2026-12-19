"""统一错误模型。

把「哪个档都可能出的错」收敛成稳定字符串码，调用方（其他 Agent）可以据此做分支，
而不必去猜 stderr 文本。"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """进程退出码语义。其他 Agent 可以只看退出码做粗粒度判断。"""

    OK = 0
    RUNTIME_ERROR = 1  # 执行过程中失败（网络、超时、找不到目标…）
    BAD_REQUEST = 2  # 请求本身不合法（缺参数、JSON 语法错）
    MISSING_DEPENDENCY = 3  # 本机缺少该档所需依赖 / 浏览器
    UNSUPPORTED = 4  # 该档不支持这个 action
    BLOCKED = 5  # 被目标站点识别 / 拦截 / 出验证码


#: 错误码 -> 退出码
_CODE_TO_EXIT: dict[str, ExitCode] = {
    "BAD_REQUEST": ExitCode.BAD_REQUEST,
    "INVALID_JSON": ExitCode.BAD_REQUEST,
    "UNSUPPORTED_ACTION": ExitCode.UNSUPPORTED,
    "UNSUPPORTED_PARAM": ExitCode.UNSUPPORTED,
    "MISSING_DEPENDENCY": ExitCode.MISSING_DEPENDENCY,
    "BROWSER_NOT_FOUND": ExitCode.MISSING_DEPENDENCY,
    "NOT_IMPLEMENTED": ExitCode.UNSUPPORTED,
    "BLOCKED": ExitCode.BLOCKED,
    "CHALLENGE_DETECTED": ExitCode.BLOCKED,
    "RUNTIME_ERROR": ExitCode.RUNTIME_ERROR,
    "CONNECT_FAILED": ExitCode.RUNTIME_ERROR,
    "TIMEOUT": ExitCode.RUNTIME_ERROR,
    "TARGET_NOT_FOUND": ExitCode.RUNTIME_ERROR,
    "NAVIGATION_FAILED": ExitCode.RUNTIME_ERROR,
    "HTTP_ERROR": ExitCode.RUNTIME_ERROR,
    "SESSION_NOT_FOUND": ExitCode.RUNTIME_ERROR,
}


class CrawlError(Exception):
    """带稳定错误码的业务异常。

    各档内部只抛这个（或它的子类），由 envelope.run_cli 统一转成 JSON 信封。
    """

    code: str = "RUNTIME_ERROR"

    def __init__(self, message: str, *, code: str | None = None, hint: str | None = None, detail=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.hint = hint
        self.detail = detail

    @property
    def exit_code(self) -> ExitCode:
        return _CODE_TO_EXIT.get(self.code, ExitCode.RUNTIME_ERROR)

    def to_dict(self) -> dict:
        out: dict = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.detail is not None:
            out["detail"] = self.detail
        return out


class BadRequest(CrawlError):
    code = "BAD_REQUEST"


class MissingDependency(CrawlError):
    code = "MISSING_DEPENDENCY"


class UnsupportedAction(CrawlError):
    code = "UNSUPPORTED_ACTION"


class Blocked(CrawlError):
    code = "BLOCKED"


def exit_code_for(exc: BaseException) -> ExitCode:
    if isinstance(exc, CrawlError):
        return exc.exit_code
    return ExitCode.RUNTIME_ERROR


def dep_error(package: str, *, tier: str, install: str) -> MissingDependency:
    """统一的「缺依赖」错误构造器，hint 里直接给可复制粘贴的安装命令。"""
    return MissingDependency(
        f"缺少依赖 {package!r}（{tier} 需要）",
        hint=f"安装：{install}",
        detail={"package": package, "tier": tier},
    )
