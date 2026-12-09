"""按需读取目标窗口自身的一帧；不把外部通知和性能浮层当作窗口内容。"""
import threading
import time

from PIL import Image

from ..geometry.coords import Rect, ensure_dpi_awareness, enumerate_monitors, monitor_at
from .screen import CaptureResult
from .sanity import CaptureFailed, check_capture

_FRAME_RECOVERY_S = .3


def _capture_frame(hwnd, bounds, *, before_grab, timeout_s, allow_transparent=False):
    """等到同一窗口的第一张可用帧，返回前停止并回收会话。"""
    if before_grab is not None:
        before_grab()
    if not hwnd or bounds.w <= 0 or bounds.h <= 0:
        raise CaptureFailed('目标窗口没有可截图的区域')
    try:
        from windows_capture import WindowsCapture
        capture = WindowsCapture(window_hwnd=hwnd,cursor_capture=False)
    except Exception as exc:
        raise CaptureFailed('当前窗口采集不可用，请更新指路或改用当前屏幕提问',type(exc).__name__) from exc

    ready = threading.Event()
    expected_size = (round(bounds.w), round(bounds.h))
    result = None
    rejected = None
    retry_until = None
    backend_error = None

    @capture.event
    def on_frame_arrived(frame, capture_control):
        nonlocal result, rejected, retry_until, backend_error
        if ready.is_set() or (retry_until is not None and time.monotonic() >= retry_until):
            return
        try:
            if before_grab is not None:
                before_grab()
            # 回调结束后原生帧会释放，必须复制；不保留 GPU 缓冲或历史帧。
            image = Image.fromarray(frame.frame_buffer[:, :, [2, 1, 0, 3]].copy())
            captured_at = int(time.time() * 1000)
            # 关闭的菜单可能留下可枚举但完全透明的合成窗口。
            transparent = allow_transparent and image.size == expected_size and not image.getchannel('A').getbbox()
            if not transparent:
                check_capture(image, expected_size=expected_size)
        except CaptureFailed as exc:
            if rejected is None:
                # 给刚打开或刚改尺寸的窗口一点重绘时间，坏帧不会延长等待。
                retry_until = time.monotonic() + _FRAME_RECOVERY_S
                rejected = CaptureFailed(exc.reason, exc.detail)
            return
        except Exception as exc:
            backend_error = type(exc).__name__
        else:
            result = (image, captured_at)
        try:
            capture_control.stop()
        finally:
            ready.set()

    @capture.event
    def on_closed():
        ready.set()

    if before_grab is not None:
        before_grab()
    try:
        control = capture.start_free_threaded()
    except Exception as exc:
        raise CaptureFailed('无法读取当前窗口，请切回窗口后重试',type(exc).__name__) from exc
    cleanup_error = None
    timed_out = False
    try:
        deadline = time.monotonic() + timeout_s
        while not ready.wait(.025):
            if before_grab is not None:
                before_grab()
            if control.is_finished():
                break
            now = time.monotonic()
            if now >= deadline or (retry_until is not None and now >= retry_until):
                timed_out = True
                break
        if before_grab is not None:
            before_grab()
    finally:
        # 成功、关闭、超时及取消都停止并回收采集线程，不在后台继续观察。
        try:
            control.stop()
        except Exception as exc:
            cleanup_error = type(exc).__name__
    if cleanup_error or backend_error:
        raise CaptureFailed('没有取得可用的窗口画面，请切回窗口后重试', cleanup_error or backend_error)
    if result is not None:
        return result
    if rejected is not None:
        raise rejected
    if timed_out:
        raise CaptureFailed('读取当前窗口超时，请切回窗口后重试')
    raise CaptureFailed('没有取得可用的窗口画面，请切回窗口后重试')


def capture_window(hwnd, bounds, *, monitors=None, before_grab=None, timeout_s=3.0, popups=(),
                   allow_transparent_popups=False):
    """逐窗口采集并按从后到前顺序合成已核验的弹窗。"""
    ensure_dpi_awareness()
    if not hwnd or bounds.w <= 0 or bounds.h <= 0:
        raise CaptureFailed('目标窗口没有可截图的区域')
    monitors = monitors if monitors is not None else enumerate_monitors()
    monitor = monitor_at(monitors,*bounds.center)
    region = bounds.intersection(monitor.bounds)
    if region.w <= 0 or region.h <= 0:
        raise CaptureFailed('目标窗口不在可操作的屏幕内')
    image,captured_at = _capture_frame(hwnd,bounds,before_grab=before_grab,timeout_s=timeout_s)
    # 主窗口保持原有 RGB 输出的底图语义；弹窗透明像素不能抹掉这张底图。
    image = image.convert('RGB').convert('RGBA')
    if region != bounds:
        image = image.crop((round(region.x-bounds.x),round(region.y-bounds.y),
                            round(region.x1-bounds.x),round(region.y1-bounds.y)))
    for popup in popups:
        try:
            popup_bounds = Rect(*popup['rect'])
            popup_hwnd = popup['hwnd']
        except (KeyError,TypeError,ValueError) as exc:
            raise CaptureFailed('弹出窗口位置无效，请重新查看') from exc
        layer,layer_at = _capture_frame(popup_hwnd,popup_bounds,
                                       before_grab=before_grab,timeout_s=timeout_s,
                                       allow_transparent=allow_transparent_popups)
        captured_at = max(captured_at,layer_at)
        visible = popup_bounds.intersection(region)
        if visible.w > 0 and visible.h > 0:
            layer = layer.crop((round(visible.x-popup_bounds.x),round(visible.y-popup_bounds.y),
                                round(visible.x1-popup_bounds.x),round(visible.y1-popup_bounds.y)))
            image.alpha_composite(layer,(round(visible.x-region.x),round(visible.y-region.y)))
    if before_grab is not None:
        before_grab()
    return CaptureResult(image.convert('RGB'),monitor.id,(region.x,region.y),monitor.scale,captured_at)
