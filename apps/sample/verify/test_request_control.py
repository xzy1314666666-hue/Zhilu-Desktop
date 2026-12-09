"""窗口范围与暂停的离线检查：Win32、截图和模型全部替换，不读真实桌面。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication
from zhilu_sample.window_target import WindowRef, foreground_target, target_rect
from zhilu_sample import pipeline as P
from zhilu_sample.overlay import GlassOverlay


class FlowHost:
    toggle_pause = GlassOverlay.toggle_pause
    _deliver_request = GlassOverlay._deliver_request
    _request_finished = GlassOverlay._request_finished
    _remember_target_window = GlassOverlay._remember_target_window
    _retry_request = GlassOverlay._retry_request
    def __init__(self):
        self._task_paused = False
        self._resume_pending = False
        self._request_epoch = 4
        self._worker = SimpleNamespace(cancel=Mock())
        self._ai_goal = '原任务'
        self._closing = False
        self._capture_scope = 'window'
        self.events = []
        self.restore_count = 0
    def _restore_after_shot(self): self.restore_count += 1
    def _clear_inline_answer(self): pass
    def _clear_arrow(self): pass
    def guide_end(self, reason): pass
    def _sync_task_controls(self): pass
    def isVisible(self): return True
    def _on_pipeline_ok(self, value): self.events.append(value)
    def _on_pipeline_fail(self, value): self.events.append(value)
    def _on_shot_done(self): self.events.append('captured')
    def _on_pipeline_finished(self): self._worker = None
    def _input_submit(self, goal): self.events.append(('resume', goal))


class FakeWindows:
    def foreground(self): return 10
    def pid(self, hwnd): return 22
    def usable(self, hwnd): return True
    def rect(self, hwnd): return (120, 80, 640, 480)
    def desktop(self, hwnd): return False


class RequestControlTest(unittest.TestCase):
    def setUp(self):
        hit = patch('zhilu_sample.window_target.task_window_at',
                    side_effect=lambda snapshot, x, y: 100 <= x < 400 and 100 <= y < 300)
        hit.start()
        self.addCleanup(hit.stop)

    def test_bad_window_frame_explains_recovery_without_starting_model_request(self):
        worker = P.GroundingWorker('看这个窗口', capture_scope='window')
        errors = []
        worker.fail.connect(errors.append)
        error = P._capture.CaptureFailed('全黑画面', 'mean=0.00')
        with patch.object(worker, '_capture_for_request', side_effect=error), \
                patch.object(worker, '_ask') as ask, patch.object(worker, '_dump_fail') as log:
            worker.run()
        ask.assert_not_called()
        log.assert_called_once_with('capture_failed', str(error))
        self.assertEqual(errors, ['这次没能读到界面内容。等目标界面显示出来，再试一次。'])

    def test_interaction_after_capture_discards_answer_and_waits_for_explicit_retry(self):
        host = FlowHost()
        host._capture_finished = True
        host._follow_mode = 'manual'
        host._show_unlocated_answer = Mock()
        host._task_goal = '原任务'
        host._retry_request = Mock()
        worker = host._worker
        worker.location_requested = True
        worker.window_snapshot = {'hwnd':10, 'pid':22, 'rect':[100,100,300,200]}
        callbacks = []
        with patch('zhilu_sample.overlay.QTimer.singleShot', side_effect=lambda delay,fn:callbacks.append(fn)):
            GlassOverlay._observe_task_operation(host, 150,150)
            GlassOverlay._observe_task_operation(host, 160,150)
            host._deliver_request(worker, 4, 'ok', {'say':'旧画面建议'})
            self.assertEqual(host.events, [])
            host._request_finished(worker)
        with patch('zhilu_sample.window_target.follow_context_valid', return_value=True):
            for callback in callbacks:
                callback()
        host._retry_request.assert_not_called()
        host._show_unlocated_answer.assert_called_once()
        worker.cancel.assert_called_once()

    def test_interaction_before_capture_or_outside_task_does_not_cancel_request(self):
        host = FlowHost()
        host._follow_mode = 'auto'
        host._task_goal = '原任务'
        GlassOverlay._observe_task_operation(host, 150,150)
        host._worker.window_snapshot = {'hwnd':10, 'pid':22, 'rect':[100,100,300,200]}
        host._capture_finished = True
        GlassOverlay._observe_task_operation(host, 900,900)
        host._worker.cancel.assert_not_called()

    def test_changed_frame_still_restores_panel_when_capture_notification_arrives(self):
        host = FlowHost()
        host._follow_mode = 'auto'
        host._task_goal = '原任务'
        host._worker.window_snapshot = {'hwnd':10, 'pid':22, 'rect':[100,100,300,200]}
        with patch('zhilu_sample.overlay.QTimer.singleShot'):
            GlassOverlay._observe_task_operation(host, 150,150)
        host._deliver_request(host._worker, 4, 'captured')
        self.assertEqual(host.restore_count, 1)
        self.assertEqual(host.events, [])

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_own_input_window_does_not_replace_external_target(self):
        api = FakeWindows()
        self.assertEqual(foreground_target(api=api, own_pid=99), WindowRef(10, 22))
        self.assertIsNone(foreground_target(api=api, own_pid=22))

    def test_moved_window_uses_current_bounds(self):
        api = FakeWindows()
        ref = foreground_target(api=api, own_pid=99)
        api.rect = lambda hwnd: (300, 150, 500, 400)
        self.assertEqual(target_rect(ref, api=api), (300, 150, 500, 400))

    def test_destroyed_reused_or_background_window_is_rejected(self):
        for change in ({'usable': lambda hwnd: False}, {'pid': lambda hwnd: 23},
                       {'foreground': lambda: 11}):
            api = FakeWindows()
            for key, value in change.items(): setattr(api, key, value)
            with self.subTest(change=change), self.assertRaises(ValueError):
                target_rect(WindowRef(10, 22), api=api)

    def test_cancel_before_start_makes_no_capture_or_request(self):
        worker = P.GroundingWorker('问题')
        worker.cancel()
        with patch.object(P._capture, 'capture_primary') as capture, patch.object(worker, '_ask') as ask:
            worker.run()
        capture.assert_not_called()
        ask.assert_not_called()

    def test_cancel_during_capture_never_uploads(self):
        worker = P.GroundingWorker('问题')
        def capture():
            worker.cancel()
            return object()
        with patch.object(P._capture, 'capture_primary', side_effect=capture), patch.object(worker, '_ask') as ask:
            worker.run()
        ask.assert_not_called()

    def test_cancel_during_model_call_discards_result_and_does_not_save(self):
        worker = P.GroundingWorker('问题')
        events=[]
        worker.ok.connect(lambda value: events.append(value))
        def ask(shot):
            worker.cancel()
            return {'say': '迟到结果'}
        with patch.object(P._capture, 'capture_primary', return_value=object()), patch.object(worker, '_ask', side_effect=ask), patch.object(worker, '_dump') as dump:
            worker.run()
        self.assertEqual(events, [])
        dump.assert_not_called()

    def test_window_scope_never_falls_back_to_full_screen(self):
        worker = P.GroundingWorker('问题', capture_scope='window', target_window=None)
        with patch.object(P._capture, 'capture_primary') as full, patch.object(worker, '_ask') as ask:
            worker.run()
        full.assert_not_called()
        ask.assert_not_called()

    def test_pause_invalidates_already_queued_results(self):
        host = FlowHost()
        worker, token = host._worker, host._request_epoch
        host.toggle_pause()
        self.assertTrue(host._task_paused)
        worker.cancel.assert_called_once()
        host._task_paused = False  # 即使已经恢复，旧代次仍不能返回。
        host._deliver_request(worker, token, 'ok', {'say': '旧结果'})
        self.assertEqual(host.events, [])

    def test_resume_waits_for_old_worker_to_finish(self):
        host = FlowHost()
        worker = host._worker
        host.toggle_pause()
        host.toggle_pause()
        self.assertTrue(host._resume_pending)
        self.assertEqual(host.events, [])
        host._request_finished(worker)
        self.assertEqual(host.events, [('resume', '原任务')])

    def test_window_capture_isolates_target_instead_of_copying_visible_overlays(self):
        from zhilu_sample import window_target
        worker = P.GroundingWorker('问题', capture_scope='window', target_window=WindowRef(10, 22))
        mon = SimpleNamespace(bounds=P._coords.Rect(0, 0, 1920, 1080), is_primary=True)
        shot = object()
        with patch.object(P._coords, 'ensure_dpi_awareness'), patch.object(P._coords, 'enumerate_monitors', return_value=[mon]), patch.object(window_target, 'target_rect', return_value=(120, 80, 640, 480)), patch.object(window_target, 'popup_snapshot',return_value=[]), patch.object(P._capture, 'capture_window', return_value=shot, create=True) as window, patch.object(P._capture, 'capture_region', side_effect=AssertionError('当前窗口不能混入外部浮层')) as region, patch.object(P._capture, 'capture_primary') as full:
            self.assertIs(worker._capture_for_request(), shot)
            self.assertEqual(window.call_args.args, (10,P._coords.Rect(120,80,640,480)))
            region.assert_not_called()
            full.assert_not_called()

    def test_tracker_keeps_external_window_when_input_has_focus(self):
        host = FlowHost()
        with patch('zhilu_sample.window_target.foreground_target', side_effect=[WindowRef(10, 22), None]):
            host._remember_target_window()
            host._remember_target_window()
        self.assertEqual(host._target_window, WindowRef(10, 22))

    def test_old_worker_cannot_clear_new_worker(self):
        host = FlowHost()
        current = host._worker
        host._request_finished(object())
        host._deliver_request(object(), host._request_epoch, 'ok', {'say': '旧结果'})
        self.assertIs(host._worker, current)
        self.assertEqual(host.events, [])

    def test_network_layer_does_not_retry_after_pause(self):
        from zhilu.llm import client as network
        client = network.ModelClient(base_url='https://offline.invalid',
                                     auth_token='offline-test', api_key='offline-test', max_retries=2)
        cancelled = [False]
        client._cancel_check = lambda: cancelled[0]
        def fail_once(*args, **kwargs):
            cancelled[0] = True
            return SimpleNamespace(status_code=503, text='offline failure')
        with patch.object(network.httpx, 'post', side_effect=fail_once) as post, patch.object(network.time, 'sleep'):
            with self.assertRaises(P.LLMError) as caught:
                client.complete('离线测试')
        self.assertEqual(caught.exception.code, 'llm_cancelled')
        self.assertEqual(post.call_count, 1)

    def test_crop_origin_and_dpi_are_preserved_when_drawing(self):
        from PIL import Image
        worker = P.GroundingWorker('问题')
        shot = P._capture.CaptureResult(Image.new('RGB', (800, 600), 'white'),
                                       'primary', (200, 100), 1.25, 0)
        parsed = P._schemas.GroundingResponse(found=True, confidence=.9, bbox=[.25, .25, .5, .5])
        mon = P._coords.MonitorInfo('primary', P._coords.Rect(0, 0, 1920, 1080),
                                    P._coords.Rect(0, 0, 1920, 1040), 120, True)
        with patch.object(worker, '_primary', return_value=mon):
            data = worker._shape(shot, parsed, SimpleNamespace(latency_ms=1, attempts=1), shot.size)
        self.assertEqual(data['rect_phys'], [400, 250, 200, 150])
        self.assertEqual(data['rect_logical'], [320, 200, 160, 120])
        parsed.confidence = .03
        weak = worker._shape(shot, parsed, SimpleNamespace(latency_ms=1, attempts=1), shot.size)
        self.assertFalse(weak['has_box'])
        self.assertIsNone(weak['rect_phys'])

    def test_window_rejection_restores_capture_clear_state(self):
        host = FlowHost()
        host._deliver_request(host._worker, host._request_epoch, 'fail', '请切回目标窗口')
        self.assertEqual(host.restore_count, 1)
        self.assertEqual(host.events, ['请切回目标窗口'])

    def test_pause_during_window_preflight_prevents_capture(self):
        from zhilu_sample import window_target
        worker = P.GroundingWorker('问题', capture_scope='window', target_window=WindowRef(10, 22))
        mon = SimpleNamespace(bounds=P._coords.Rect(0, 0, 1920, 1080), is_primary=True)
        def monitors():
            worker.cancel()
            return [mon]
        with patch.object(P._coords, 'ensure_dpi_awareness'), patch.object(P._coords, 'enumerate_monitors', side_effect=monitors), patch.object(window_target, 'target_rect', return_value=(120, 80, 640, 480)), patch.object(P._capture, 'capture_window') as capture:
            with self.assertRaises(P._RequestCancelled):
                worker._capture_for_request()
        capture.assert_not_called()

    def test_pause_during_capture_initialization_is_checked_before_pixels(self):
        from zhilu.capture import screen
        worker = P.GroundingWorker('问题')
        grab = Mock()
        class CaptureContext:
            def __enter__(self):
                worker.cancel()
                return SimpleNamespace(grab=grab)
            def __exit__(self, *args): return False
        with patch.dict(sys.modules, {'mss': SimpleNamespace(mss=lambda: CaptureContext())}):
            with self.assertRaises(P._RequestCancelled):
                screen._grab(P._coords.Rect(100, 100, 200, 100), 'primary', 1,
                             before_grab=worker._checkpoint)
        grab.assert_not_called()

    def test_compact_pause_button_calls_pause_and_labels_pending_resume(self):
        from zhilu_sample.inline_guide import TaskControls
        pause = Mock()
        controls = TaskControls(pause)
        self.addCleanup(controls.close)
        controls.set_state('已暂停 · 停止观察', True)
        self.assertEqual(controls.pause.text(), '继续')
        controls.pause.click()
        pause.assert_called_once()
        controls.set_state('正在等待回答', False, pending=True)
        self.assertEqual(controls.pause.text(), '取消继续')

    def test_pause_shortcut_dispatch_does_not_register_system_hotkeys(self):
        from run import make_do_action
        from zhilu_sample.win32.shell import HK_PAUSE
        callback = Mock()
        make_do_action(SimpleNamespace(), SimpleNamespace(toggle_pause=callback))(HK_PAUSE)
        callback.assert_called_once()



if __name__ == '__main__': unittest.main()
