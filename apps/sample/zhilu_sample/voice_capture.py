"""点击后才启动的短句录音；内存缓冲、静音停句与取消，不保存文件。"""
import io
import math
import struct
import time
import wave

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

MAX_SECONDS = 30
WAIT_FOR_SPEECH_SECONDS = 5
SILENCE_SECONDS = 1.2


class UtteranceBuffer:
    """按固定20毫秒窗口判断音量，结果不依赖设备回调的分包大小。"""
    def __init__(self, rate, channels, sample_format):
        formats = {'Int16': ('h', 2, 32768), 'Int32': ('i', 4, 2147483648),
                   'UInt8': ('B', 1, 128), 'Float': ('f', 4, 1)}
        if not 16000 <= rate <= 48000 or not 1 <= channels <= 8 or sample_format not in formats:
            raise ValueError('麦克风音频格式暂不支持')
        self.rate, self.channels, self.kind = rate, channels, sample_format
        self.code, self.width, self.scale = formats[sample_format]
        self.window_frames = max(1, rate // 50)
        self.window_bytes = self.window_frames * channels * self.width
        self.pending = bytearray()
        self.pcm = bytearray()
        self.frames = self.voice_frames = 0
        self.first_voice = self.last_voice = None
        self.done = False

    def feed(self, data):
        if self.done:
            return True
        remaining = max(0, (self.rate * MAX_SECONDS - self.frames) * self.channels * self.width - len(self.pending))
        self.pending.extend(data[:remaining])
        offset = 0
        while len(self.pending) - offset >= self.window_bytes and not self.done:
            block = bytes(self.pending[offset:offset + self.window_bytes])
            offset += self.window_bytes
            self._process(block)
        del self.pending[:offset]
        return self.done

    def _process(self, block):
        samples = [value[0] for value in struct.iter_unpack('<' + self.code, block)]
        mono = []
        for offset in range(0, len(samples), self.channels):
            values = samples[offset:offset + self.channels]
            value = sum((x - 128 if self.kind == 'UInt8' else x) / self.scale
                        if math.isfinite(x) else 0 for x in values) / self.channels
            mono.append(round(max(-1, min(1, value)) * 32767))
        if not mono:
            return
        before = self.frames
        self.frames += len(mono)
        self.pcm.extend(struct.pack('<' + 'h' * len(mono), *mono))
        rms = math.sqrt(sum(value * value for value in mono) / len(mono))
        if rms >= 450:
            self.voice_frames += len(mono)
            if self.first_voice is None:
                self.first_voice = before
            self.last_voice = self.frames
        enough = self.voice_frames >= self.rate * .12
        self.done = (self.frames >= self.rate * MAX_SECONDS or
                     (not enough and self.frames >= self.rate * WAIT_FOR_SPEECH_SECONDS) or
                     (enough and self.frames - self.last_voice >= self.rate * SILENCE_SECONDS))

    def wav(self):
        # 手动结束时纳入尚不足20毫秒但完整的采样帧。
        frame_bytes = self.channels * self.width
        count = len(self.pending) // frame_bytes * frame_bytes
        if count and not self.done:
            self._process(bytes(self.pending[:count]))
            self.pending.clear()
        if self.voice_frames < self.rate * .12:
            return b''
        start = max(0, self.first_voice - round(self.rate * .2))
        end = min(self.frames, self.last_voice + round(self.rate * .3))
        output = io.BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(self.rate)
            audio.writeframes(self.pcm[start * 2:end * 2])
        return output.getvalue()


def microphone_source(parent):
    # 只在用户明确开始录音后才枚举设备和创建音频源。
    from PyQt6.QtMultimedia import QAudioSource, QMediaDevices
    device = QMediaDevices.defaultAudioInput()
    if device.isNull():
        raise RuntimeError('没有麦克风')
    fmt = device.preferredFormat()
    buffer = UtteranceBuffer(fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat().name)
    return QAudioSource(device, fmt, parent), buffer


class SentenceRecorder(QObject):
    finished = pyqtSignal(bytes)
    failed = pyqtSignal(str)
    changed = pyqtSignal(bool)

    def __init__(self, parent=None, factory=None):
        super().__init__(parent)
        self._factory = factory or microphone_source
        self._source = self._stream = self._buffer = None
        self.active = False
        self._starting = False
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._check_timeout)

    def start(self):
        if self.active:
            return
        try:
            self._starting = True
            self._source, self._buffer = self._factory(self)
            self.active = True
            self._started = time.monotonic()
            self._source.stateChanged.connect(self._audio_state)
            self._stream = self._source.start()
            if self._stream is None or self._source.error().value:
                raise RuntimeError('麦克风无法启动')
            self._stream.readyRead.connect(self._read)
            self._timer.start()
            self.changed.emit(True)
        except Exception:
            self.cancel()
            self.failed.emit('无法开始录音，请检查麦克风及 Windows 麦克风权限。')
        finally:
            self._starting = False

    def _read(self):
        if self.active and self._stream is not None:
            if self._buffer.feed(bytes(self._stream.readAll())):
                self.finish()

    def _check_timeout(self):
        if not self.active:
            return
        elapsed = time.monotonic() - self._started
        if elapsed >= MAX_SECONDS or (elapsed >= WAIT_FOR_SPEECH_SECONDS and not self._buffer.voice_frames):
            self.finish()

    def _audio_state(self, state):
        if self.active and not self._starting and self._source is not None and self._source.error().value:
            self.cancel()
            self.failed.emit('录音中断，请检查麦克风后重试。')

    def finish(self):
        if not self.active:
            return
        try:
            if self._stream is not None:
                self._buffer.feed(bytes(self._stream.readAll()))
            audio = self._buffer.wav()
        except Exception:
            self.cancel()
            self.failed.emit('这次录音没有成功，请重试。')
            return
        self.cancel()
        if audio:
            self.finished.emit(audio)
        else:
            self.failed.emit('没有听清你说的话，请靠近麦克风再试。')

    def cancel(self):
        self.active = False
        self._timer.stop()
        source, self._source = self._source, None
        self._stream = self._buffer = None
        if source is not None:
            try:
                source.stateChanged.disconnect(self._audio_state)
                source.stop()
                source.deleteLater()
            except Exception:
                pass
        self.changed.emit(False)
