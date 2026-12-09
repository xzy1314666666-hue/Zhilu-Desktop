"""首次使用说明的边界检查；不显示对话框、不截图、不录音、不联网。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication
from zhilu_sample.cloud_notice import ensure_cloud_use
from zhilu_sample.overlay import GlassOverlay


class Settings(dict):
    def value(self,key,default=None,**kwargs):return self.get(key,default)
    def setValue(self,key,value):self[key]=value


class CloudNoticeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_confirmation_is_remembered_separately_for_screen_and_voice(self):
        settings=Settings()
        prompt=Mock(return_value=True)
        self.assertTrue(ensure_cloud_use(None,'screen',settings,prompt))
        self.assertTrue(ensure_cloud_use(None,'screen',settings,prompt))
        self.assertEqual(prompt.call_count,1)
        self.assertTrue(ensure_cloud_use(None,'voice',settings,prompt))
        self.assertEqual(prompt.call_count,2)

    def test_cancel_does_not_save_confirmation(self):
        settings=Settings()
        self.assertFalse(ensure_cloud_use(None,'screen',settings,Mock(return_value=False)))
        self.assertEqual(settings,{})

    def test_changing_destination_requires_fresh_consent(self):
        settings = Settings(cloud_notice_v2_screen=True)
        prompt = Mock(return_value=True)
        for recipient in ('方舟', '方舟', 'OpenAI'):
            self.assertTrue(ensure_cloud_use(None, 'screen', settings, prompt, destination=recipient))
        self.assertEqual(prompt.call_count, 2)

    def test_declined_screen_question_preserves_text_without_loading_pipeline(self):
        host=SimpleNamespace(_closing=False,_selecting=False,_worker=None,
                             _confirm_cloud_use=Mock(return_value=False),input_box=Mock())
        with patch('zhilu_sample.overlay._load_pipeline') as load, \
             patch('zhilu_sample.overlay.QTimer.singleShot',side_effect=lambda delay,fn:fn()):
            GlassOverlay._input_submit(host,'请解释画面')
        host.input_box.setPlainText.assert_called_once_with('请解释画面')
        load.assert_not_called()
        self.assertIsNone(host._worker)

    def test_declined_voice_never_constructs_recorder(self):
        host=SimpleNamespace(_voice=None,_confirm_cloud_use=Mock(return_value=False))
        with patch('zhilu_sample.voice_input.VoiceInput') as factory:
            GlassOverlay._toggle_voice(host)
        factory.assert_not_called()

    def test_cancelled_resume_keeps_task_paused(self):
        host=SimpleNamespace(_worker=None,_ai_goal='原目标',_input_submit=Mock(),
                             _sync_task_controls=Mock(),_task_paused=False)
        GlassOverlay._retry_request(host)
        self.assertTrue(host._task_paused)
        host._sync_task_controls.assert_called_once()


if __name__=='__main__':unittest.main()
