"""弹出窗口归属、次序与失效检查；完全使用替代 Win32。"""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from zhilu_sample.window_target import Windows, snapshot_valid, WindowRef
from zhilu_sample.native_input import NativeAPI
from zhilu_sample import pipeline as P


class PopupTargetTest(unittest.TestCase):
    def api(self):
        api=object.__new__(Windows)
        owners={21:10,22:21,23:10,24:0,25:10}
        def enum(callback, extra):
            return all(callback(hwnd,extra) for hwnd in (22,21,23,24,25,10))
        api.user=SimpleNamespace(EnumWindows=enum,GetWindow=lambda hwnd,flag:owners.get(hwnd,0),
                                 IsWindow=lambda hwnd:True,IsWindowVisible=lambda hwnd:hwnd!=25,
                                 IsIconic=lambda hwnd:False)
        api.tooltip=lambda hwnd:False
        api.pid=lambda hwnd:99 if hwnd==23 else 50
        api.rect=lambda hwnd:(0,0,400,300) if hwnd==10 else (20,30,100,80)
        api.foreground=lambda:10
        return api

    def test_enumeration_keeps_only_visible_same_process_owned_windows_in_draw_order(self):
        api=self.api()
        self.assertEqual([item['hwnd'] for item in api.owned_popups(10)],[21,22])
        self.assertFalse(api.owned_by(24,10))
        self.assertTrue(api.owned_by(22,10))

    def test_hover_tooltip_is_excluded_but_menus_remain(self):
        api = self.api()
        api.tooltip = lambda hwnd: hwnd == 22
        self.assertEqual([item['hwnd'] for item in api.owned_popups(10)], [21])
        snapshot = {'hwnd':10,'pid':50,'rect':[0,0,400,300],'popups':[]}
        self.assertTrue(snapshot_valid(snapshot,api=api,check_popups=False))
        self.assertFalse(snapshot_valid(snapshot,api=api))
        api.rect = lambda hwnd:(1,0,400,300)
        self.assertFalse(snapshot_valid(snapshot,api=api,check_popups=False))

    def test_popup_closing_moving_or_reordering_invalidates_even_a_completion_snapshot(self):
        api=self.api()
        snapshot={'hwnd':10,'pid':50,'rect':[0,0,400,300],'popups':api.owned_popups(10)}
        self.assertTrue(snapshot_valid(snapshot,api=api,own_pid=123))
        for current in ([],list(reversed(snapshot['popups'])),
                        [dict(snapshot['popups'][0],rect=[21,30,100,80]),snapshot['popups'][1]]):
            with patch.object(api,'owned_popups',return_value=current):
                self.assertFalse(snapshot_valid(snapshot,api=api,own_pid=123))

    def test_hit_allows_only_popup_in_this_snapshot_with_current_owner_pid_and_bounds(self):
        api=object.__new__(NativeAPI)
        api.user=SimpleNamespace(WindowFromPhysicalPoint=lambda point:21,GetAncestor=lambda hwnd,flag:21)
        api.pid=lambda hwnd:50
        api.owned_by=lambda child,owner:owner==10
        api.rect=lambda hwnd:(20,30,100,80)
        popups=[{'hwnd':21,'pid':50,'rect':[20,30,100,80]}]
        self.assertFalse(api.hit_target(10,25,35))
        self.assertTrue(api.hit_target(10,25,35,popups=popups))
        for method,replacement in (('pid',lambda hwnd:51),('owned_by',lambda *args:False),
                                   ('rect',lambda hwnd:(21,30,100,80))):
            with patch.object(api,method,replacement):
                self.assertFalse(api.hit_target(10,25,35,popups=popups))

    def test_menu_change_during_frame_capture_rejects_whole_request(self):
        from zhilu_sample import window_target
        worker=P.GroundingWorker('查看菜单',capture_scope='window',target_window=WindowRef(10,50))
        mon=SimpleNamespace(bounds=P._coords.Rect(0,0,400,300),is_primary=True)
        popup={'hwnd':21,'pid':50,'rect':[20,30,100,80]}
        with patch.object(P._coords,'ensure_dpi_awareness'), \
             patch.object(P._coords,'enumerate_monitors',return_value=[mon]), \
             patch.object(window_target,'target_rect',return_value=(0,0,400,300)), \
             patch.object(window_target,'popup_snapshot',side_effect=[[popup],[]]), \
             patch.object(P._capture,'capture_window',return_value=object()) as capture:
            with self.assertRaises(P._capture.CaptureFailed): worker._capture_for_request()
        self.assertEqual(capture.call_args.kwargs['popups'],[popup])


    def test_follow_recaptures_once_when_popup_changes_during_capture(self):
        from zhilu_sample import window_target
        worker = P.GroundingWorker('检查操作结果', capture_scope='window',
                                   target_window=WindowRef(10, 50), follow_request=True)
        mon = SimpleNamespace(bounds=P._coords.Rect(0, 0, 400, 300), is_primary=True)
        popup = {'hwnd': 21, 'pid': 50, 'rect': [20, 30, 100, 80]}
        current = object()
        with patch.object(P._coords, 'ensure_dpi_awareness'), \
             patch.object(P._coords, 'enumerate_monitors', return_value=[mon]), \
             patch.object(window_target, 'target_rect', return_value=(0, 0, 400, 300)), \
             patch.object(window_target, 'popup_snapshot', side_effect=[[popup], [], [], []]), \
             patch.object(P._capture, 'capture_window', side_effect=[object(), current]) as capture:
            self.assertIs(worker._capture_for_request(), current)
        self.assertEqual([call.kwargs['popups'] for call in capture.call_args_list], [[popup], []])
        self.assertEqual(worker.window_snapshot['popups'], [])


if __name__=='__main__': unittest.main()
