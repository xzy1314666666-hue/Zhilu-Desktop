"""纯文字路径必须绕过截图、窗口读取和定位；只使用假网络与隐藏覆盖层。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication
from zhilu_sample import pipeline as P
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.cloud_notice import ensure_cloud_use
from zhilu_sample.win32 import mousehook
from test_product_flow import OfflineWorker
from test_cloud_notice import Settings


class TextQuestionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_text_worker_never_captures_waits_for_screen_or_emits_captured(self):
        worker = P.GroundingWorker('自动字幕是什么', capture_scope='text', answer_style='detailed',
                                   history_note='之前聊过字幕', task_note='原任务是添加字幕')
        answers, failures, captured = [], [], []
        worker.ok.connect(answers.append)
        worker.fail.connect(failures.append)
        worker.captured.connect(lambda: captured.append(True))
        client = Mock()
        client.complete.return_value = SimpleNamespace(
            text='{"found":true,"say":"自动字幕将语音转成文字。","steps":["通用方法"],'
                 '"task_complete":true,"completion_evidence":"虚构结果","expects_click":true,'
                 '"bbox":[0.1,0.2,0.3,0.4]}', latency_ms=1, attempts=1)
        with patch.object(worker, '_capture_for_request') as capture, \
             patch.object(P.time, 'sleep') as settle, patch.object(worker, '_dump') as dump, \
             patch.object(P._llm, 'ModelClient', return_value=client):
            worker.run()
        capture.assert_not_called()
        settle.assert_not_called()
        self.assertEqual(captured, [])
        self.assertEqual(failures, [])
        reply = answers[0]
        self.assertEqual(reply['capture_scope'], 'text')
        self.assertFalse(reply['found'] or reply['task_complete'] or reply['expects_click'])
        self.assertIsNone(reply['rect_logical'])
        self.assertEqual(client.complete.call_args.kwargs['images'], [])
        prompt = client.complete.call_args.args[0]
        self.assertIn('之前聊过字幕', prompt)
        self.assertIn('原任务是添加字幕', prompt)
        self.assertIn('详细回答', prompt)
        dump.assert_called_once_with(reply, None)

    def test_cancelled_text_request_never_writes_or_delivers_late_answer(self):
        for before in (True, False):
            worker = P.GroundingWorker('文字问题', capture_scope='text')
            answers = []
            worker.ok.connect(answers.append)
            def answer():
                worker.cancel()
                return {'say': '迟到回答'}
            if before:
                worker.cancel()
            with patch.object(worker, '_ask_text', side_effect=answer) as ask, \
                 patch.object(worker, '_dump') as dump:
                worker.run()
            self.assertEqual(ask.call_count, int(not before))
            dump.assert_not_called()
            self.assertEqual(answers, [])

    def test_text_notice_does_not_grant_screen_use(self):
        settings = Settings()
        prompt = Mock(return_value=True)
        self.assertTrue(ensure_cloud_use(None, 'text', settings, prompt))
        self.assertTrue(ensure_cloud_use(None, 'text', settings, prompt))
        self.assertEqual(prompt.call_count, 1)
        self.assertNotIn('cloud_notice_v2_screen', settings)
        self.assertTrue(ensure_cloud_use(None, 'screen', settings, prompt))
        self.assertEqual(prompt.call_count, 2)

    def test_explicit_region_attachment_takes_precedence_in_both_modes(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=Settings()))
            confirm = stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline',
                                      return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            blank = stack.enter_context(patch.object(overlay, '_blank_for_shot'))
            stack.enter_context(patch.object(overlay, '_remember_target_window'))
            for scope in ('screen', 'text'):
                overlay._set_capture_scope(scope)
                overlay._draft_region = QPixmap(48, 36)
                overlay._draft_region.fill()
                overlay._input_submit('解释框选画面')
                worker = overlay._worker
                self.assertEqual(worker.options['capture_scope'], 'materials')
                self.assertEqual(worker.material_region.width(), 48)
                self.assertEqual(worker.material_region.height(), 36)
                confirm.assert_called_with('materials')
                worker.finished.emit()
            blank.assert_not_called()

    def test_actual_overlay_text_aside_keeps_original_screen_scope_for_return(self):
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: default
        with ExitStack() as stack:
            stack.enter_context(patch.object(mousehook, 'install', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch.object(mousehook, 'uninstall', side_effect=AssertionError('禁止钩子')))
            stack.enter_context(patch('zhilu_sample.overlay.QSettings', return_value=settings))
            confirm = stack.enter_context(patch.object(GlassOverlay, '_confirm_cloud_use', return_value=True))
            stack.enter_context(patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=OfflineWorker)))
            target = stack.enter_context(patch('zhilu_sample.window_target.foreground_target', return_value=None))
            overlay = GlassOverlay(windowed=True)
            stack.callback(overlay.close)
            stack.enter_context(patch.object(GlassOverlay, 'isVisible', return_value=True))
            for name in ('_blank_for_shot','_snap_anim','_clear_arrow','guide_end'):
                stack.enter_context(patch.object(overlay, name))
            overlay._frost = 1
            overlay._capture_scope = 'selection'
            overlay._capture_selection = (100,100,300,200)
            overlay._task_goal = '给视频添加字幕'
            overlay._task_reply = {'say': '点击字幕入口', 'steps': ['打开字幕面板']}
            overlay._set_capture_scope('text')
            overlay._input_submit('自动字幕是什么原理')
            first = overlay._worker
            self.assertEqual(first.options['capture_scope'], 'text')
            overlay._blank_for_shot.assert_not_called()
            first.mark_blanked.assert_not_called()
            target.assert_not_called()
            confirm.assert_called_with('text')
            first.ok.emit({'capture_scope':'text','found':False,'say':'这是将语音识别为文字的功能。',
                           'steps':['通用处理流程'],'task_relation':'new'})
            first.finished.emit()
            self.assertTrue(overlay._aside_active)
            self.assertEqual(overlay._task_goal, '给视频添加字幕')
            self.assertEqual(overlay._task_reply['say'], '点击字幕入口')
            self.assertEqual(overlay._task_actions_state(), {'refresh':True})
            self.assertIsNone(getattr(overlay,'_inline_guide',None))
            self.assertIn('语音识别',overlay._ai_thread[-1][1])
            overlay._task_control_action('return')
            second = overlay._worker
            self.assertEqual(overlay._capture_scope, 'selection')
            self.assertEqual(second.options['selection_rect'], (100,100,300,200))
            self.assertIn('原始任务：给视频添加字幕', second.options['task_note'])
            overlay._blank_for_shot.assert_called_once()
            confirm.assert_called_with('screen')
            overlay._end_task()
            second.finished.emit()
            # 纯文字任务之间切换、再返回，也不能误恢复成窗口截图。
            overlay._blank_for_shot.reset_mock()
            overlay._set_capture_scope('text')
            overlay._input_submit('解释PNG')
            third = overlay._worker
            third.ok.emit({'capture_scope':'text','found':False,'say':'PNG支持无损压缩。','task_relation':'new'})
            third.finished.emit()
            overlay._input_submit('新任务，解释JPEG')
            fourth = overlay._worker
            fourth.ok.emit({'capture_scope':'text','found':False,'say':'JPEG通常使用有损压缩。','task_relation':'new'})
            fourth.finished.emit()
            overlay._task_control_action('return')
            self.assertEqual(overlay._task_goal, '解释PNG')
            self.assertEqual(overlay._worker.options['capture_scope'], 'text')
            overlay._blank_for_shot.assert_not_called()
            final = overlay._worker
            overlay._end_task()
            final.finished.emit()


if __name__ == '__main__':
    unittest.main()
