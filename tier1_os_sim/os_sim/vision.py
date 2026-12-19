"""屏幕捕获 + 图像定位（SikuliX 思路的轻量实现）。

- 捕获：优先 Pillow 的 ImageGrab(all_screens=True)；装了 Pillow 就用它，没装则退到 Win32 BitBlt。
- 定位：优先 OpenCV 的 matchTemplate（TM_CCOEFF_NORMED，尺度不变性靠多尺度金字塔补）；
        没装 OpenCV 则用 numpy 的 FFT 归一化互相关，慢但结果一致。
"""

from __future__ import annotations

import ctypes
import importlib.util
import math
from ctypes import wintypes
from pathlib import Path
from typing import Any

import numpy as np

from . import win_input

_IS_WIN = win_input.IS_WINDOWS

_has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731
HAS_PIL = _has("PIL")
HAS_CV2 = _has("cv2")


# --------------------------------------------------------------------------- #
# 捕获
# --------------------------------------------------------------------------- #

def grab(region: tuple[int, int, int, int] | dict | None = None, *, all_screens: bool = True):
    """截屏，返回 PIL.Image（RGB）。region 支持 (left, top, width, height) 或 {left,top,width,height}。

    `all_screens=True` 时坐标系与 win_input 的虚拟屏坐标一致（多显示器也对得上）。
    """
    box = _normalize_region(region)
    if HAS_PIL:
        from PIL import ImageGrab

        img = ImageGrab.grab(bbox=box, all_screens=all_screens)
        return img.convert("RGB") if img.mode != "RGB" else img
    return _grab_win32(box)


def _normalize_region(region) -> tuple[int, int, int, int] | None:
    if region is None:
        return None
    if isinstance(region, dict):
        l, t = int(region["left"]), int(region["top"])
        return (l, t, l + int(region["width"]), t + int(region["height"]))
    if len(region) == 4:
        return tuple(int(v) for v in region)  # type: ignore[return-value]
    raise ValueError("region 需要 4 元组 (left, top, width, height) 或等价 dict")


def _grab_win32(box: tuple[int, int, int, int] | None):
    """零依赖兜底：GDI BitBlt 到 DIB，再包成 PIL.Image。"""
    if not HAS_PIL:
        raise RuntimeError("截图需要 Pillow：pip install Pillow（或用 tier1_os_sim/requirements.txt）")
    from PIL import Image

    if box is None:
        b = win_input.screen_bounds("virtual")
        box = (b["left"], b["top"], b["left"] + b["width"], b["top"] + b["height"])
    l, t, r, bt = box
    w, h = max(1, r - l), max(1, bt - t)

    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    hdc_screen = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
        ]

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h  # 负值 = 自上而下
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0

    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi32.SelectObject(hdc_mem, hbmp)
    gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, l, t, 0x00CC0020)  # SRCCOPY
    gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)

    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(0, hdc_screen)
    return img


def grab_np(region=None, *, all_screens: bool = True, grayscale: bool = False) -> np.ndarray:
    """截屏并转成 numpy（RGB 或灰度），BGR 不做反转 —— 顺序恒为 RGB。"""
    img = grab(region, all_screens=all_screens)
    arr = np.asarray(img, dtype=np.uint8)
    if grayscale:
        arr = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]).astype(np.uint8)
    return arr


def save_png(img, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if HAS_PIL:
        img.save(p, format="PNG")
    else:
        raise RuntimeError("保存截图需要 Pillow")
    return p


# --------------------------------------------------------------------------- #
# 定位
# --------------------------------------------------------------------------- #

class Match(dict):
    """一条匹配结果：center 是屏幕绝对坐标（可直接喂给 click）。"""


def _load_template(template) -> np.ndarray:
    if isinstance(template, np.ndarray):
        arr = template
    else:
        p = Path(str(template))
        if not p.is_file():
            raise FileNotFoundError(f"模板图片不存在：{p}")
        if not HAS_PIL:
            raise RuntimeError("读取模板图片需要 Pillow")
        from PIL import Image

        arr = np.asarray(Image.open(p).convert("RGB"), dtype=np.uint8)
    if arr.ndim == 2:
        arr = np.stack([arr] * 3, axis=-1)
    if arr.shape[2] == 4:
        arr = arr[..., :3]
    return arr.astype(np.uint8)


def _to_gray(arr: np.ndarray) -> np.ndarray:
    return (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]).astype(np.uint8)


