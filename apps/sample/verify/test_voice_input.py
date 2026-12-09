"""说一句交互验证：假录音、假转写，不开启麦克风、不联网。"""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QApplication
from zhilu_sample.voice_input import VoiceInput
from zhilu_sample.overlay import GlassOverlay
from zhilu_sample.panel.inputbox import InputBox


class Recorder(QObject):
    changed=pyqtSignal(bool)
    finished=pyqtSignal(bytes)
    failed=pyqtSignal(str)
    def start(self):self.changed.emit(True)
    def finish(self):
        self.changed.emit(False)
        self.finished.emit(b'fake-audio')
    def cancel(self):self.changed.emit(False)


class VoiceInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setup_voice(self, transcriber=None):
        work=[]
        recorder=Recorder()
        transcriber=transcriber or Mock(return_value='打开记事本')
        voice=VoiceInput(recorder=recorder,transcriber=transcriber,dispatch=work.append)
        results=[]
        voice.transcript.connect(results.append)
        return voice,recorder,work,transcriber,results

    def test_record_stop_transcribe_only_yields_text(self):
        voice,recorder,work,transcriber,results=self.setup_voice()
        self.assertEqual(voice.state,'idle')
        transcriber.assert_not_called()
        voice.toggle()
        self.assertEqual(voice.state,'recording')
        voice.toggle()
        self.assertEqual(voice.state,'transcribing')
        self.assertEqual(results,[])
        work.pop()()
        self.assertEqual(results,['打开记事本'])
        self.assertEqual(voice.state,'idle')

    def test_cancel_before_upload_drops_audio_without_request(self):
        voice,recorder,work,transcriber,results=self.setup_voice()
        voice.toggle();voice.toggle();voice.cancel();work.pop()()
        transcriber.assert_not_called()
        self.assertEqual(results,[])

    def test_cancel_during_request_drops_result_and_old_epoch(self):
        voice,recorder,work,transcriber,results=self.setup_voice()
        def complete(*args,**kwargs):
            voice.cancel()
            return '迟到结果'
        transcriber.side_effect=complete
        voice.toggle();voice.toggle()
        epoch=voice._epoch
        work.pop()()
        voice.toggle()
        voice._finished.emit(epoch,'旧转写','')
        self.assertEqual(results,[])
        self.assertEqual(voice.state,'recording')
        voice.cancel()

    def test_service_failure_returns_to_idle_with_safe_message(self):
        error=RuntimeError('内部错误与账号信息')
        error.code='ark_model_not_open'
        voice,recorder,work,transcriber,results=self.setup_voice(Mock(side_effect=error))
        events=[]
        voice.changed.connect(lambda state,message:events.append((state,message)))
        voice.toggle();voice.toggle();work.pop()()
        self.assertEqual(voice.state,'idle')
        self.assertIn('尚未开通',events[-1][1])
        self.assertNotIn('账号',events[-1][1])
        self.assertEqual(results,[])

    def test_transcript_preserves_draft_without_submitting(self):
        sent=[]
        box=InputBox(on_submit=sent.append)
        self.addCleanup(box.close)
        box.setPlainText('原来的草稿')
        box.moveCursor(QTextCursor.MoveOperation.End)
        host=SimpleNamespace(_closing=False,isVisible=lambda:True,input_box=box)
        GlassOverlay._voice_result(host,'新说的一句')
        self.assertEqual(box.toPlainText(),'原来的草稿 新说的一句')
        self.assertEqual(sent,[])

    def test_pause_during_voice_does_not_resume_paused_task(self):
        voice=SimpleNamespace(state='recording',cancel=Mock())
        host=SimpleNamespace(_voice=voice,_task_paused=True,_ai_goal='原任务',_worker=None)
        GlassOverlay.toggle_pause(host)
        voice.cancel.assert_called_once()
        self.assertTrue(host._task_paused)

    def test_voice_busy_disables_capture_but_keeps_cancel_available(self):
        host=SimpleNamespace(_voice=SimpleNamespace(state='transcribing'),_task_paused=False)
        state=GlassOverlay._task_control_state(host)
        self.assertFalse(state['scope_enabled'])
        self.assertFalse(state['voice_enabled'])
        self.assertTrue(state['pause_enabled'])
        self.assertEqual(state['status'],'正在转写')

    def test_actual_overlay_voice_controls_preserve_edits_and_do_not_submit(self):
        voice,recorder,work,transcriber,results=self.setup_voice()
        overlay=GlassOverlay(windowed=True)
        self.addCleanup(overlay.close)
        with patch.object(GlassOverlay,'isVisible',return_value=True), \
             patch.object(GlassOverlay,'_confirm_cloud_use',return_value=True), \
             patch('zhilu_sample.voice_input.VoiceInput',return_value=voice), \
             patch.object(overlay,'_remember_target_window'), \
             patch.object(overlay,'_input_submit') as submit:
            overlay._frost=1
            overlay._task_control_action('voice')
            self.assertEqual(voice.state,'recording')
            overlay._task_control_action('voice')
            self.assertEqual(voice.state,'transcribing')
            overlay.input_box.setPlainText('转写期间修改的草稿')
            overlay.input_box.moveCursor(QTextCursor.MoveOperation.End)
            work.pop()()
            self.assertEqual(overlay.input_box.toPlainText(),'转写期间修改的草稿 打开记事本')
            submit.assert_not_called()
            overlay._task_control_action('voice')
            overlay.collapse_panel()
            self.assertEqual(voice.state,'idle')


if __name__=='__main__':unittest.main()
