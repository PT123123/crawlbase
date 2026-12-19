"""真实浏览器的启动/接管。

这里的核心命题是「不要引入任何自动化痕迹」：

- **不加** `--enable-automation`、**不加** `--headless`、**不加** `--no-sandbox`；
- 用 `--user-data-dir` 指向一个持久化目录，登录态、扩展、字体、时区、LocalStorage 全在里面；
- 只多一个 `--remote-debugging-port`，这是唯一的技术代价。

关于 Chrome 136+ 的一个硬限制（很容易踩）：
自 Chrome 136 起，如果 `--user-data-dir` 缺省或指向**默认**配置目录，
浏览器会**忽略** `--remote-debugging-port`，端口永远不开。所以：

| profile_mode | 含义 | Chrome 136+ |
| --- | --- | --- |
| `persistent` | 专用持久化目录，登录一次后长期复用（**推荐**） | 可用 |
| `clone` | 把真实 profile 复制一份到专用目录，继承现有登录态 | 可用 |
| `system` | 直接用真实默认 profile | 通常不可用（会被忽略） |

`clone` 需要对真实 profile 做一次拷贝：只复制必要的状态文件，跳过锁文件与缓存，
不动原目录（原目录可能正被日常浏览器占用）。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

from common.errors import CrawlError, MissingDependency

from .cdp import CDPClient

#: 各浏览器的可执行文件候选路径
# 浏览器探测与 profile 定位统一在 common/browsers.py，这里只做转发：
# 免得第二/三/四档各维护一份路径表，改一处漏两处。
from common.browsers import (  # noqa: F401
    find_browser,
    find_system_browser,
    playwright_channel,
    real_user_data_dir,
    system_browsers,
)

_SKIP_NAMES = {
    "SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile",
    "LOCK", "LOG", "LOG.old", "Crashpad", "Crash Reports", "ShaderCache",
    "GrShaderCache", "component_crx_cache", "extensions_crx_cache",
    "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "BrowserMetrics", "optimization_guide_hint_cache_store",
}

#: 真正承载登录态/偏好的文件与子目录
_STATE_KEEP = {
    "Default", "Local State", "First Run", "Last Version", "Local Storage",
    "Session Storage", "IndexedDB", "WebStorage", "Preferences", "Secure Preferences",
    "Network", "Cookies", "Login Data", "Web Data", "History", "Favicons",
    "Bookmarks", "Extension State", "Extensions", "Local Extension Settings",
    "Sync Extension Settings", "Managed Extension Settings", "Service Worker",
}

#: 启动时**绝对不要**带的参数 —— 带上就等于自报家门
FORBIDDEN_ARGS = {
    "--enable-automation",
    "--headless",
    "--headless=new",
    "--headless=old",
    "--no-sandbox",
    "--disable-blink-features=AutomationControlled",  # 这个才是最大的破绽：正常人不会关它
}


def state_root() -> Path:
    from common.registry import REPO_ROOT

    d = Path(os.environ.get("CRAWBASE_STATE_DIR") or (REPO_ROOT / ".state")) / "tier2"
    d.mkdir(parents=True, exist_ok=True)
    return d


def persistent_profile_dir(browser: str) -> Path:
    d = state_root() / f"profile-{browser}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clone_profile(browser: str, *, dest: Path | None = None, force: bool = False,
                  profile_name: str = "Default") -> dict:
    """把真实 profile 的非缓存状态复制到专用目录。

    只复制登录态/偏好相关的内容，跳过锁文件与缓存；不动原目录。
    """
    src_root = real_user_data_dir(browser)
    if not src_root:
        raise CrawlError(
            f"找不到 {browser} 的真实 User Data 目录",
            code="TARGET_NOT_FOUND",
            hint="确认该浏览器至少启动过一次；或改用 profile_mode=persistent 重新登录一次",
        )
    dest = dest or persistent_profile_dir(browser)
    marker = dest / ".clone_meta.json"
    if marker.is_file() and not force:
        meta = json.loads(marker.read_text(encoding="utf-8"))
        return {**meta, "skipped": True, "reason": "已复制过，加 force=true 可覆盖"}

    copied = 0
    skipped = 0
    bytes_copied = 0

    def _copy(src: Path, dst: Path) -> None:
        nonlocal copied, skipped, bytes_copied
        if src.name in _SKIP_NAMES:
            skipped += 1
            return
        if src.is_dir():
            if src.name not in _STATE_KEEP and src.parent == src_root:
                skipped += 1
                return
            dst.mkdir(parents=True, exist_ok=True)
            for child in src.iterdir():
                _copy(child, dst / child.name)
            return
        # 单文件：只保留状态类文件，跳过明显的大二进制
        try:
            size = src.stat().st_size
        except OSError:
            skipped += 1
            return
        if size > 256 * 1024 * 1024:
            skipped += 1
            return
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
            bytes_copied += size
        except OSError:
            skipped += 1

    # 顶层状态文件
    for f in src_root.iterdir():
        if f.name == profile_name or f.name in _STATE_KEEP:
            _copy(f, dest / f.name)
    # 明确保留的 profile 子目录里的状态（Cookies / Local Storage / Preferences…）
    prof_dir = src_root / profile_name
    if prof_dir.is_dir():
        for name in ("Preferences", "Secure Preferences", "Cookies", "Local Storage",
                     "Session Storage", "IndexedDB", "WebStorage", "Local State",
                     "Login Data", "Web Data", "History", "Bookmarks", "Network",
                     "Extensions", "Extension State", "Service Worker"):
            sub = prof_dir / name
            if sub.exists():
                _copy(sub, dest / profile_name / name)
    # 顶层 Local State 里的加密密钥（Windows DPAPI 绑定当前用户，同用户复制后仍可用）
    ls = src_root / "Local State"
    if ls.is_file():
        _copy(ls, dest / "Local State")

    meta = {
        "browser": browser, "src": str(src_root), "dest": str(dest),
        "files_copied": copied, "skipped": skipped,
        "bytes_copied": bytes_copied, "at": time.time(),
    }
    marker.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def resolve_profile_dir(browser: str, mode: str, *, clone_force: bool = False) -> tuple[Path, str]:
    mode = (mode or "persistent").lower()
    if mode == "system":
        d = real_user_data_dir(browser)
        if not d:
            raise CrawlError("找不到真实 profile 目录", code="TARGET_NOT_FOUND")
        return d, "system"
    if mode == "clone":
        meta = clone_profile(browser, force=clone_force)
        return Path(meta["dest"]), "clone"
    if mode == "persistent":
        return persistent_profile_dir(browser), "persistent"
    raise CrawlError(f"未知 profile_mode={mode!r}", code="BAD_REQUEST",
                     hint="可选：persistent | clone | system")


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def wait_for_port(port: int, *, timeout: float = 25.0, host: str = "127.0.0.1") -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_in_use(port, host):
            return True
        time.sleep(0.2)
    return False


def build_args(*, port: int, user_data_dir: Path, profile_directory: str | None = None,
               headless: bool = False, extra_args: list[str] | None = None,
               url: str | None = None, restore_session: bool = True) -> list[str]:
    args = [
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",          # 让带 Origin 的 CDP 客户端也能连
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,ChromeWhatsNewUI,PrivacySandboxSettings4,OptimizationHints,CalculateNativeWinOcclusion",
        # 被遮挡/最小化时 Edge 会停帧节流，合成输入（Input.*）会永远等不到帧而超时
        "--disable-backgrounding-occluded-windows",
        "--disable-background-networking",
        "--disable-sync",
        "--metrics-recording-only",
        "--no-service-autorun",
        "--password-store=basic",
        "--use-mock-keychain",
        "--hide-crash-restore-bubble",
    ]
    if profile_directory:
        args.append(f"--profile-directory={profile_directory}")
    if restore_session:
        args.append("--restore-last-session")
    if headless:
        # 第二档正常情况下不无头：无头本身就是一个强信号。允许但明确警告。
        args.append("--headless=new")
    for a in extra_args or []:
        flag = a.split("=", 1)[0]
        if flag in FORBIDDEN_ARGS:
            raise CrawlError(
                f"拒绝附加参数 {flag}（它会暴露自动化痕迹，第二档的意义就是不带这些）",
                code="BAD_REQUEST",
                hint="如确实需要，请改用第四档（标准自动化），那里允许 headless 等参数",
            )
        args.append(a)
    if url:
        args.append(url)
    return args


def launch(
    *,
    port: int = 9222,
    browser: str = "auto",
    profile_mode: str = "persistent",
    profile_directory: str | None = None,
    headless: bool = False,
    extra_args: list[str] | None = None,
    url: str | None = None,
    timeout: float = 30.0,
    clone_force: bool = False,
    reuse: bool = True,
) -> dict:
    """启动（或复用）一个带调试端口的真实浏览器。"""
    if reuse and port_in_use(port):
        client = CDPClient(port=port)
        try:
            ver = client.version()
        except CrawlError:
            ver = {}
        return {
            "launched": False, "reused": True, "port": port,
            "browser": (ver.get("Browser") or "").split("/")[0] or "unknown",
            "version": ver.get("Browser"),
            "note": "端口上已经有浏览器在跑了，直接复用",
        }

    name, exe = find_browser(browser)
    user_dir, mode_used = resolve_profile_dir(name, profile_mode, clone_force=clone_force)
    args = build_args(port=port, user_data_dir=user_dir, profile_directory=profile_directory,
                      headless=headless, extra_args=extra_args, url=url)

    creationflags = 0
    if os.name == "nt":
        creationflags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        proc = subprocess.Popen([str(exe), *args], creationflags=creationflags,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        raise CrawlError(f"启动浏览器失败：{exc}", code="RUNTIME_ERROR") from exc

    opened = wait_for_port(port, timeout=timeout)
    result: dict = {
        "launched": True, "reused": False, "pid": proc.pid, "port": port,
        "browser": name, "exe": str(exe),
        "profile_dir": str(user_dir), "profile_mode": mode_used,
        "args": args, "headless": headless,
    }
    if not opened:
        result["port_opened"] = False
        if mode_used == "system":
            raise CrawlError(
                f"浏览器起来了，但调试端口 {port} 没开。",
                code="CONNECT_FAILED",
                hint="Chrome/Edge 136+ 在 --user-data-dir 指向默认配置目录时会忽略 "
                     "--remote-debugging-port。请改用 profile_mode=clone 或 persistent。",
                detail=result,
            )
        raise CrawlError(
            f"浏览器已启动（pid={proc.pid}）但 {timeout}s 内调试端口 {port} 未就绪。",
            code="CONNECT_FAILED",
            hint="可能被安全软件拦了；确认没有另一个实例占用同一个 user-data-dir。",
            detail=result,
        )
    result["port_opened"] = True
    client = CDPClient(port=port)
    try:
        ver = client.version()
        result["version"] = ver.get("Browser")
        result["protocol_version"] = ver.get("Protocol-Version")
        result["user_agent"] = ver.get("User-Agent")
        result["targets"] = [t.summary() for t in client.list_targets()]
    except CrawlError as exc:
        result["warning"] = f"端口已开但读取版本失败：{exc}"
    return result


def shutdown(port: int = 9222, *, hard: bool = False) -> dict:
    """优雅关闭（CDP Browser.close）；hard=true 时按命令行匹配端口强杀。"""
    out: dict = {"port": port, "graceful": False, "killed": 0}
    if port_in_use(port):
        client = CDPClient(port=port, timeout=8)
        try:
            client.connect()
            client.call("Browser.close", timeout=5)
            out["graceful"] = True
        except CrawlError as exc:
            out["graceful_error"] = str(exc)
        finally:
            client.close()
        for _ in range(20):
            if not port_in_use(port):
                break
            time.sleep(0.25)
    if hard and port_in_use(port):
        out["killed"] = _kill_by_port(port)
    out["still_running"] = port_in_use(port)
    return out


def _kill_by_port(port: int) -> int:
    try:
        import psutil  # type: ignore
    except ImportError:
        return 0
    needle = f"--remote-debugging-port={port}"
    killed = 0
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(proc.info.get("cmdline") or [])
            if needle in cmd:
                proc.kill()
                killed += 1
        except Exception:
            continue
    return killed
