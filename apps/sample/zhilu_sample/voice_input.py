"""说一句：录音、异步转写、取消。只交出文字，不发送问题或操作桌面。"""
import threading
from PyQt6.QtCore import QObject, pyqtSignal
from .voice_capture import SentenceRecorder


def transcribe(audio, cancelled):
    from . import _paths
    from zhilu.llm.transcription import transcribe_wav
    return transcribe_wav(audio, cancelled=cancelled)


def background(work):
    threading.Thread(target=work, name='zhilu-transcription', daemon=True).start()


class VoiceInput(QObject):
    changed = pyqtSignal(str, str)
    transcript = pyqtSignal(str)
    _finished = pyqtSignal(int, str, str)

    def __init__(self, parent=None, recorder=None, transcriber=None, dispatch=None):
        super().__init__(parent)
        self.state = 'idle'
        self._epoch = 0
        self._cancelled = threading.Event()
        self._recorder = recorder or SentenceRecorder(self)
        self._transcribe = transcriber or transcribe
        self._dispatch = dispatch or background
        self._recorder.changed.connect(self._recording_changed)
        self._recorder.finished.connect(self._audio_ready)
        self._recorder.failed.connect(self._recording_failed)
        self._finished.connect(self._complete)

    def _set_state(self, state, message=''):
        self.state = state
        self.changed.emit(state, message)

    def toggle(self):
        if self.state == 'recording':
            self._recorder.finish()
        elif self.state == 'idle':
            self._epoch += 1
            self._cancelled = threading.Event()
            self._recorder.start()

    def cancel(self):
        self._epoch += 1
        self._cancelled.set()
        self._recorder.cancel()
        self._set_state('idle')

    def _recording_changed(self, active):
        if active:
            self._set_state('recording')

    def _recording_failed(self, message):
        self._set_state('idle', message)

    def _audio_ready(self, audio):
        if self.state != 'recording':
            return
        self._set_state('transcribing')
        epoch, event = self._epoch, self._cancelled
        transcriber, emit = self._transcribe, self._finished.emit
        def work():
            if event.is_set():
                return
            text, error = '', ''
            try:
                text = transcriber(audio, cancelled=event.is_set).strip()
                if not text:
                    error = '没有识别到文字，请再说一句。'
            except Exception as exc:
                code = getattr(exc, 'code', '')
                error = {
                    'ark_model_not_open': '语音模型尚未开通，请开通后重试。',
                    'no_credentials': '语音服务尚未配置，请先完成配置。',
                    'llm_timeout': '语音转写超时了，请重试。',
                }.get(code, '这次语音转写没有成功，请重试或改用文字。')
            if not event.is_set():
                try:
                    emit(epoch, text, error)
                except RuntimeError:
                    pass  # 窗口已销毁，不把迟到结果交回界面。
        self._dispatch(work)

    def _complete(self, epoch, text, error):
        if epoch != self._epoch or self.state != 'transcribing':
            return
        self._set_state('idle', error)
        if text and not error:
            self.transcript.emit(text)
