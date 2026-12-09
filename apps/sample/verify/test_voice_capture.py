"""合成采样验证停句和取消，不访问真实麦克风，不联网、不播放。"""
import io
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import unittest
import wave
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication
from zhilu_sample.voice_capture import SentenceRecorder, UtteranceBuffer


def pcm(seconds, value=0):
    return struct.pack('<h',value) * round(seconds * 16000)


class Stream(QObject):
    readyRead = pyqtSignal()
    def __init__(self):
        super().__init__()
        self.data=b''
    def readAll(self):
        data,self.data=self.data,b''
        return data


class Source(QObject):
    stateChanged = pyqtSignal(object)
    def __init__(self):
        super().__init__()
        self.stream=Stream()
        self.stop=Mock()
    def start(self): return self.stream
    def error(self): return SimpleNamespace(value=0)


class VoiceCaptureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def test_voice_then_silence_stops_and_trims_silence(self):
        buffer=UtteranceBuffer(16000,1,'Int16')
        self.assertFalse(buffer.feed(pcm(.4)))
        self.assertFalse(buffer.feed(pcm(.5,2000)))
        self.assertTrue(buffer.feed(pcm(1.3)))
        with wave.open(io.BytesIO(buffer.wav()),'rb') as audio:
            self.assertEqual(audio.getnchannels(),1)
            self.assertLess(audio.getnframes()/audio.getframerate(),1.1)

    def test_packet_boundaries_do_not_change_result(self):
        data=pcm(.2)+pcm(.3,2000)+pcm(1.4)
        whole=UtteranceBuffer(16000,1,'Int16')
        whole.feed(data)
        chunked=UtteranceBuffer(16000,1,'Int16')
        for index in range(0,len(data),157):chunked.feed(data[index:index+157])
        self.assertEqual(whole.wav(),chunked.wav())

    def test_silence_never_produces_audio_for_upload(self):
        buffer=UtteranceBuffer(16000,1,'Int16')
        self.assertTrue(buffer.feed(pcm(5)))
        self.assertEqual(buffer.wav(),b'')

    def test_long_speech_has_hard_limit(self):
        buffer=UtteranceBuffer(16000,1,'Int16')
        self.assertTrue(buffer.feed(pcm(31,2000)))
        self.assertEqual(buffer.frames,16000*30)

    def test_stereo_float_is_converted_to_mono_pcm(self):
        buffer=UtteranceBuffer(48000,2,'Float')
        buffer.feed(struct.pack('<ff',.1,.1)*9600)
        with wave.open(io.BytesIO(buffer.wav()),'rb') as audio:
            self.assertEqual((audio.getnchannels(),audio.getsampwidth()),(1,2))
            self.assertGreater(struct.unpack('<h',audio.readframes(1))[0],3000)

    def test_idle_never_opens_device_and_cancel_emits_no_audio(self):
        source=Source()
        factory=Mock(return_value=(source,UtteranceBuffer(16000,1,'Int16')))
        recorder=SentenceRecorder(factory=factory)
        events=[]
        recorder.finished.connect(events.append)
        factory.assert_not_called()
        recorder.start()
        source.stream.data=pcm(.3,2000)
        source.stream.readyRead.emit()
        recorder.cancel()
        self.assertFalse(recorder.active)
        self.assertEqual(events,[])
        source.stop.assert_called_once()

    def test_manual_finish_stops_source_before_delivering_audio(self):
        source=Source()
        recorder=SentenceRecorder(factory=lambda parent:(source,UtteranceBuffer(16000,1,'Int16')))
        events=[]
        recorder.finished.connect(lambda audio:events.append((recorder.active,source.stop.called,audio)))
        recorder.start()
        source.stream.data=pcm(.3,2000)
        recorder.finish()
        self.assertEqual(events[0][:2],(False,True))
        self.assertTrue(events[0][2].startswith(b'RIFF'))


if __name__=='__main__':unittest.main()
