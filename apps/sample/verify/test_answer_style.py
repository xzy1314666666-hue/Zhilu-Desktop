"""回答详略的离线检查；不采集桌面、不调用模型、不改用户设置。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QPushButton
from zhilu_sample import pipeline as P
from zhilu_sample.inline_guide import InlineGuide
from zhilu_sample.overlay import GlassOverlay


class AnswerStyleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_card_shows_entire_generated_answer_without_local_length_buttons(self):
        card = InlineGuide()
        self.addCleanup(card.close)
        answer = '点击右侧字幕按钮。然后选择自动识别，完成后检查识别结果。'
        card.set_answer('字幕', answer, QRect(100, 100, 40, 40), QRect(0, 0, 1280, 720))
        self.assertEqual(card.body.text(), answer)
        self.assertFalse(any(b.text() in ('简略', '详细') for b in card.findChildren(QPushButton)))

    def test_selected_style_reaches_actual_model_prompt(self):
        from PIL import Image
        shot = P._capture.CaptureResult(Image.new('RGB', (300, 150), 'white'),
                                       'primary', (0, 0), 1, 0)
        prompts = {}
        for style in ('brief', 'detailed'):
            worker = P.GroundingWorker('怎样设置字幕')
            worker.answer_style = style
            client = Mock()
            client.complete.return_value = SimpleNamespace(text='offline')
            parsed = P._schemas.GroundingResponse(found=False, say='离线回答')
            with patch.object(P._llm, 'ModelClient', return_value=client), patch.object(worker, '_parse_or_problem', return_value=(parsed, None, False)), patch.object(worker, '_shape', return_value={}):
                worker._ask(shot)
            prompts[style] = client.complete.call_args.args[0]
        self.assertNotEqual(prompts['brief'], prompts['detailed'])
        self.assertIn('本轮回答详略：简略', prompts['brief'])
        self.assertIn('本轮回答详略：详细', prompts['detailed'])
        for prompt in prompts.values():
            self.assertIn('框选只指定观察区域，不会搜索或打开文件', prompt)
            self.assertIn('无法确定用户指哪个文件', prompt)
            self.assertIn('不必强凑两步', prompt)
            self.assertNotIn('steps **至少写 2 步**', prompt)
        self.assertNotIn('用一两句大白话回答用户', prompts['detailed'])
        self.assertNotIn('2-4 句以内', prompts['detailed'])
        self.assertNotIn('先用一两句大白话回答他', prompts['detailed'])
        default_prompt = P._prompts.build_grounding_prompt('文件在哪怎么打开', image_size=(300, 150))
        self.assertIn('本轮回答详略：简略', default_prompt)
        self.assertIn('无法确定用户指哪个文件', default_prompt)
        self.assertNotIn('2-4 句以内', default_prompt)
        self.assertNotIn('steps **至少写 2 步**', default_prompt)

    def test_product_submission_freezes_panel_choice_in_worker(self):
        host = SimpleNamespace(_closing=False, _selecting=False, _worker=None,
                               SETTINGS_ORG='offline', SETTINGS_APP='offline',
                               INPUT_KEY='history', INPUT_KEEP=20,
                               _remember_target_window=Mock(), _clear_arrow=Mock(),
                               _snap_anim=Mock(), _blank_for_shot=Mock(),
                               glass=SimpleNamespace(sel=None), _guide=None,
                               _ai_thread=[], _capture_scope='selection',
                               _capture_selection=(100, 100, 300, 150),
                               _answer_style='detailed', _request_epoch=0)
        def create_worker(goal, **kwargs):
            kwargs.pop('parent')
            worker = P.GroundingWorker(goal, **kwargs)
            worker.start = Mock()
            return worker
        settings = Mock()
        settings.value.return_value = []
        host._confirm_cloud_use=lambda kind:True
        with patch('zhilu_sample.overlay.QSettings', return_value=settings), patch('zhilu_sample.overlay._load_pipeline', return_value=SimpleNamespace(GroundingWorker=create_worker)):
            GlassOverlay._input_submit(host, '解释这里')
        self.assertEqual(host._worker.answer_style, 'detailed')
        host._answer_style = 'brief'
        self.assertEqual(host._worker.answer_style, 'detailed')
        host._worker.start.assert_called_once()

if __name__ == '__main__': unittest.main()
