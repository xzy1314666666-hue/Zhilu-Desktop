"""几何与坐标。全项目只允许存在这一份坐标换算实现。"""

from .coords import (
    MonitorInfo,
    Rect,
    bbox_array_to_rect,
    ensure_dpi_awareness,
    enumerate_monitors,
    monitor_at,
    normalized_to_phys,
    phys_to_normalized,
    virtual_desktop_bounds,
)

__all__ = [
    "MonitorInfo",
    "Rect",
    "bbox_array_to_rect",
    "ensure_dpi_awareness",
    "enumerate_monitors",
    "monitor_at",
    "normalized_to_phys",
    "phys_to_normalized",
    "virtual_desktop_bounds",
]
