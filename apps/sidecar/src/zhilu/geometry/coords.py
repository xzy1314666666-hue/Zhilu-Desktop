"""坐标系与显示器几何 —— 全项目【唯一】的坐标换算实现。"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Iterable

# ─────────────────────────────────────────────────────────────────────────────
# DPI 感知
# ─────────────────────────────────────────────────────────────────────────────

_DPI_AWARENESS_SET = False


def ensure_dpi_awareness() -> None:
    """把当前进程设为 Per-Monitor-V2 DPI 感知。

    必须在任何窗口创建、DC 获取、屏幕尺寸查询【之前】调用，否则拿到的
    尺寸已经被 Windows 虚拟化过，且之后无法挽回。
    """
    global _DPI_AWARENESS_SET
    if _DPI_AWARENESS_SET:
        return

    if sys.platform != "win32":
        _DPI_AWARENESS_SET = True
        return

    user32 = ctypes.windll.user32
    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _DPI_AWARENESS_SET = True
            return
        err = ctypes.get_last_error()
    except AttributeError:
        err = None  # Win10 1607 之前没有这个 API

    # 退路：Win8.1+ 的 SetProcessDpiAwareness(2 = PER_MONITOR_AWARE)
    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:  # S_OK
            _DPI_AWARENESS_SET = True
            return
    except Exception:
        pass

    # 最后的退路：Win Vista+ 的 SetProcessDPIAware（系统级，不区分显示器）
    try:
        if user32.SetProcessDPIAware():
            _DPI_AWARENESS_SET = True
            return
    except Exception:
        pass

    raise RuntimeError(f"无法设置 DPI 感知（最后一次错误码 {err}）——坐标换算将不可靠，拒绝继续")


# ─────────────────────────────────────────────────────────────────────────────
# 几何类型
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Rect:
    """虚拟桌面物理像素矩形。"""

    x: float
    y: float
    w: float
    h: float

    @property
    def x1(self) -> float:
        return self.x + self.w

    @property
    def y1(self) -> float:
        return self.y + self.h

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    def contains_point(self, px: float, py: float) -> bool:
        return self.x <= px < self.x1 and self.y <= py < self.y1

    def intersection(self, other: "Rect") -> "Rect":
        x0 = max(self.x, other.x)
        y0 = max(self.y, other.y)
        x1 = min(self.x1, other.x1)
        y1 = min(self.y1, other.y1)
        return Rect(x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))

    def iou(self, other: "Rect") -> float:
        """交并比。用于 S1 评测「模型框 vs 人工标注框」的贴合程度。"""
        inter = self.intersection(other).area
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def clamp_to(self, bounds: "Rect") -> "Rect":
        """夹到给定范围内，保持宽高不越界。"""
        w = min(self.w, bounds.w)
        h = min(self.h, bounds.h)
        x = min(max(self.x, bounds.x), bounds.x1 - w)
        y = min(max(self.y, bounds.y), bounds.y1 - h)
        return Rect(x, y, w, h)


@dataclass(frozen=True)
class MonitorInfo:
    """一块显示器的几何与缩放信息。由 Rust/本模块枚举后显式传递，禁止前端自行探测。"""

    id: str
    bounds: Rect       # 该显示器在虚拟桌面中的物理像素范围
    work: Rect         # 扣除任务栏后的可用区域
    dpi: int
    is_primary: bool

    @property
    def scale(self) -> float:
        """逻辑像素 -> 物理像素的缩放比。130 DPI 时为 1.3543...

        注意这个值可能是非标准的（Windows 允许自定义缩放），不要用
        `if scale in (1.0, 1.25, 1.5, 2.0)` 这种方式做分支。
        """
        return self.dpi / 96.0

    def phys_to_css(self, x: float, y: float) -> tuple[float, float]:
        """物理像素 -> 该显示器窗口内的 CSS 逻辑像素。"""
        s = self.scale
        return ((x - self.bounds.x) / s, (y - self.bounds.y) / s)

    def css_to_phys(self, x: float, y: float) -> tuple[float, float]:
        """该显示器窗口内的 CSS 逻辑像素 -> 物理像素。"""
        s = self.scale
        return (self.bounds.x + x * s, self.bounds.y + y * s)

    def rect_phys_to_css(self, r: Rect) -> Rect:
        s = self.scale
        return Rect((r.x - self.bounds.x) / s, (r.y - self.bounds.y) / s, r.w / s, r.h / s)

    @property
    def size_css(self) -> tuple[float, float]:
        s = self.scale
        return (self.bounds.w / s, self.bounds.h / s)


# ─────────────────────────────────────────────────────────────────────────────
# 显示器枚举
# ─────────────────────────────────────────────────────────────────────────────


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)

_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0


def _get_monitor_dpi(hmonitor) -> int:
    """取显示器的有效 DPI。shcore.GetDpiForMonitor 在 Win8.1+ 可用。"""
    try:
        shcore = ctypes.windll.shcore
        dpi_x = wintypes.UINT()
        dpi_y = wintypes.UINT()
        if shcore.GetDpiForMonitor(hmonitor, _MDT_EFFECTIVE_DPI,
                                   ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
            return int(dpi_x.value) or 96
    except Exception:
        pass

    # 退路：Win10 1607+ 的 GetDpiForMonitor 替代品，用窗口 DPI 近似
    try:
        user32 = ctypes.windll.user32
        return int(user32.GetDpiForSystem()) or 96
    except Exception:
        return 96


def enumerate_monitors() -> list[MonitorInfo]:
    """枚举所有显示器，返回虚拟桌面物理像素坐标下的几何信息。

    失败时抛异常而不是返回空列表——静默降级为「假装只有一块屏」正是
    Visor 那类坐标 bug 的温床。
    """
    ensure_dpi_awareness()

    if sys.platform != "win32":
        raise RuntimeError("enumerate_monitors 目前只支持 Windows")

    user32 = ctypes.windll.user32
    found: list[MonitorInfo] = []

    def _callback(hmonitor, _hdc, _lprect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return True  # 跳过这一块，继续枚举其余的

        def _rect(r: wintypes.RECT) -> Rect:
            return Rect(float(r.left), float(r.top),
                        float(r.right - r.left), float(r.bottom - r.top))

        found.append(
            MonitorInfo(
                id=info.szDevice,
                bounds=_rect(info.rcMonitor),
                work=_rect(info.rcWork),
                dpi=_get_monitor_dpi(hmonitor),
                is_primary=bool(info.dwFlags & 1),  # MONITORINFOF_PRIMARY
            )
        )
        return True

    if not user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(_callback), 0):
        raise RuntimeError("EnumDisplayMonitors 失败")
    if not found:
        raise RuntimeError("EnumDisplayMonitors 成功但一块显示器都没枚举到")

    return found


def virtual_desktop_bounds(monitors: Iterable[MonitorInfo]) -> Rect:
    """整个虚拟桌面的物理像素边界，可含负坐标。"""
    mons = list(monitors)
    if not mons:
        raise ValueError("显示器列表为空")
    x0 = min(m.bounds.x for m in mons)
    y0 = min(m.bounds.y for m in mons)
    x1 = max(m.bounds.x1 for m in mons)
    y1 = max(m.bounds.y1 for m in mons)
    return Rect(x0, y0, x1 - x0, y1 - y0)


def monitor_at(monitors: Iterable[MonitorInfo], px: float, py: float) -> MonitorInfo:
    """给定物理像素点，返回它落在哪块显示器上。落在缝隙时取最近的。"""
    mons = list(monitors)
    for m in mons:
        if m.bounds.contains_point(px, py):
            return m
    return min(mons, key=lambda m: (m.bounds.center[0] - px) ** 2 + (m.bounds.center[1] - py) ** 2)


# ─────────────────────────────────────────────────────────────────────────────
# 模型坐标边界
# ─────────────────────────────────────────────────────────────────────────────


def normalized_to_phys(
    nx: float, ny: float, region: Rect, scale: float = 1.0
) -> tuple[float, float]:
    """模型的归一化坐标 -> 虚拟桌面物理像素。

    归一化坐标是相对【送给模型的那张图】的，所以必须传入该图对应的
    region（物理像素），而不是整个屏幕。
    """
    return (region.x + nx * region.w, region.y + ny * region.h)


def phys_to_normalized(px: float, py: float, region: Rect) -> tuple[float, float]:
    """虚拟桌面物理像素 -> 相对给定区域的归一化坐标。"""
    if region.w <= 0 or region.h <= 0:
        raise ValueError(f"区域宽高必须为正，收到 {region}")
    return ((px - region.x) / region.w, (py - region.y) / region.h)


def bbox_array_to_rect(x0: float, y0: float, x1: float, y1: float, region: Rect) -> Rect:
    """模型的 [x0,y0,x1,y1] 归一化数组 -> 物理像素 Rect。

    会自动纠正顺序颠倒的情况（模型偶尔会把 x1<x0 写反），但不做静默 clamp——
    越界的框应该被上层看到并记录，而不是被悄悄夹住。
    """
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    ax, ay = normalized_to_phys(x0, y0, region)
    bx, by = normalized_to_phys(x1, y1, region)
    return Rect(ax, ay, bx - ax, by - ay)
