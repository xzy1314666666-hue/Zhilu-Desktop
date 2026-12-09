"""屏幕采集与健全性检查。采集失败一律抛异常，绝不静默降级。"""

from .sanity import CaptureFailed, SanityThresholds, check_capture, describe
from .screen import (
    CaptureResult,
    capture_monitor,
    capture_primary,
    capture_region,
    capture_virtual_desktop,
)
from .window import capture_window

__all__ = [
    "CaptureFailed",
    "CaptureResult",
    "SanityThresholds",
    "capture_monitor",
    "capture_primary",
    "capture_region",
    "capture_window",
    "capture_virtual_desktop",
    "check_capture",
    "describe",
]
