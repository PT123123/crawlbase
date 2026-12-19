"""兼容层：浏览器探测的实现已经统一到 `common/browsers.py`。

这里只做转发，保留 `from . import browsers` 这种档内自洽的写法。
新代码请直接 `from common.browsers import ...`。
"""

from common.browsers import (  # noqa: F401
    CANDIDATES,
    DEFAULT_ORDER,
    USER_DATA_DIRS,
    find_browser,
    find_system_browser,
    normalize_name,
    playwright_bundled_chromium,
    playwright_channel,
    real_user_data_dir,
    resolve_executable,
    system_browsers,
    which,
)

__all__ = [
    "CANDIDATES", "DEFAULT_ORDER", "USER_DATA_DIRS",
    "find_browser", "find_system_browser", "normalize_name",
    "playwright_bundled_chromium", "playwright_channel", "real_user_data_dir",
    "resolve_executable", "system_browsers", "which",
]
