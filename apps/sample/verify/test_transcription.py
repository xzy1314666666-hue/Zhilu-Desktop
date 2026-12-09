"""短句转写接口检查；内存合成音频与假网络，不录音、不播放、不上传。"""
import base64
import io
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import wave
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'sidecar/src'))
from zhilu.llm import LLMError
from zhilu.llm import transcription as T
from zhilu.llm import product_config as C


def wav_bytes(seconds=1, channels=1):
    buffer = io.BytesIO()
    with wave.open(buffer,'wb') as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\x00\x00' * int(16000 * seconds) * channels)
    return buffer.getvalue()


class TranscriptionTest(unittest.TestCase):
    def setUp(self):
        profile = C.ModelProfile('ark', 'vision-model', 'test-key', vision=True, voice=True)
        stored_profile = patch.object(T, 'active_profile', return_value=profile)
        stored_profile.start()
        self.addCleanup(stored_profile.stop)

    def test_audio_payload_uses_memory_and_does_not_answer_or_execute(self):
        audio = wav_bytes()
        client = Mock()
        client.complete.return_value = SimpleNamespace(text='教我打开记事本。')
        with patch.object(T,'ModelClient',return_value=client):
            self.assertEqual(T.transcribe_wav(audio), '教我打开记事本。')
        options = client.complete.call_args.kwargs
        content = options['extra_body']['messages'][0]['content']
        self.assertEqual(base64.b64decode(content[0]['input_audio']['data']), audio)
        self.assertNotIn('images', options)
        self.assertIn('不回答或执行', content[1]['text'])

    def test_invalid_oversized_and_stereo_audio_never_call_model(self):
        for audio in (b'', b'bad', b'x' * (T.MAX_AUDIO_BYTES+1), wav_bytes(31), wav_bytes(channels=2)):
            with patch.object(T,'ModelClient') as factory, self.assertRaises(LLMError):
                T.transcribe_wav(audio)
            factory.assert_not_called()

    def test_cancel_before_upload_never_creates_client(self):
        with patch.object(T,'ModelClient') as factory, self.assertRaises(LLMError) as caught:
            T.transcribe_wav(wav_bytes(),cancelled=lambda:True)
        self.assertEqual(caught.exception.code,'llm_cancelled')
        factory.assert_not_called()

    def test_cancel_during_request_drops_transcription(self):
        cancelled = [False]
        client = Mock()
        def complete(*args,**kwargs):
            cancelled[0] = True
            return SimpleNamespace(text='迟到的转写')
        client.complete.side_effect=complete
        with patch.object(T,'ModelClient',return_value=client), self.assertRaises(LLMError) as caught:
            T.transcribe_wav(wav_bytes(),cancelled=lambda:cancelled[0])
        self.assertEqual(caught.exception.code,'llm_cancelled')

    def test_unverified_voice_never_uploads(self):
        profile = C.ModelProfile('openai', 'gpt-5.4-mini', 'test-key', vision=True)
        with patch.object(T, 'active_profile', return_value=profile), patch.object(T.httpx, 'post') as post:
            with self.assertRaises(LLMError):
                T.transcribe_wav(wav_bytes())
        post.assert_not_called()

    def test_openai_and_qwen_use_their_dedicated_voice_requests(self):
        audio = wav_bytes()
        for provider in ('openai', 'qwen'):
            preset = C.PRESETS[provider]
            profile = C.ModelProfile(provider, preset.model, 'test-key', voice=True)
            body = {'text': '你好'} if provider == 'openai' else {'choices': [{'message': {'content': '你好'}}]}
            response = SimpleNamespace(status_code=200, json=lambda: body)
            with self.subTest(provider=provider), patch.object(
                    T, 'active_profile', return_value=profile), patch.object(T.httpx, 'post', return_value=response) as post:
                self.assertEqual(T.transcribe_wav(audio), '你好')
                kwargs = post.call_args.kwargs
                self.assertEqual(kwargs['headers']['Authorization'], 'Bearer test-key')
                if provider == 'openai':
                    self.assertEqual(post.call_args.args[0], preset.base_url + '/audio/transcriptions')
                    self.assertEqual(kwargs['files']['file'][1], audio)
                    self.assertEqual(kwargs['data']['model'], preset.voice_model)
                else:
                    self.assertEqual(post.call_args.args[0], preset.base_url + '/chat/completions')
                    message = kwargs['json']['messages'][0]['content'][0]
                    self.assertEqual(base64.b64decode(message['input_audio']['data'].split(',')[1]), audio)
                    self.assertEqual(kwargs['json']['model'], preset.voice_model)

    def test_unopened_model_error_does_not_expose_upstream_details(self):
        import httpx
        from zhilu.llm import client as network
        response = httpx.Response(404,json={'error':{'code':'ModelNotOpen','message':'上游账号与请求细节'}})
        client = network.ModelClient(protocol='ark-chat',api_key='test-key',max_retries=1)
        with patch.object(network.httpx,'post',return_value=response), self.assertRaises(LLMError) as caught:
            client.complete('离线问题')
        self.assertEqual(caught.exception.code,'ark_model_not_open')
        self.assertNotIn('上游账号',str(caught.exception))


if __name__=='__main__': unittest.main()
