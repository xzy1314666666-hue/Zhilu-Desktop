"""用户主动触发的本地朗读；不录音、不联网、不保存语音文件。"""
from PyQt6.QtCore import QObject, QLocale, pyqtSignal


def local_engine(parent):
    from PyQt6.QtTextToSpeech import QTextToSpeech
    available = QTextToSpeech.availableEngines()
    for name in ('winrt', 'sapi'):
        if name not in available:
            continue
        engine = QTextToSpeech(name, parent)
        if engine.state() == QTextToSpeech.State.Error:
            engine.deleteLater()
            continue
        chinese = [locale for locale in engine.availableLocales()
                   if locale.language() == QLocale.Language.Chinese]
        if chinese:
            engine.setLocale(chinese[0])
        return engine
    raise RuntimeError('没有可用的本地语音引擎')


class ReadAloud(QObject):
    changed = pyqtSignal(bool, str)

    def __init__(self, parent=None, factory=None):
        super().__init__(parent)
        self._factory = factory or local_engine
        self._engine = None
        self.active = False

    def toggle(self, text):
        if self.active:
            self.stop()
            return
        if not text.strip():
            return
        try:
            if self._engine is None:
                self._engine = self._factory(self)
                self._engine.stateChanged.connect(self._state_changed)
                self._engine.errorOccurred.connect(self._error)
            from PyQt6.QtTextToSpeech import QTextToSpeech
            if self._engine.state() == QTextToSpeech.State.Error:
                self._error()
                return
            self.active = True
            self.changed.emit(True, '')
            self._engine.say(text)
        except Exception:
            self._error()

    def stop(self):
        if self._engine is not None:
            from PyQt6.QtTextToSpeech import QTextToSpeech
            try:
                self._engine.stop(QTextToSpeech.BoundaryHint.Immediate)
            except Exception:
                self._error()
                return
        self.active = False
        self.changed.emit(False, '')

    def _state_changed(self, state):
        from PyQt6.QtTextToSpeech import QTextToSpeech
        if state == QTextToSpeech.State.Ready:
            self.active = False
            self.changed.emit(False, '')
        elif state == QTextToSpeech.State.Error:
            self._error()

    def _error(self, *args):
        engine, self._engine = self._engine, None
        if engine is not None:
            try:
                engine.stateChanged.disconnect(self._state_changed)
                engine.errorOccurred.disconnect(self._error)
                engine.stop()
                engine.deleteLater()
            except Exception:
                pass
        self.active = False
        self.changed.emit(False, '本机朗读暂不可用，请检查 Windows 语音与音频设置。')
