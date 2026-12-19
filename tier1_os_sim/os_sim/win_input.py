"""Win32 输入层：直接用 ctypes 调 SendInput，发的是**真正的操作系统输入事件**。

为什么不用 pyautogui：
- pyautogui 在 Windows 上最终也是 SendInput，但它的坐标/多屏/DPI 处理有一层自己的抽象，
  而且它把「一次移动」变成 SetCursorPos 瞬移，轨迹不自然。
- 这里自己做归一化坐标 + 逐点发送，才能真正控制轨迹形状。

浏览器侧看到的：真实的 `mousemove`/`mousedown` 事件、isTrusted=true、无 CDP、无 navigator.webdriver。
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

# --------------------------------------------------------------------------- #
# Win32 结构体与常量
# --------------------------------------------------------------------------- #

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000   # 缺了它，绝对移动会被当成主屏坐标 —— 多显示器（负坐标屏）全部打偏
MOUSEEVENTF_MOVE_NOCOALESCE = 0x2000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

WHEEL_DELTA = 120

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SM_CXSCREEN, SM_CYSCREEN = 0, 1

MAPVK_VK_TO_VSC = 0
MAPVK_VK_TO_VSC_EX = 4

_EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24,  # PgUp PgDn End Home
    0x25, 0x26, 0x27, 0x28,  # Left Up Right Down
    0x2D, 0x2E,              # Insert Delete
    0x5B, 0x5C, 0x5D,        # LWin RWin Apps
    0xA3, 0xA5, 0x6F,        # RCtrl RAlt Numpad /
}

#: 常用键名 -> 虚拟键码
VK: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "pause": 0x13,
    "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
    "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69,
    "multiply": 0x6A, "add": 0x6B, "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    "numlock": 0x90, "scrolllock": 0x91,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3,
    "lalt": 0xA4, "ralt": 0xA5,
    "semicolon": 0xBA, "equal": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "slash": 0xBF, "backquote": 0xC0,
    "lbracket": 0xDB, "backslash": 0xDC, "rbracket": 0xDD, "quote": 0xDE,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i  # F1=0x70 ... F24=0x87
VK["f1"] = 0x70
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _d in "0123456789":
    VK[_d] = ord(_d)

VK_ABORT = int(os.environ.get("CRAWBASE_ABORT_VK", 0x7B))  # 默认 F12


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    user32.MapVirtualKeyW.restype = wintypes.UINT

    def _enable_dpi_awareness() -> str:
        """让本进程拿到物理像素坐标 —— 否则 125%/150% 缩放下坐标和截图全错位。"""
        for attempt, label in (
            (lambda: user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)), "per-monitor-v2"),
            (lambda: user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-3)), "per-monitor"),
        ):
            try:
                if attempt():
                    return label
            except Exception:
                continue
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
            return "shcore-per-monitor"
        except Exception:
            pass
        try:
            user32.SetProcessDPIAware()
            return "system-aware"
        except Exception:
            return "none"

    DPI_MODE = _enable_dpi_awareness()

else:  # 占位，保证 import 不炸；真正调用时才报错
    user32 = None  # type: ignore
    DPI_MODE = "unsupported"

    class INPUT(ctypes.Structure):  # type: ignore
        _fields_ = [("type", wintypes.DWORD)]


class UnsupportedPlatform(RuntimeError):
    pass


def _require_windows() -> None:
    if not IS_WINDOWS:
        raise UnsupportedPlatform("第一档的 OS 级模拟目前只实现了 Windows（SendInput）实现")


# --------------------------------------------------------------------------- #
# 基础发送
# --------------------------------------------------------------------------- #

def _send(inputs: list[INPUT]) -> None:
    n = len(inputs)
    if not n:
        return
    arr = (INPUT * n)(*inputs)
    sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        err = ctypes.get_last_error()
        # 0x57 = ERROR_INVALID_PARAMETER；常见于 UIPI 拦截（目标是更高权限窗口）
        raise OSError(f"SendInput 只发出 {sent}/{n} 个事件（GetLastError={err}）。"
                      f"若目标是管理员权限窗口，需要以管理员身份运行本程序。")


def screen_bounds(monitor: str = "virtual") -> dict:
    """返回 {left, top, width, height}。virtual=所有显示器并集，primary=主屏。"""
    _require_windows()
    if monitor == "primary":
        return {"left": 0, "top": 0,
                "width": user32.GetSystemMetrics(SM_CXSCREEN),
                "height": user32.GetSystemMetrics(SM_CYSCREEN)}
    return {
        "left": user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        "top": user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        "width": user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        "height": user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    }


def get_cursor_pos() -> tuple[int, int]:
    _require_windows()
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _to_absolute(x: float, y: float) -> tuple[int, int]:
    """把虚拟屏坐标映射到 SendInput 的 0..65535 归一化空间。"""
    b = screen_bounds("virtual")
    w = max(1, b["width"] - 1)
    h = max(1, b["height"] - 1)
    nx = int(round((x - b["left"]) * 65535.0 / w))
    ny = int(round((y - b["top"]) * 65535.0 / h))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def move_to(x: float, y: float) -> None:
    """单次绝对移动（瞬移）。需要自然轨迹请用 humanize.human_path + backend.move_human。"""
    _require_windows()
    nx, ny = _to_absolute(x, y)
    mi = MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_MOVE_NOCOALESCE, 0, 0)
    _send([INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])


def move_rel(dx: float, dy: float) -> None:
    _require_windows()
    mi = MOUSEINPUT(int(round(dx)), int(round(dy)), 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_MOVE_NOCOALESCE, 0, 0)
    _send([INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])


_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}


def mouse_down(button: str = "left") -> None:
    _require_windows()
    down, _up, data = _BUTTON_FLAGS[button]
    mi = MOUSEINPUT(0, 0, data, down, 0, 0)
    _send([INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])


def mouse_up(button: str = "left") -> None:
    _require_windows()
    _down, up, data = _BUTTON_FLAGS[button]
    mi = MOUSEINPUT(0, 0, data, up, 0, 0)
    _send([INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])


def scroll(delta: int, *, horizontal: bool = False) -> None:
    """delta 单位是「格」（1 格 = WHEEL_DELTA = 120），正数向上/向右。"""
    _require_windows()
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    mi = MOUSEINPUT(0, 0, ctypes.c_ulong(int(delta * WHEEL_DELTA) & 0xFFFFFFFF).value, flag, 0, 0)
    _send([INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])


# --------------------------------------------------------------------------- #
# 键盘
# --------------------------------------------------------------------------- #

def _scancode(vk: int) -> int:
    return int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))


def key_down_vk(vk: int) -> None:
    """按下：优先用扫描码（更接近硬件，Chromium/游戏都能正确处理）。"""
    _require_windows()
    sc = _scancode(vk)
    flags = KEYEVENTF_SCANCODE
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    ki = KEYBDINPUT(0 if sc else vk, sc, flags, 0, 0)
    _send([INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=ki))])


def key_up_vk(vk: int) -> None:
    _require_windows()
    sc = _scancode(vk)
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    ki = KEYBDINPUT(0 if sc else vk, sc, flags, 0, 0)
    _send([INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=ki))])


def key_press_vk(vk: int, hold: float = 0.03) -> None:
    key_down_vk(vk)
    if hold > 0:
        time.sleep(hold)
    key_up_vk(vk)


def type_char(ch: str) -> None:
    """用 KEYEVENTF_UNICODE 直发字符，绕开键盘布局 —— 中文/emoji 都能打。

    注意：只适用于「输入文本」场景；快捷键组合请用 type_combo / key_press_vk。
    """
    _require_windows()
    units = ch.encode("utf-16-le")
    for i in range(0, len(units), 2):
        code = units[i] | (units[i + 1] << 8)
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            ki = KEYBDINPUT(0, code, flags, 0, 0)
            _send([INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=ki))])


def resolve_key(name: str) -> int:
    key = name.strip().lower()
    if key in VK:
        return VK[key]
    if len(key) == 1:
        return ord(key.upper())
    if key.startswith("0x"):
        return int(key, 16)
    raise ValueError(f"无法识别的按键名 {name!r}")


def abort_requested() -> bool:
    """长序列执行期间检查「急停键」是否被按下（默认 F12，可用 CRAWBASE_ABORT_VK 改）。"""
    if not IS_WINDOWS:
        return False
    return bool(user32.GetAsyncKeyState(VK_ABORT) & 0x8000)


# --------------------------------------------------------------------------- #
# 窗口
# --------------------------------------------------------------------------- #

def _window_text(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def list_windows(*, visible_only: bool = True, titled_only: bool = True) -> list[dict]:
    """枚举顶层窗口。用于定位浏览器窗口、把坐标换算成窗口相对坐标。"""
    _require_windows()
    out: list[dict] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        try:
            if visible_only and not user32.IsWindowVisible(hwnd):
                return True
            title = _window_text(hwnd)
            if titled_only and not title.strip():
                return True
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append({
                "hwnd": int(hwnd),
                "title": title,
                "class": _class_name(hwnd),
                "pid": int(pid.value),
                "rect": {"left": rect.left, "top": rect.top,
                         "width": rect.right - rect.left, "height": rect.bottom - rect.top},
                "minimized": bool(user32.IsIconic(hwnd)),
                "foreground": int(user32.GetForegroundWindow()) == int(hwnd),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def find_window(title_contains: str | None = None, class_contains: str | None = None,
                pid: int | None = None) -> dict | None:
    t = (title_contains or "").lower()
    c = (class_contains or "").lower()
    for w in list_windows():
        if t and t not in w["title"].lower():
            continue
        if c and c not in w["class"].lower():
            continue
        if pid is not None and w["pid"] != pid:
            continue
        return w
    return None


def activate_window(hwnd: int) -> bool:
    _require_windows()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    ok = bool(user32.SetForegroundWindow(hwnd))
    if not ok:
        # SetForegroundWindow 有前台锁限制，退一步用 AttachThreadInput 的手法
        try:
            fg = user32.GetForegroundWindow()
            tid_fg = user32.GetWindowThreadProcessId(fg, None)
            tid_me = ctypes.windll.kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(tid_me, tid_fg, True)
            ok = bool(user32.SetForegroundWindow(hwnd))
            user32.AttachThreadInput(tid_me, tid_fg, False)
        except Exception:
            pass
    return ok


def foreground_window() -> dict | None:
    _require_windows()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {
        "hwnd": int(hwnd), "title": _window_text(hwnd), "class": _class_name(hwnd),
        "rect": {"left": rect.left, "top": rect.top,
                 "width": rect.right - rect.left, "height": rect.bottom - rect.top},
    }


def window_client_rect(hwnd: int) -> dict:
    """客户区（去掉标题栏/边框）在屏幕上的矩形 —— 浏览器内容坐标要用这个。"""
    _require_windows()
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return {"left": pt.x, "top": pt.y, "width": rect.right - rect.left, "height": rect.bottom - rect.top}
