# -*- coding: utf-8 -*-
"""采集任务的控制信箱：pause / resume / stop 在安全检查点协作生效。

与 xiaohongshu 的 JobControl 对齐，但不依赖数据库：
状态写在 <data-dir>/control.json，采集进程在每个条目之间、每次等待间隙里轮询。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

CONTROL = "control.json"
ACTIVE = ("running", "paused")


class JobStopped(Exception):
    """用户要求停止采集。"""


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class Control:
    def __init__(self, data_dir, action=""):
        self.path = Path(data_dir) / CONTROL
        self.action = action

    def read(self):
        try:
            rec = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            rec = {}
        rec.setdefault("state", "idle")
        rec.setdefault("progress", {})
        return rec

    def write(self, rec):
        rec["updated_at"] = now_str()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def start(self, **extra):
        rec = {"state": "running", "action": self.action, "pid": os.getpid(),
               "started_at": now_str(), "progress": {}, "error": None}
        rec.update(extra)
        self.write(rec)

    def progress(self, **values):
        rec = self.read()
        rec["progress"].update(values)
        self.write(rec)

    def checkpoint(self):
        """暂停时原地阻塞，停止时抛 JobStopped。"""
        while True:
            st = self.read()
            if st["state"] == "stopped":
                raise JobStopped("用户停止采集")
            if st["state"] != "paused":
                return
            time.sleep(0.25)

    def sleep(self, seconds):
        """等待期间也响应暂停/停止，恢复后保留剩余的自然间隔。"""
        end = time.time() + seconds
        while True:
            self.checkpoint()
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(0.25, left))

    def finish(self, state, error=None):
        rec = self.read()
        rec.update(state=state, error=error, pid=None)
        self.write(rec)


def control_command(data_dir, command):
    """命令行控制：返回 (ok, message, record)。"""
    ctl = Control(data_dir)
    rec = ctl.read()
    if command == "pause":
        if rec["state"] != "running" or not alive(rec.get("pid")):
            return False, "没有正在运行的采集，无法暂停", rec
        rec["state"] = "paused"
    elif command == "resume":
        if rec["state"] != "paused":
            return False, "采集没有处于暂停状态", rec
        rec["state"] = "running"
    elif command == "stop":
        if rec["state"] not in ACTIVE or not alive(rec.get("pid")):
            return False, "没有正在运行的采集，无法停止", rec
        rec["state"] = "stopped"
    else:
        return False, "不支持的控制动作", rec
    ctl.write(rec)
    return True, {"pause": "已请求暂停", "resume": "已请求继续", "stop": "已请求停止"}[command], rec
