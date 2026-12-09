"""朗读控制的离线检查，使用假语音引擎，不播放、不录音、不联网。"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import sys
from unittest.mock import Mock
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QObject, QRect, pyqtSignal
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTextToSpeech import QTextToSpeech
from zhilu_sample.speech import ReadAloud
from zhilu_sample.inline_guide import InlineGuide


class FakeEngine(QObject):
    stateChanged = pyqtSignal(object)
    errorOccurred = pyqtSignal(object, str)
    def __init__(self):
        super().__init__()
        self.said = []
        self.stop_count = 0
    def state(self): return QTextToSpeech.State.Ready
    def say(self, text): self.said.append(text)
    def stop(self, *args): self.stop_count += 1


class SpeechTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def test_idle_and_stop_never_initialize_engine(self):
        factory = Mock()
        reader = ReadAloud(factory=factory)
        reader.stop()
        reader.toggle('  ')
        factory.assert_not_called()

    def test_full_text_only_starts_on_click_and_second_click_stops(self):
        engine = FakeEngine()
        reader = ReadAloud(factory=lambda parent: engine)
        text = '详细说明。' * 600
        reader.toggle(text)
        self.assertEqual(engine.said, [text])
        self.assertTrue(reader.active)
        reader.toggle(text)
        self.assertFalse(reader.active)
        self.assertEqual(engine.stop_count, 1)
        self.assertEqual(engine.said, [text])

    def test_engine_completion_resets_read_button_state(self):
        engine = FakeEngine()
        reader = ReadAloud(factory=lambda parent: engine)
        reader.toggle('说明')
        engine.stateChanged.emit(QTextToSpeech.State.Ready)
        self.assertFalse(reader.active)

    def test_initialization_error_is_visible_and_can_retry(self):
        engine = FakeEngine()
        factory = Mock(side_effect=[RuntimeError('内部技术细节'), engine])
        reader = ReadAloud(factory=factory)
        events = []
        reader.changed.connect(lambda active, message: events.append((active,message)))
        reader.toggle('说明')
        self.assertFalse(reader.active)
        self.assertIn('本机朗读暂不可用', events[-1][1])
        self.assertNotIn('内部技术细节', events[-1][1])
        reader.toggle('说明')
        self.assertTrue(reader.active)

    def test_new_answer_and_hidden_card_stop_without_auto_play(self):
        card = InlineGuide()
        self.addCleanup(card.close)
        engine = FakeEngine()
        card._speech._factory = lambda parent: engine
        card.set_answer('说明','第一条完整回答',QRect(100,100,30,30),QRect(0,0,1280,720))
        card.show()
        self.assertEqual(engine.said, [])
        card.read_button.click()
        self.assertEqual(engine.said, ['第一条完整回答'])
        self.assertEqual(card.read_button.accessibleName(), '停止朗读')
        card.set_answer('说明','第二条回答',QRect(100,100,30,30),QRect(0,0,1280,720))
        self.assertFalse(card._speech.active)
        self.assertEqual(engine.said, ['第一条完整回答'])
        card.read_button.click()
        card.hide()
        self.assertFalse(card._speech.active)
        self.assertEqual(card.read_button.accessibleName(), '朗读')


if __name__ == '__main__': unittest.main()