def _ncc_fft(hay: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """纯 numpy 的归一化互相关（FFT 实现），等价于 TM_CCOEFF_NORMED。"""
    hay = hay.astype(np.float32)
    tpl = tpl.astype(np.float32)
    th, tw = hay.shape
    ph, pw = tpl.shape
    if ph > th or pw > tw:
        return np.zeros((0, 0), dtype=np.float32)

    tpl_c = tpl - tpl.mean()
    tpl_norm = math.sqrt(float((tpl_c ** 2).sum())) or 1e-6

    fh, fw = th, tw
    hay_f = np.fft.rfft2(hay, s=(fh, fw))
    tpl_f = np.fft.rfft2(tpl_c[::-1, ::-1], s=(fh, fw))
    corr = np.fft.irfft2(hay_f * tpl_f, s=(fh, fw))

    ones = np.ones_like(tpl, dtype=np.float32)
    summ = np.fft.irfft2(np.fft.rfft2(hay, s=(fh, fw)) * np.fft.rfft2(ones[::-1, ::-1], s=(fh, fw)), s=(fh, fw))
    sq = np.fft.irfft2(np.fft.rfft2(hay ** 2, s=(fh, fw)) * np.fft.rfft2(ones[::-1, ::-1], s=(fh, fw)), s=(fh, fw))

    n = ph * pw
    var = sq - (summ ** 2) / n
    denom = np.sqrt(np.clip(var, 0, None)) * tpl_norm
    denom[denom < 1e-6] = 1e-6
    res = corr / denom
    return res[: th - ph + 1, : tw - pw + 1].astype(np.float32)


def locate(
    template,
    *,
    haystack=None,
    region=None,
    confidence: float = 0.85,
    grayscale: bool = True,
    max_results: int = 10,
    scales: list[float] | None = None,
) -> list[Match]:
    """在屏幕上（或给定图像里）找模板。

    返回按置信度降序的匹配列表，每条含 `center`（屏幕绝对坐标）、`rect`、`confidence`、`scale`。
    传入 region 时坐标会自动换算回屏幕绝对坐标。
    """
    box = _normalize_region(region)
    origin_left, origin_top = (box[0], box[1]) if box else _screen_origin(haystack)

    hay = haystack if haystack is not None else grab_np(box)
    hay = np.asarray(hay, dtype=np.uint8)
    if hay.ndim == 2:
        hay = np.stack([hay] * 3, axis=-1)
    tpl_full = _load_template(template)

    scale_list = scales or [1.0]
    all_matches: list[Match] = []
    for s in scale_list:
        tpl = _resize(tpl_full, s)
        if tpl is None:
            continue
        hay_use = _to_gray(hay) if grayscale else hay
        tpl_use = _to_gray(tpl) if grayscale else tpl
        if hay_use.dtype != tpl_use.dtype:
            hay_use = hay_use.astype(np.uint8)
            tpl_use = tpl_use.astype(np.uint8)

        if HAS_CV2:
            import cv2

            # 纯色/近乎纯色的模板方差接近 0，TM_CCOEFF_NORMED 的归一化分母会趋近 0，
            # 结果是满屏噪声（这是 NCC 的固有缺陷，不是实现 bug）。
            # 这种情况下改成 TM_SQDIFF_NORMED：它比较的是像素差，对平铺色块有定义。
            tpl_std = float(np.asarray(tpl_use, dtype=np.float32).std())
            degenerate = tpl_std < 2.0
            method = cv2.TM_SQDIFF_NORMED if degenerate else cv2.TM_CCOEFF_NORMED
            res = cv2.matchTemplate(hay_use, tpl_use, method)
        else:
            degenerate = False
            res = _ncc_fft(hay_use, tpl_use)
        if res.size == 0:
            continue

        h, w = res.shape
        for _ in range(min(max_results, res.size)):
            if degenerate:
                # SQDIFF 越小越像：置信度 = 1 - 差值；用 argmin 定位
                idx = int(np.argmin(res))
                y, x = divmod(idx, w)
                raw = float(res[y, x])
                score = max(0.0, 1.0 - raw)
            else:
                _minv, maxv, _minl, maxl = _cv2_minmax(res)
                score = float(maxv)
                x, y = int(maxl[0]), int(maxl[1])
            if score < confidence:
                break
            th, tw = tpl_use.shape[:2]
            all_matches.append(Match(
                confidence=round(score, 5),
                scale=s,
                center=(origin_left + x + tw // 2, origin_top + y + th // 2),
                rect={"left": origin_left + x, "top": origin_top + y, "width": tw, "height": th},
                size=(tw, th),
                method="sqdiff" if degenerate else "ccoeff",
            ))
            # 抑制整个模板大小的邻域。
            # 注意要用**完整**模板尺寸而不是半个：只抑制半格的话，
            # 同一个色块会被相邻几个像素的峰反复报出来。
            y0, y1 = max(0, y - th), min(h, y + th + 1)
            x0, x1 = max(0, x - tw), min(w, x + tw + 1)
            res[y0:y1, x0:x1] = 1.0 if degenerate else -1.0

    all_matches.sort(key=lambda m: m["confidence"], reverse=True)
    deduped: list[Match] = []
    for m in all_matches:
        if any(
            abs(m["center"][0] - d["center"][0]) < max(6, m["size"][0] * 0.4)
            and abs(m["center"][1] - d["center"][1]) < max(6, m["size"][1] * 0.4)
            for d in deduped
        ):
            continue
        deduped.append(m)
        if len(deduped) >= max_results:
            break
    return deduped


def _cv2_minmax(res: np.ndarray):
    try:
        import cv2

        return cv2.minMaxLoc(res)
    except Exception:
        idx = int(np.argmax(res))
        y, x = divmod(idx, res.shape[1])
        return (float(res.min()), float(res.max()), None, (x, y))


def _screen_origin(haystack) -> tuple[int, int]:
    if haystack is not None:
        return 0, 0
    b = win_input.screen_bounds("virtual")
    return b["left"], b["top"]


def _resize(tpl: np.ndarray, scale: float) -> np.ndarray | None:
    if abs(scale - 1.0) < 1e-3:
        return tpl
    if HAS_CV2:
        import cv2

        h, w = tpl.shape[:2]
        nh, nw = max(1, int(h * scale)), max(1, int(w * scale))
        interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        return cv2.resize(tpl, (nw, nh), interpolation=interp)
    if HAS_PIL:
        from PIL import Image

        img = Image.fromarray(tpl)
        nh = max(1, int(img.height * scale))
        nw = max(1, int(img.width * scale))
        return np.asarray(img.resize((nw, nh), Image.LANCZOS), dtype=np.uint8)
    return None


def wait_for(
    template,
    *,
    timeout_s: float = 10.0,
    interval_s: float = 0.4,
    confidence: float = 0.85,
    region=None,
    grayscale: bool = True,
    scales: list[float] | None = None,
) -> Match | None:
    """轮询等待模板出现在屏幕上（比死等 sleep 靠谱）。"""
    import time

    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        hits = locate(template, region=region, confidence=confidence, grayscale=grayscale, scales=scales, max_results=1)
        if hits:
            return hits[0]
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval_s)


def pixel_at(x: int, y: int, *, region=None) -> tuple[int, int, int]:
    img = grab((x, y, 1, 1)) if region is None else grab(region)
    return tuple(int(v) for v in np.asarray(img)[0, 0][:3])  # type: ignore[return-value]


def health() -> dict[str, Any]:
    return {
        "pillow": HAS_PIL,
        "opencv": HAS_CV2,
        "numpy": True,
        "numpy_version": np.__version__,
        "dpi_mode": win_input.DPI_MODE,
        "screen": win_input.screen_bounds("virtual") if _IS_WIN else None,
    }
