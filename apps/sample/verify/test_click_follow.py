"""任务窗口操作跟进验证；模拟事件，不注入鼠标、不截图、不联网。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QRect
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.win32 import mousehook


class ClickFollowTest(unittest.TestCase):
    def setUp(self):
        hit = patch('zhilu_sample.window_target.task_window_at',
                    side_effect=lambda snapshot, x, y: 80 <= x < 680 and 80 <= y < 480)
        self.hit_window = hit.start()
        self.addCleanup(hit.stop)

    def host(self,**fields):
        state=dict(_follow_mode='auto',_capture_scope='window',isVisible=lambda:True,_task_goal='打开记事本',_guide=object(),
                   _task_paused=False,_worker=None,_request_epoch=3,
                   _task_reply={'found':True,'has_box':True,'expects_click':True,
                                'confidence':.9,'say':'点击开始按钮','rect_logical':[100,100,40,30]},
                   _input_submit=Mock(), _clear_arrow=Mock(), guide_end=Mock(),
                   _snap_anim=Mock(), _sync_task_controls=Mock())
        state.update(fields)
        return SimpleNamespace(**state)

    def test_window_action_uses_hook_physical_coordinates(self):
        host = self.host(_dpr=1.5, _follow_window_snapshot={
            'hwnd': 10, 'pid': 20, 'rect': [300, 300, 600, 400]})
        with patch.object(GlassOverlay, '_queue_auto_observe') as enqueue:
            self.hit_window.return_value = False
            self.hit_window.side_effect = None
            GlassOverlay._observe_task_operation(host, 375, 375)
            self.hit_window.assert_called_once_with(host._follow_window_snapshot, 375, 375)
            enqueue.assert_not_called()
            self.hit_window.return_value = True
            GlassOverlay._observe_task_operation(host, 375, 375)
            enqueue.assert_called_once()

    def test_stale_window_waits_for_explicit_continue(self):
        host=self.host(_follow_mode='manual',_capture_scope='window',_dpr=1.25,_guide=None,_guidance_stale=True,
                       _answer_window_snapshot=None,
                       _follow_window_snapshot={'hwnd':10,'pid':20,'rect':[0,0,2560,1440]})
        host._task_actions_state=lambda: {'next': True}
        GlassOverlay._page_move(host,1)
        host._input_submit.assert_called_once_with('重新判断',feedback='refresh')

    def test_hook_follows_list_row_outside_old_box_without_consuming_click(self):
        host=self.host(_capture_scope='window',_follow_mode='auto',_guide=None,_coord_checked=True,_dpr=1,
                       _follow_window_snapshot={'hwnd':10,'pid':20,'rect':[80,80,600,400]},
                       _hook_grab=None,_frost=0,mapFromGlobal=lambda p:p,_selecting=False,
                       _ball_close_hit=lambda p:False,_answer_style_hit=lambda p:None,
                       _task_control_hit=lambda p:None,_task_feedback_hit=lambda p:None,
                       _att_del_hit=lambda p:-1,_att_band_hit=lambda p:False,
                       _ball_hit=lambda p:False,button_rect=lambda:QRect(900,900,10,10))
        host.guide_end.side_effect=lambda reason:setattr(host,'_guide',None)
        callbacks=[]
        with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
            self.assertFalse(GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONDOWN,350,200))
            self.assertFalse(GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONUP,350,200))
        self.assertIsNone(host._guide)
        host._clear_arrow.assert_not_called()
        with patch('zhilu_sample.window_target.follow_context_valid',return_value=True):
            callbacks[-1]()
        host._input_submit.assert_called_once()

    def test_hover_and_click_outside_page_target_keep_original_guide(self):
        snapshot={'hwnd':10,'pid':20,'rect':[80,80,600,400]}
        current={'rect_logical':[100,100,40,30],'action_gesture':'click','window_snapshot':snapshot}
        plan=([current],0)
        host=self.host(_follow_mode='manual',_capture_scope='window',_coord_checked=True,_dpr=1,
                       _answer_window_snapshot=snapshot,_page_plan=plan,_guidance_stale=False,
                       _hook_grab=None,_frost=0,mapFromGlobal=lambda p:p,_selecting=False,
                       _ball_close_hit=lambda p:False,_answer_style_hit=lambda p:None,
                       _task_control_hit=lambda p:None,_task_feedback_hit=lambda p:None,
                       _att_del_hit=lambda p:-1,_att_band_hit=lambda p:False,
                       _ball_hit=lambda p:False,button_rect=lambda:QRect(900,900,10,10),
                       _invalidate_window_guide=Mock())
        callbacks=[]
        with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
            for message in (mousehook.WM_MOUSEMOVE,mousehook.WM_LBUTTONDOWN,mousehook.WM_LBUTTONUP):
                self.assertFalse(GlassOverlay._on_hook_event(host,message,350,200))
        with patch('zhilu_sample.window_target.snapshot_valid',return_value=True):
            for callback in callbacks: callback()
        host._invalidate_window_guide.assert_not_called()
        host._clear_arrow.assert_not_called()
        self.assertIs(host._page_plan,plan)

    def test_pause_aside_recording_busy_and_shutdown_block_follow(self):
        for values in ({'_task_paused':True},{'_aside_active':True},{'_worker':object()},
                       {'_selecting':True},{'_closing':True},{'_task_completed':True},
                       {'_voice':SimpleNamespace(state='recording')},
                       {'_delegate':SimpleNamespace(active=True)}):
            self.assertFalse(GlassOverlay._can_observe_task(self.host(**values)))

    def test_owned_popup_outside_window_can_trigger_analysis(self):
        snapshot = {'hwnd': 10, 'pid': 20, 'rect': [0, 0, 80, 80],
                    'popups': [{'rect': [80, 0, 40, 80]}]}
        host = self.host(_follow_window_snapshot=snapshot)
        self.hit_window.side_effect = None
        self.hit_window.return_value = True
        with patch.object(GlassOverlay, '_queue_auto_observe') as enqueue:
            GlassOverlay._observe_task_operation(host, 100, 30)
        enqueue.assert_called_once_with(host, snapshot)

    def test_click_with_a_known_next_step_preserves_progress_without_reanalysis(self):
        snapshot = {'hwnd': 10, 'pid': 20, 'rect': [80, 80, 600, 400]}
        first = dict(current_action='切到预算工作表', say='点击底部的预算标签', window_snapshot=snapshot)
        second = dict(current_action='找出本月总额', say='在新工作表里看 B2', has_box=True,
                      rect_logical=[110, 125, 40, 20], window_snapshot=snapshot)
        host = self.host(_follow_window_snapshot=snapshot, _page_plan=([first, second], 0),
                         _task_actions_state=lambda: {'next': True}, _observation_revision=1,
                         _display_observation_revision=1)
        queued = []
        with patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda _, fn: queued.append(fn)), \
                patch('zhilu_sample.window_target.follow_context_valid', return_value=True):
            GlassOverlay._observe_task_operation(host, 110, 130)
            GlassOverlay._observe_task_operation(host, 112, 130)
            for callback in queued:
                callback()
        host._input_submit.assert_not_called()
        self.assertIsNone(getattr(host, '_step_confirmations', None))
        GlassOverlay._page_move(host, 1)
        self.assertEqual(host._step_confirmations[1], [first['current_action']])
        self.assertEqual(host._display_reply['say'], second['say'])
        self.assertFalse(host._display_reply['has_box'])
        host._input_submit.assert_not_called()

    def test_scope_change_cancels_pending_check_instead_of_capturing_new_scope(self):
        host=self.host(_capture_scope='window',_follow_mode='auto',
                       _follow_window_snapshot={'hwnd':10,'pid':20,'rect':[0,0,600,400]},_capture_selection=None,
                       _remember_target_window=Mock(),_clear_inline_answer=Mock())
        callbacks=[]
        with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
            GlassOverlay._queue_auto_observe(host)
        GlassOverlay._set_capture_scope(host,'text')
        self.assertEqual(len(callbacks), 1)
        callbacks[0]()
        host._input_submit.assert_not_called()

    def test_actual_hook_route_observes_click_without_consuming_it(self):
        host=self.host(_follow_mode='auto', _capture_scope='window',
                       _follow_window_snapshot={'hwnd':10,'pid':20,'rect':[80,80,200,200]},
                       _coord_checked=True,_dpr=1,_hook_grab=None,_frost=0,
                       mapFromGlobal=lambda point:point,_selecting=False,
                       _ball_close_hit=lambda point:False,_answer_style_hit=lambda point:None,
                       _task_control_hit=lambda point:None,_task_feedback_hit=lambda point:None,
                       _att_del_hit=lambda point:-1,_att_band_hit=lambda point:False,
                       _ball_hit=lambda point:False,button_rect=lambda:QRect(900,900,10,10))
        with patch('zhilu_sample.overlay.QTimer.singleShot') as timer:
            self.assertFalse(GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONDOWN,110,110))
            self.assertFalse(GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONUP,110,110))
            self.hit_window.assert_called_once_with(host._follow_window_snapshot, 110, 110)
            timer.assert_called_once()
            timer.reset_mock()
            GlassOverlay._on_hook_event(host,mousehook.WM_MOUSEMOVE,110,110)
            timer.assert_not_called()
            GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONDOWN,110,110)
            GlassOverlay._on_hook_event(host,mousehook.WM_LBUTTONUP,700,500)
            timer.assert_not_called()
        host._input_submit.assert_not_called()


if __name__=='__main__':unittest.main()
