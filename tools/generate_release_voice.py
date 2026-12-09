"""用 eSpeak NG 1.52.0 生成用于联机测试的合成语音。"""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave

import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('espeak', type=Path, help='eSpeak NG 可执行文件路径')
    args = parser.parse_args()
    espeak = args.espeak.resolve()
    with TemporaryDirectory() as directory:
        original = Path(directory) / 'sample.wav'
        subprocess.run([str(espeak), f'--path={espeak.parent}', '-v', 'en-us', '-s', '135',
                        '-w', str(original), 'Hello world.'], cwd=espeak.parent, check=True)
        with wave.open(str(original), 'rb') as source:
            if (source.getnchannels(), source.getsampwidth()) != (1, 2):
                raise ValueError('合成语音应为单声道 16 位 PCM')
            rate = source.getframerate()
            signal = np.frombuffer(source.readframes(source.getnframes()), dtype='<i2')
        output = np.interp(np.arange(0, len(signal), rate / 16000),
                           np.arange(len(signal)), signal).astype('<i2')

    path = Path(__file__).resolve().parents[1] / 'apps/sample/zhilu_sample/assets/model-service-check.wav'
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        wav.writeframes(output.tobytes())


if __name__ == '__main__':
    main()
