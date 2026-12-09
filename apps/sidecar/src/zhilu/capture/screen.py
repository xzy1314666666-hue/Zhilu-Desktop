"""按需采集显示器可见区域或指定矩形，失败显式报告。
具体应用与显示环境的兼容性以实测为准，不把历史机器的结果当成通用限制。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from ..geometry.coords import (
    MonitorInfo,
    Rect,
    ensure_dpi_awareness,
    enumerate_monitors,
    monitor_at,
)
from .sanity import CaptureFailed, SanityThresholds, check_capture, describe


@dataclass(frozen=True)
class CaptureResult:
    """一次成功采集的结果。字段与协议里的 CaptureRef 对应。"""

    image: Image.Image
    monitor_id: str
    phys_origin: tuple[float, float]   # 该图左上角在虚拟桌面中的物理坐标
    scale: float                       # 所属显示器的缩放比
    captured_at: int                   # Unix 毫秒

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    @property
    def region(self) -> Rect:
        """该图覆盖的虚拟桌面物理像素范围。"""
        x, y = self.phys_origin
        w, h = self.image.size
        return Rect(x, y, float(w), float(h))

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(p, format="PNG")
        return p

    def describe(self) -> dict:
        return {
            "monitor_id": self.monitor_id,
            "phys_origin": self.phys_origin,
            "scale": self.scale,
            "captured_at": self.captured_at,
            **describe(self.image),
        }


def _grab(region: Rect, monitor_id: str, scale: float, *, before_grab=None) -> CaptureResult:
    """用 mss 抓一块区域，并做健全性检查。"""
    import mss

    left, top = int(round(region.x)), int(round(region.y))
    width, height = int(round(region.w)), int(round(region.h))
    if width <= 0 or height <= 0:
        raise CaptureFailed("区域非法", f"{region}")

    with mss.mss() as sct:
        if before_grab is not None:
            before_grab()
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        # mss 返回 BGRA，转成 RGB 给 PIL
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    check_capture(img, expected_size=(width, height))

    return CaptureResult(
        image=img,
        monitor_id=monitor_id,
        phys_origin=(region.x, region.y),
        scale=scale,
        captured_at=int(time.time() * 1000),
    )


def capture_monitor(monitor: MonitorInfo, *, thresholds: SanityThresholds = SanityThresholds(), before_grab=None) -> CaptureResult:
    """抓取整块显示器。"""
    ensure_dpi_awareness()
    result = _grab(monitor.bounds, monitor.id, monitor.scale, before_grab=before_grab)
    check_capture(result.image, expected_size=(int(monitor.bounds.w), int(monitor.bounds.h)),
                  thresholds=thresholds)
    return result


def capture_primary(*, before_grab=None) -> CaptureResult:
    """抓取主显示器。S1 评测采集数据集用这个。"""
    monitors = enumerate_monitors()
    primary = next((m for m in monitors if m.is_primary), monitors[0])
    return capture_monitor(primary, before_grab=before_grab)


def capture_region(
    rect: Rect,
    *,
    monitors: list[MonitorInfo] | None = None,
    thresholds: SanityThresholds = SanityThresholds(),
    before_grab=None,
) -> CaptureResult:
    """抓取任意区域。区域必须先夹到某块显示器内再抓——
    跨屏区域的物理像素可能不连续（显示器之间有缝隙或坐标不连续），
    直接按虚拟桌面坐标抓会得到错位的内容。"""
    ensure_dpi_awareness()
    mons = monitors if monitors is not None else enumerate_monitors()

    cx, cy = rect.center
    mon = monitor_at(mons, cx, cy)
    clipped = rect.clamp_to(mon.bounds)
    if clipped.w <= 0 or clipped.h <= 0:
        raise CaptureFailed("区域不在任何显示器内", f"{rect}")

    result = _grab(clipped, mon.id, mon.scale, before_grab=before_grab)
    check_capture(result.image, expected_size=(int(clipped.w), int(clipped.h)), thresholds=thresholds)
    return result


def capture_virtual_desktop() -> list[CaptureResult]:
    """逐屏抓取整个虚拟桌面。返回每块屏一张图。

    虚拟机多屏时不做拼接——拼出来的图在混合 DPI 下物理像素不连续，
    坐标换算会出错。逐屏处理更安全。
    """
    return [capture_monitor(m) for m in enumerate_monitors()]
