"""窗口单帧采集的生命周期和物理坐标检查；不访问真实桌面。"""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from zhilu_sample import _paths
import numpy as np
from PIL import Image
from zhilu.capture import CaptureFailed, capture_window
from zhilu.geometry.coords import MonitorInfo, Rect


class FakeCapture:
    mode = 'frame'
    created = []
    before_frame = None
    leading_frames = []
    frames = {}
    modes = {}

    def __init__(self, **options):
        self.options = options
        self.stop = Mock()
        self.start_count=0
        self.frame_count=0
        self.internal = SimpleNamespace(stop=Mock())
        self.created.append(self)

    def event(self, fn):
        setattr(self,fn.__name__,fn)
        return fn

    def start_free_threaded(self):
        self.start_count+=1
        mode=type(self).modes.get(self.options['window_hwnd'],self.mode)
        if mode == 'frame':
            self.raw=type(self).frames.get(self.options['window_hwnd'])
            if self.raw is None:
                self.raw=np.zeros((6,8,4),dtype=np.uint8)
                self.raw[:,:4,:3]=(10,80,240)
                self.raw[:,4:,:3]=(240,80,10)
                self.raw[:,:,3]=255
            for raw in [*type(self).leading_frames, self.raw]:
                self.frame_count += 1
                if type(self).before_frame is not None:
                    type(self).before_frame()
                raw = raw.copy()
                self.on_frame_arrived(SimpleNamespace(frame_buffer=raw),self.internal)
                raw.fill(0)  # 回调结束后原生帧可以立即被回收。
                if self.internal.stop.called:
                    break
            else:
                self.on_closed()
        elif mode == 'closed':
            self.on_closed()
        return self

    def is_finished(self):
        return False


