"""完成回答和实际隐藏覆盖层的收尾检查；不截图、不联网、不注入桌面输入。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication
from PIL import Image
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.guidance import confirmed_completion, task_snapshot
from zhilu_sample.win32 import mousehook
from zhilu_sample import pipeline
from test_product_flow import OfflineWorker


def completed(**changes):
    data = dict(found=False, has_box=False, task_complete=True, expects_click=False,
                completion_evidence='外观设置中，深色选项显示为当前已选模式。',
                say='已切换为深色模式。', steps=[], task_relation='continue')
    data.update(changes)
    return data


class TaskCompletionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_completion_requires_explicit_state_evidence_and_no_remaining_action(self):
        self.assertTrue(confirmed_completion(completed()))
        for change in ({'task_complete': False}, {'completion_evidence': '  '}, {'say': ''},
                       {'found': True}, {'has_box': True}, {'bbox_norm': [.1,.2,.3,.4]},
                       {'rect_logical': [1,2,3,4]}, {'expects_click': True},
                       {'steps': ['还要点击应用']}, {'task_complete': 'true'}):
            with self.subTest(change=change):
                self.assertFalse(confirmed_completion(completed(**change)))
        self.assertFalse(confirmed_completion({'say': '完成了', 'confidence': 1}))

    def test_aside_or_unclear_relation_cannot_complete_original_task(self):
        saved = task_snapshot('切换深色模式', {'say': '点击深色'}, 'window', None)
        for relation in ('aside', 'unknown'):
            host = SimpleNamespace(_request_task=saved, _task_goal=saved['goal'],
                                   _ai_goal='这个选项是什么意思')
            GlassOverlay._apply_task_reply(host, completed(task_relation=relation))
            self.assertFalse(host._task_completed)
            self.assertEqual(host._task_reply['say'], '点击深色')

    def test_pipeline_preserves_completion_fields_without_creating_a_target(self):
        schemas = pipeline._schemas
        schemas.assert_field_specs_match_struct()
        schemas.assert_examples_match_struct()
        parsed = schemas.parse_response('{"found":false,"task_complete":true,'
                                        '"completion_evidence":"深色为当前模式",'
                                        '"say":"已切换为深色模式","steps":[]}')
        worker = pipeline.GroundingWorker('切换深色模式')
        shot = pipeline._capture.CaptureResult(Image.new('RGB', (300,150), 'white'),
                                              'primary', (0,0), 1, 0)
        reply = worker._shape(shot, parsed, SimpleNamespace(latency_ms=1, attempts=1), (300,150))
        self.assertTrue(reply['task_complete'])
        self.assertEqual(reply['completion_evidence'], '深色为当前模式')
        self.assertIsNone(reply['rect_logical'])
        self.assertTrue(confirmed_completion(reply))

    def test_complete_answer_can_reference_visible_evidence_without_leaving_an_action_target(self):
        parsed, problem, _ = pipeline.GroundingWorker._parse_or_problem(
            '{"found":true,"task_complete":true,"completion_evidence":"深色已选中",'
            '"say":"切换完成","steps":[],"expects_click":false,'
            '"bbox":[0.1,0.2,0.3,0.4],"x":0.2,"y":0.3,"element_id":5}')
        self.assertIsNone(problem)
        self.assertTrue(parsed.task_complete)
        self.assertFalse(parsed.found)
        self.assertIsNone(parsed.bbox)
        self.assertIsNone(parsed.element_id)
        self.assertIsNone(parsed.x)
        for extra in ('"steps":["还要点击应用"]', '"expects_click":true',
                      '"completion_evidence":""'):
            raw = '{"found":false,"task_complete":true,"say":"完成",' + extra + '}'
            candidate, problem, _ = pipeline.GroundingWorker._parse_or_problem(raw)
            self.assertIsNone(problem)
            self.assertFalse(candidate.task_complete)

    def test_completed_task_keeps_recheck_but_cannot_pause_or_auto_follow(self):
        host = SimpleNamespace(_task_goal='切换深色模式', _ai_goal='检查操作结果',
                               _task_reply=completed(), _task_completed=True, _worker=None,
                               _task_paused=False, _guide=object(), isVisible=lambda: True)
        state = GlassOverlay._task_control_state(host)
        self.assertEqual(state['status'], '任务已完成')
        self.assertFalse(state['pause_enabled'])
        self.assertFalse(state['end_enabled'])
        self.assertEqual(GlassOverlay._task_actions_state(host), {'refresh': True})
        self.assertFalse(GlassOverlay._can_observe_task(host))
        GlassOverlay.toggle_pause(host)
        self.assertFalse(host._task_paused)

    def test_actual_overlay_finishes_without_marking_every_suggested_step_done_and_can_recheck(self):
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        with ExitStack() as stack:
            stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            for name in ('_blank_for_shot', '_snap_anim', '_remember_target_window',
                         'guide_end', 'guide_begin', '_clear_arrow', '_set_arrow'):
                stack.enter_context(patch.object(overlay, name))
            overlay._frost = 1
            overlay._input_submit('切换深色模式')
            first = overlay._worker
            first.ok.emit({'found': True, 'has_box': True, 'rect_logical': [100,100,30,30],
                           'say': '点击深色模式', 'steps': ['打开外观设置','选择深色模式'],
                           'task_relation': 'new'})
            first.finished.emit()
            overlay._task_feedback('refresh')
            final = overlay._worker
            self.assertIn('原始任务：切换深色模式', final.options['task_note'])
            final.ok.emit(completed())
            final.finished.emit()
            self.assertTrue(overlay._awaiting_completion)
            overlay._task_feedback('finish')
            self.assertEqual(overlay._task_goal, '')
            self.assertIsNone(overlay._worker)
            self.assertFalse(overlay._awaiting_completion)
            self.assertIn('按你的确认结束',overlay._ai_thread[-1][1])
            self.assertEqual(overlay._task_actions_state(),{})
            overlay._task_feedback('refresh')
            self.assertIsNone(overlay._worker)
            self.assertEqual(overlay._task_control_state()['status'], '未观察')

    def test_guidance_follows_new_targets_and_waits_for_user_to_finish(self):
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        with ExitStack() as stack:
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            for name in ('_blank_for_shot', '_snap_anim', '_remember_target_window',
                         '_clear_arrow', '_set_arrow'):
                stack.enter_context(patch.object(overlay, name))
            stack.enter_context(patch.object(overlay, 'shrink_to'))
            stack.enter_context(patch.object(overlay, 'expand'))
            # 真实引导/说明窗口生命周期；只替换采集、网络和动画。
            overlay._input_submit('更换节点')
            first = overlay._worker
            first.ok.emit(dict(found=True, has_box=True, expects_click=True, confidence=.9,
                               rect_logical=[100,100,30,30], say='打开节点列表', task_relation='new'))
            first.finished.emit()
            self.assertIsNone(overlay._guide)
            overlay._set_follow_mode('auto')
            overlay._task_feedback('refresh')
            second = overlay._worker
            self.assertIn('原始任务：更换节点',second.options['task_note'])
            second.ok.emit(dict(found=True,has_box=True,expects_click=True,confidence=.9,
                                rect_logical=[300,180,40,240],say='在列表里选择需要的线路',task_relation='continue'))
            second.finished.emit()
            self.assertEqual(overlay._task_reply['rect_logical'],[300,180,40,240])
            overlay._task_feedback('refresh')
            final = overlay._worker
            final.ok.emit(completed(say='新线路已选中。',completion_evidence='当前连接显示为新线路'))
            final.finished.emit()
            self.assertFalse(overlay._task_completed)
            self.assertTrue(overlay._awaiting_completion)
            self.assertIsNone(overlay._guide)
            self.assertTrue(overlay._task_actions_state()['finish'])
            self.assertEqual(overlay._task_control_state()['status'],'请确认已完成')
            overlay._task_feedback('finish')
            self.assertEqual(overlay._task_goal,'')
            self.assertFalse(overlay._awaiting_completion)
            self.assertIsNone(overlay._worker)
            self.assertIsNone(getattr(overlay,'_inline_guide',None))
            overlay._end_task()
            self.assertEqual(overlay._task_actions_state(),{})

    def test_user_completion_ends_unverified_task_without_capture_or_model_and_cancels_timer(self):
        for trigger in ('button','text','legacy_feedback'):
            with self.subTest(trigger=trigger), ExitStack() as stack:
                settings=Mock();settings.value.side_effect=lambda key,default=None:default
                stack.enter_context(patch('zhilu_sample.overlay.QSettings',return_value=settings))
                overlay=GlassOverlay(windowed=True);stack.callback(overlay.close)
                stack.enter_context(patch.object(GlassOverlay,'isVisible',return_value=True))
                stack.enter_context(patch.object(overlay,'expand'))
                stack.enter_context(patch.object(overlay,'_snap_anim'))
                capture=stack.enter_context(patch.object(overlay,'_blank_for_shot'))
                model=stack.enter_context(patch('zhilu_sample.overlay._load_pipeline'))
                overlay._task_goal=overlay._ai_goal='打开设置'
                overlay._task_reply=dict(found=True,has_box=True,expects_click=True,confidence=.95,
                                         rect_logical=[100,100,30,30],say='点击设置',steps=['点击设置'])
                overlay._display_reply=overlay._task_reply
                overlay._guide=object()
                overlay._follow_mode = 'auto'
                overlay._follow_window_snapshot = {'hwnd': 1, 'pid': 2}
                callbacks=[]
                with patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:callbacks.append(fn)):
                    overlay._queue_auto_observe()
                self.assertEqual(len(callbacks), 1)
                if trigger=='button':overlay._complete_task_by_user()
                elif trigger=='text':overlay._input_submit('结束任务')
                else:overlay._input_submit('结束任务',feedback='finish')
                for callback in callbacks:callback()
                self.assertEqual(overlay._task_goal,'')
                self.assertIsNone(overlay._guide)
                self.assertFalse(overlay._task_control_state()['pause_enabled'])
                self.assertEqual(overlay._task_actions_state(),{})
                self.assertIn('按你的确认结束',overlay._ai_thread[-1][1])
                capture.assert_not_called();model.assert_not_called()


if __name__ == '__main__':
    unittest.main()
