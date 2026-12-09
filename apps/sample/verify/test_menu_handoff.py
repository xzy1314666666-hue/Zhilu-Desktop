"""菜单继续入口与有依据的临时入口恢复，不注册真实热键、不读取桌面。"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zhilu_sample import pipeline as P
from zhilu_sample.win32 import shell
from run import make_do_action
from zhilu_sample.overlay import GlassOverlay

class MenuHandoffTest(TestCase):
    def test_global_next_dispatches_without_showing_or_focusing_windows(self):
        host=NS(_task_feedback=Mock(),expand=Mock(),setVisible=Mock())
        make_do_action(NS(),host)(shell.HK_NEXT)
        host._task_feedback.assert_called_once_with('next')
        host.expand.assert_not_called()
        host.setVisible.assert_not_called()

    def test_next_hotkey_registration_and_cleanup_match(self):
        with patch.object(shell.user32,'RegisterHotKey',return_value=True) as register:
            registered=shell.register_hotkeys()
        self.assertIn(shell.HK_NEXT,registered)
        self.assertTrue(any(call.args[1]==shell.HK_NEXT and call.args[3]==0x0D for call in register.call_args_list))
        with patch.object(shell.user32,'UnregisterHotKey') as unregister:
            shell.unregister_hotkeys()
        self.assertTrue(any(call.args[1]==shell.HK_NEXT for call in unregister.call_args_list))

    def test_reopening_closed_entry_needs_reason_and_does_not_unlock_completed_operations(self):
        worker=P.GroundingWorker('继续保存图片',completed_steps=['打开文件菜单','输入文件名'],advancing=True)
        entry=P._schemas.GroundingResponse(found=True,say='重新打开文件菜单。',
            current_action='打开文件菜单',action_kind='entry')
        self.assertIsNotNone(worker._progress_problem(entry))
        entry.recovery_reason='当前文件菜单已收起，需要重新打开后继续保存。'
        self.assertIsNone(worker._progress_problem(entry))
        operation=P._schemas.GroundingResponse(found=True,say='再次输入文件名。',
            current_action='输入文件名',action_kind='operation',recovery_reason='再次尝试')
        self.assertIsNotNone(worker._progress_problem(operation))


    def test_auto_boundary_merges_requests_and_preserves_menu_focus(self):
        host=NS(_follow_mode='auto',_capture_scope='window',_task_goal='保存图片',
                _task_reply={'say':'打开文件菜单'},_request_epoch=3,_follow_version=1,
                _guidance_stale=True,_follow_window_snapshot={'hwnd':1,'pid':2},
                _input_submit=Mock(),isVisible=lambda:True)
        callbacks=[]
        with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
            GlassOverlay._queue_auto_observe(host)
            GlassOverlay._queue_auto_observe(host)
        with patch('zhilu_sample.window_target.follow_context_valid',return_value=True):
            for callback in callbacks: callback()
        host._input_submit.assert_called_once()
        self.assertTrue(host._input_submit.call_args.kwargs['automatic_follow'])
        self.assertIn('保存图片',host._input_submit.call_args.kwargs['task_note'])

    def test_auto_boundary_is_cancelled_by_mode_pause_new_task_or_other_window(self):
        for change in ('manual','pause','epoch','task','window','recording','selection','delegate'):
            with self.subTest(change=change):
                host=NS(_follow_mode='auto',_capture_scope='window',_task_goal='保存图片',
                        _task_reply={},_request_epoch=3,_follow_version=1,_guidance_stale=True,
                        _follow_window_snapshot={'hwnd':1,'pid':2},_input_submit=Mock(),isVisible=lambda:True)
                callbacks=[]
                with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
                    GlassOverlay._queue_auto_observe(host)
                if change=='manual':host._follow_mode='manual'
                if change=='pause':host._task_paused=True
                if change=='epoch':host._request_epoch+=1
                if change=='task':host._task_goal='新任务'
                if change=='recording':host._voice=NS(state='recording')
                if change=='selection':host._selecting=True
                if change=='delegate':host._delegate=NS(active=True)
                with patch('zhilu_sample.window_target.follow_context_valid',return_value=change!='window'):
                    for callback in callbacks:callback()
                host._input_submit.assert_not_called()

    def test_manual_boundary_never_schedules_capture(self):
        host=NS(_follow_mode='manual')
        with patch('zhilu_sample.overlay.QTimer.singleShot') as timer:
            GlassOverlay._queue_auto_observe(host)
        timer.assert_not_called()


    def test_changed_metadata_retry_is_bounded_until_new_user_operation(self):
        host=NS(_follow_mode='auto',_capture_scope='window',_task_goal='保存图片',
                _task_reply={},_request_epoch=3,_follow_version=1,_guidance_stale=True,
                _follow_window_snapshot={'hwnd':1,'pid':2},_input_submit=Mock(),isVisible=lambda:True)
        callbacks=[]
        with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
            GlassOverlay._queue_auto_observe(host,retry=True)
            GlassOverlay._queue_auto_observe(host,retry=True)
            self.assertEqual(len(callbacks),1)
            GlassOverlay._queue_auto_observe(host)
            self.assertEqual(host._auto_invalid_retry,0)
            GlassOverlay._queue_auto_observe(host,retry=True)
            self.assertEqual(len(callbacks),3)


    def test_clicking_entry_schedules_observation_without_confirming_step(self):
        snapshot = {'hwnd': 1, 'pid': 2, 'rect': [0, 0, 800, 600]}
        item = {'current_action': '打开菜单', 'action_kind': 'entry', 'window_snapshot': snapshot}
        host = NS(_follow_mode='auto', _capture_scope='window', _task_goal='保存图片',
                  _task_reply=item, _request_epoch=3, _follow_window_snapshot=snapshot,
                  _input_submit=Mock(), isVisible=lambda: True)
        with patch('zhilu_sample.overlay.QTimer.singleShot') as timer, \
             patch('zhilu_sample.window_target.task_window_at', return_value=True):
            GlassOverlay._observe_task_operation(host, 30, 40)
        self.assertIsNone(getattr(host, '_step_confirmations', None))
        with patch('zhilu_sample.window_target.follow_context_valid', return_value=True):
            timer.call_args.args[1]()
        self.assertTrue(host._input_submit.call_args.kwargs['automatic_follow'])
