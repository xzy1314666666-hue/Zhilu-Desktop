"""截图健全性检查 —— 绝不允许"假装工作"。

【为什么这个模块存在】
参考案例 Visor 在 Windows 上截图失败后，静默降级到一个 mock：把 assets/icons/appIcon.png
（512,596 字节）当作"屏幕截图"送进多模态模型。程序不崩溃、不报错、日志里只有一行
console.warn。后果是「模型返回的坐标准不准」这个产品成立的前提，在几个月里从未被验证过,
所有人却以为功能已经做完了。

所以本项目定下一条硬规则：
    **任何采集失败都必须抛出异常，绝不返回占位图、绝不返回上一帧、绝不静默降级。**

调用方必须显式处理 CaptureFailed。宁可不工作，也不要假装工作。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image


class CaptureFailed(RuntimeError):
    """截图不可用。调用方必须显式处理，不得吞掉。"""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}" + (f"：{detail}" if detail else ""))


@dataclass(frozen=True)
class SanityThresholds:
    """判定阈值。集中放在一处，便于按实测调整。"""

    # 全黑：均值与最大值都极低。纯黑说明捕获到了未初始化的缓冲或 DRM 保护的画面。
    black_mean: float = 3.0
    black_max: float = 12.0

    # 纯色：整幅图毫无变化。说明捕获到了空背景或失败的绘制。
    solid_std: float = 1.0

    # 尺寸容差：允许 0 像素误差。截图尺寸不对，后面所有坐标换算都是错的。
    size_tolerance: int = 0


def _to_gray_array(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"), dtype=np.float32)


def check_capture(
    img: Image.Image | None,
    *,
    expected_size: tuple[int, int] | None = None,
    thresholds: SanityThresholds = SanityThresholds(),
) -> None:
    """校验一张截图是否可用。不可用则抛 CaptureFailed。

    参数
    ----
    img : 待校验的图像。None 直接判失败。
    expected_size : 期望的 (宽, 高) 物理像素。传了就严格比对。

    注意：合法地「很暗」的界面（深色模式的浏览器、终端、视频播放器）mean 可能不高，
    但它们一定带有文字和控件造成的方差。所以判定条件是「极暗」**且**「极平坦」，
    单独任一条件成立都不判失败。
    """
    if img is None:
        raise CaptureFailed("空图像", "采集器返回了 None")

    w, h = img.size
    if w <= 0 or h <= 0:
        raise CaptureFailed("尺寸非法", f"{w}x{h}")

    if expected_size is not None:
        ew, eh = expected_size
        tw = thresholds.size_tolerance
        if abs(w - ew) > tw or abs(h - eh) > tw:
            raise CaptureFailed(
                "尺寸不符",
                f"期望 {ew}x{eh}，实际 {w}x{h}。"
                "这通常意味着进程不是 DPI 感知的——被 Windows 虚拟化成了逻辑分辨率。"
                "检查是否在任何窗口/DC 调用之前调用了 ensure_dpi_awareness()。",
            )

    gray = _to_gray_array(img)
    mean = float(gray.mean())
    peak = float(gray.max())
    std = float(gray.std())

    if mean < thresholds.black_mean and peak < thresholds.black_max:
        raise CaptureFailed(
            "全黑画面",
            f"mean={mean:.2f} max={peak:.2f}。"
            "常见原因：DRM 保护的视频（Netflix 等）、独占全屏、或捕获 API 对硬件加速窗口失效。",
        )

    if std < thresholds.solid_std:
        raise CaptureFailed(
            "纯色画面",
            f"std={std:.4f} mean={mean:.2f}。整幅图没有任何变化，"
            "说明捕获到了空背景或失败的绘制，不是真实桌面内容。",
        )


def describe(img: Image.Image) -> dict:
    """给日志用的一行摘要。不抛异常。"""
    gray = _to_gray_array(img)
    return {
        "size": f"{img.size[0]}x{img.size[1]}",
        "mode": img.mode,
        "mean": round(float(gray.mean()), 2),
        "std": round(float(gray.std()), 2),
        "max": round(float(gray.max()), 2),
    }