class WindowCaptureTest(unittest.TestCase):
    def setUp(self):
        FakeCapture.mode='frame'
        FakeCapture.created=[]
        FakeCapture.before_frame=None
        FakeCapture.leading_frames=[]
        FakeCapture.frames={}
        FakeCapture.modes={}
        self.mon=MonitorInfo('primary',Rect(0,0,100,100),Rect(0,0,100,100),120,True)
        self.patches=patch.multiple('zhilu.capture.window',ensure_dpi_awareness=Mock())
        self.patches.start(); self.addCleanup(self.patches.stop)
        self.backend=patch.dict(sys.modules,{'windows_capture':SimpleNamespace(WindowsCapture=FakeCapture)})
        self.backend.start(); self.addCleanup(self.backend.stop)

    def grab(self, **options):
        return capture_window(123,Rect(10,20,8,6),monitors=[self.mon],**options)

    def test_one_owned_frame_uses_exact_handle_and_stops_session_before_return(self):
        shot=self.grab()
        capture=FakeCapture.created[0]
        self.assertEqual(capture.options,{'window_hwnd':123,'cursor_capture':False})
        capture.internal.stop.assert_called_once()
        capture.stop.assert_called_once()
        self.assertEqual(shot.image.getpixel((0,0)),(240,80,10))
        self.assertEqual(shot.phys_origin,(10,20))
        self.assertEqual(shot.scale,1.25)
        self.assertGreater(shot.captured_at,0)

    def test_offscreen_crop_keeps_visible_physical_origin_without_resizing(self):
        shot=capture_window(123,Rect(-2,20,8,6),monitors=[self.mon])
        self.assertEqual(shot.image.size,(6,6))
        self.assertEqual(shot.phys_origin,(0,20))

    def test_closed_and_timeout_fail_and_always_stop_without_screen_fallback(self):
        for mode in ('closed','waiting'):
            FakeCapture.mode=mode
            with self.subTest(mode=mode),self.assertRaises(CaptureFailed):
                self.grab(timeout_s=0)
            FakeCapture.created[-1].stop.assert_called_once()

    def test_cancel_before_start_or_while_waiting_never_leaves_a_live_capture(self):
        class Cancelled(Exception): pass
        with self.assertRaises(Cancelled):
            self.grab(before_grab=Mock(side_effect=Cancelled))
        self.assertEqual(FakeCapture.created,[])
        FakeCapture.mode='waiting'
        with self.assertRaises(Cancelled):
            self.grab(before_grab=Mock(side_effect=[None,None,Cancelled]))
        FakeCapture.created[-1].stop.assert_called_once()

    def test_wrong_frame_size_rejects_coordinates_after_stopping_session(self):
        with self.assertRaisesRegex(CaptureFailed, '尺寸不符'):
            capture_window(123,Rect(10,20,9,6),monitors=[self.mon])
        FakeCapture.created[-1].stop.assert_called_once()

    def test_first_black_or_outdated_frame_does_not_stop_same_window_session(self):
        black = self.rgba_frame(8, 6, (0, 0, 0, 255))
        wrong_size = self.rgba_frame(9, 6, (30, 60, 120, 255))
        for first in (black, wrong_size):
            with self.subTest(size=first.shape):
                FakeCapture.created.clear()
                FakeCapture.leading_frames = [first]
                shot = self.grab()
                self.assertEqual(shot.image.getpixel((0, 0)), (240, 80, 10))
                self.assertEqual(len(FakeCapture.created), 1)
                capture = FakeCapture.created[0]
                self.assertEqual(capture.frame_count, 2)
                capture.internal.stop.assert_called_once()
                capture.stop.assert_called_once()

    def test_bad_frame_then_cancel_never_copies_or_uses_a_later_frame(self):
        class Cancelled(Exception): pass
        cancelled = False
        FakeCapture.leading_frames = [self.rgba_frame(8, 6, (0, 0, 0, 255))]

        def before_frame():
            nonlocal cancelled
            cancelled = FakeCapture.created[-1].frame_count == 2

        def checkpoint():
            if cancelled:
                raise Cancelled()

        FakeCapture.before_frame = before_frame
        with patch('zhilu.capture.window.Image.fromarray', wraps=Image.fromarray) as copy:
            with self.assertRaises(Cancelled):
                self.grab(before_grab=checkpoint)
        self.assertEqual(copy.call_count, 1)
        FakeCapture.created[0].stop.assert_called_once()

    def test_cancel_during_initialization_never_starts_a_capture_session(self):
        class Cancelled(Exception): pass
        cancelled=[False]
        def checkpoint():
            if cancelled[0]: raise Cancelled()
        def factory(**options):
            cancelled[0]=True
            return FakeCapture(**options)
        with patch.dict(sys.modules,{'windows_capture':SimpleNamespace(WindowsCapture=factory)}):
            with self.assertRaises(Cancelled): self.grab(before_grab=checkpoint)
        self.assertEqual(FakeCapture.created[-1].start_count,0)

    def test_frame_delivered_after_cancel_is_not_copied_and_session_stops(self):
        class Cancelled(Exception): pass
        cancelled=[False]
        FakeCapture.before_frame=lambda:cancelled.__setitem__(0,True)
        def checkpoint():
            if cancelled[0]: raise Cancelled()
        with patch('zhilu.capture.window.Image.fromarray') as copy:
            with self.assertRaises(Cancelled): self.grab(before_grab=checkpoint)
        copy.assert_not_called()
        FakeCapture.created[-1].stop.assert_called_once()

    @staticmethod
    def rgba_frame(width,height,color):
        raw=np.empty((height,width,4),dtype=np.uint8)
        raw[:]=color
        return raw[:,:,[2,1,0,3]].copy()

    def test_popup_alpha_and_back_to_front_order_preserve_main_pixels(self):
        lower=self.rgba_frame(4,4,(0,255,0,128))
        lower[0,0]=(0,0,0,0)
        upper=self.rgba_frame(2,2,(0,0,255,255))
        upper[1,1]=(0,255,255,255)
        FakeCapture.frames={201:lower,202:upper}
        popups=[{'hwnd':201,'pid':20,'rect':[11,21,4,4]},
                {'hwnd':202,'pid':20,'rect':[12,22,2,2]}]
        def factory(**options):
            # 下一个窗口开始创建前，上一个会话必须已经停止并回收。
            if FakeCapture.created:
                FakeCapture.created[-1].stop.assert_called_once()
            return FakeCapture(**options)
        with patch.dict(sys.modules,{'windows_capture':SimpleNamespace(WindowsCapture=factory)}):
            shot=self.grab(popups=popups)
        self.assertEqual(shot.image.mode,'RGB')
        self.assertEqual(shot.image.size,(8,6))
        self.assertEqual(shot.image.getpixel((1,1)),(240,80,10))
        self.assertEqual(shot.image.getpixel((2,1)),(120,168,5))
        self.assertEqual(shot.image.getpixel((2,2)),(0,0,255))
        self.assertEqual(shot.image.getpixel((3,3)),(255,255,0))
        self.assertEqual([item.options['window_hwnd'] for item in FakeCapture.created],[123,201,202])
        for capture in FakeCapture.created:
            capture.internal.stop.assert_called_once()
            capture.stop.assert_called_once()

    def test_popup_crop_never_expands_main_visible_physical_region(self):
        popup=self.rgba_frame(4,4,(0,255,255,255))
        popup[0,0]=(0,0,255,255)
        FakeCapture.frames={201:popup}
        shot=capture_window(123,Rect(-2,20,8,6),monitors=[self.mon],
                            popups=[{'hwnd':201,'pid':20,'rect':[-1,19,4,4]}])
        self.assertEqual(shot.phys_origin,(0,20))
        self.assertEqual(shot.image.size,(6,6))
        self.assertEqual(shot.image.getpixel((0,0)),(0,255,255))
        self.assertEqual(shot.image.getpixel((2,2)),(0,255,255))
        self.assertEqual(shot.image.getpixel((0,3)),(240,80,10))

    def test_any_popup_closed_timeout_or_wrong_size_rejects_entire_composite(self):
        popup={'hwnd':201,'pid':20,'rect':[11,21,4,4]}
        for mode in ('closed','waiting','frame'):
            with self.subTest(mode=mode):
                FakeCapture.created=[]
                FakeCapture.modes={201:mode}
                # 默认帧为8x6，故frame模式也必须因尺寸错误整轮失败。
                with self.assertRaises(CaptureFailed):
                    self.grab(popups=[popup],timeout_s=0)
                self.assertEqual(len(FakeCapture.created),2)
                for capture in FakeCapture.created:
                    capture.stop.assert_called_once()

    def test_read_only_capture_accepts_transparent_popup_without_hiding_visible_menu(self):
        FakeCapture.frames = {
            201: self.rgba_frame(4, 4, (0, 0, 0, 0)),
            202: self.rgba_frame(4, 4, (0, 0, 0, 255)),
        }
        FakeCapture.frames[202][1, 1] = (255, 255, 255, 255)
        transparent = {'hwnd': 201, 'pid': 20, 'rect': [11, 21, 4, 4]}
        visible = {'hwnd': 202, 'pid': 20, 'rect': [12, 22, 4, 4]}
        shot = self.grab(popups=[transparent, visible], allow_transparent_popups=True)
        self.assertEqual(shot.image.getpixel((1, 1)), (240, 80, 10))
        self.assertEqual(shot.image.getpixel((3, 3)), (255, 255, 255))
        with self.assertRaises(CaptureFailed):
            self.grab(popups=[transparent])

    def test_read_only_capture_rejects_main_black_and_opaque_black_popup(self):
        FakeCapture.frames[201] = self.rgba_frame(4, 4, (0, 0, 0, 255))
        with self.assertRaises(CaptureFailed):
            self.grab(popups=[{'hwnd': 201, 'pid': 20, 'rect': [11, 21, 4, 4]}],
                      allow_transparent_popups=True)
        FakeCapture.frames[123] = self.rgba_frame(8, 6, (0, 0, 0, 0))
        with self.assertRaises(CaptureFailed):
            self.grab(allow_transparent_popups=True)

    def test_invisible_popup_still_cannot_fail_silently(self):
        FakeCapture.modes={201:'closed'}
        with self.assertRaises(CaptureFailed):
            self.grab(popups=[{'hwnd':201,'pid':20,'rect':[50,50,4,4]}])
        self.assertEqual(len(FakeCapture.created),2)
        for capture in FakeCapture.created:
            capture.stop.assert_called_once()

    def test_cancel_between_window_sessions_does_not_start_popup_capture(self):
        class Cancelled(Exception): pass
        cancelled=[False]
        def checkpoint():
            if cancelled[0]: raise Cancelled()
        def factory(**options):
            capture=FakeCapture(**options)
            capture.stop.side_effect=lambda:cancelled.__setitem__(0,True)
            return capture
        with patch.dict(sys.modules,{'windows_capture':SimpleNamespace(WindowsCapture=factory)}):
            with self.assertRaises(Cancelled):
                self.grab(popups=[{'hwnd':201,'pid':20,'rect':[11,21,4,4]}],before_grab=checkpoint)
        self.assertEqual(len(FakeCapture.created),1)
        FakeCapture.created[0].stop.assert_called_once()

    def test_cancelled_popup_frame_is_not_copied_and_discards_main_result(self):
        class Cancelled(Exception): pass
        cancelled=[False]
        FakeCapture.frames={201:self.rgba_frame(4,4,(0,255,0,255))}
        def before_frame():
            if FakeCapture.created[-1].options['window_hwnd']==201:
                cancelled[0]=True
        FakeCapture.before_frame=before_frame
        def checkpoint():
            if cancelled[0]: raise Cancelled()
        with patch('zhilu.capture.window.Image.fromarray',wraps=Image.fromarray) as copy:
            with self.assertRaises(Cancelled):
                self.grab(popups=[{'hwnd':201,'pid':20,'rect':[11,21,4,4]}],before_grab=checkpoint)
        self.assertEqual(copy.call_count,1)
        self.assertEqual(len(FakeCapture.created),2)
        for capture in FakeCapture.created:
            capture.stop.assert_called_once()


if __name__=='__main__': unittest.main()
