"""产品模型配置与 Ark 原生协议的离线检查；全部凭据与 HTTP 均为假数据。"""
import base64
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'sidecar' / 'src'))

from zhilu.llm import LLMError, ModelClient, product_settings
from zhilu.llm import client as network
from zhilu.llm import product_config


class ProductSettingsTest(unittest.TestCase):
    def test_missing_profile_ignores_legacy_and_global_credentials(self):
        env = {'ZHILU_API_KEY': 'wrong-key', 'ARK_API_KEY': 'wrong-ark-key',
               'ANTHROPIC_API_KEY': 'wrong-anthropic-key', 'ZHILU_BASE_URL': 'https://wrong.invalid'}
        with patch.dict(os.environ, env, clear=True), patch.object(
                product_config.windows_credentials, 'read', return_value=None):
            with self.assertRaises(LLMError) as caught:
                ModelClient(**product_settings())
        self.assertEqual(caught.exception.code, 'no_credentials')
        self.assertIn('模型服务', str(caught.exception))

    def test_round_trip_and_follow_for_all_presets(self):
        store = product_config.windows_credentials
        for provider, preset in product_config.PRESETS.items():
            profile = product_config.ModelProfile(provider, preset.model, 'fixture-key', vision=True)
            self.assertNotIn('fixture-key', repr(profile))
            with patch.object(store, 'write') as write, patch.object(store, 'read') as read:
                product_config.save_profile(profile)
                read.return_value = write.call_args.args[0]
                self.assertEqual(product_config.active_profile(), profile)
                self.assertEqual(product_config.follow_settings(), product_settings())
                self.assertEqual(product_settings()['base_url'], preset.base_url)
                self.assertEqual(product_settings()['api_key'], 'fixture-key')

    def test_qwen_workspace_is_constrained_to_the_official_domain(self):
        profile = product_config.ModelProfile('qwen', 'qwen3-vl-plus', 'test-key', 'workspace-4')
        self.assertEqual(profile.base_url, 'https://workspace-4.cn-beijing.maas.aliyuncs.com/compatible-mode/v1')
        for invalid in ('x.invalid/', 'x@elsewhere', 'x.invalid', '..', 'x:443'):
            with self.assertRaises(ValueError):
                product_config.ModelProfile('qwen', 'qwen3-vl-plus', 'test-key', invalid)

    def test_corrupt_configuration_fails_closed(self):
        with patch.object(product_config.windows_credentials, 'read', return_value=b'{"provider":"wrong"}'):
            self.assertIsNone(product_config.active_profile())
            self.assertIsNone(product_settings()['api_key'])


class ArkClientTest(unittest.TestCase):
    def make_client(self, **kwargs):
        return ModelClient(protocol='ark-chat', api_key='fake-ark-key', **kwargs)

    def response(self, text='模型正文', finish='stop', **message):
        return SimpleNamespace(status_code=200, json=lambda: {
            'model': 'returned-model',
            'choices': [{'message': {'content': text, **message}, 'finish_reason': finish}],
            'usage': {'prompt_tokens': 23, 'completion_tokens': 7}})

    def test_image_request_uses_native_chat_and_normalizes_result(self):
        client = self.make_client()
        response = self.response()
        with patch.object(network.httpx, 'post', return_value=response) as post:
            result = client.complete('找按钮', images=[Image.new('RGB', (3, 2))],
                                     system='只回答 JSON', extra_text='补充约束')
        self.assertEqual(post.call_args.args[0],
                         'https://ark.cn-beijing.volces.com/api/v3/chat/completions')
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs['headers'], {'content-type': 'application/json',
                                            'authorization': 'Bearer fake-ark-key'})
        body = kwargs['json']
        self.assertEqual(body['model'], 'doubao-seed-2-1-pro-260915')
        self.assertEqual(body['thinking'], {'type': 'disabled'})
        self.assertNotIn('system', body)
        self.assertEqual(body['messages'][0], {'role': 'system', 'content': '只回答 JSON'})
        content = body['messages'][1]['content']
        self.assertEqual(content[0]['type'], 'image_url')
        prefix, encoded = content[0]['image_url']['url'].split(',', 1)
        self.assertEqual(prefix, 'data:image/png;base64')
        self.assertTrue(base64.b64decode(encoded).startswith(b'\x89PNG'))
        self.assertEqual(content[1:], [{'type': 'text', 'text': '找按钮'},
                                       {'type': 'text', 'text': '补充约束'}])
        self.assertEqual((result.text, result.model, result.stop_reason),
                         ('模型正文', 'returned-model', 'end_turn'))
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (23, 7))
        self.assertEqual(client.total_usage, result.usage)
        self.assertIn('choices', result.raw)

    def test_labels_are_adjacent_to_their_images(self):
        client = self.make_client()
        before, after = Image.new('RGB', (3, 2), 'red'), Image.new('RGB', (3, 2), 'blue')
        with patch.object(network.httpx, 'post', return_value=self.response()) as post:
            client.complete('以当前图判断', images=[before, after], image_labels=['之前', '当前'])
        content = post.call_args.kwargs['json']['messages'][0]['content']
        self.assertEqual([item['type'] for item in content],
                         ['text', 'image_url', 'text', 'image_url', 'text'])
        self.assertEqual([item['text'] for item in content[::2]], ['之前', '当前', '以当前图判断'])

    def test_ark_never_uses_global_anthropic_token_or_host(self):
        with patch.dict(os.environ, {'ANTHROPIC_AUTH_TOKEN': 'wrong-token',
                                     'ANTHROPIC_API_KEY': 'wrong-key',
                                     'ANTHROPIC_BASE_URL': 'https://wrong.invalid',
                                     'ANTHROPIC_MODEL': 'wrong-model'}, clear=True):
            with self.assertRaises(LLMError) as caught:
                ModelClient(protocol='ark-chat', auth_token='also-wrong')
            client = self.make_client()
        self.assertEqual(caught.exception.code, 'no_credentials')
        self.assertEqual(client.model, 'doubao-seed-2-1-pro-260915')
        self.assertNotIn('x-api-key', client._headers)

    def test_length_and_safety_finish_reasons(self):
        for finish, text, expected in [('length', '部分回答', 'max_tokens'),
                                        ('length', '', 'llm_truncated'),
                                        ('content_filter', '', 'llm_refusal')]:
            with self.subTest(finish=finish, text=text), patch.object(
                    network.httpx, 'post', return_value=self.response(text, finish)):
                client = self.make_client()
                if text:
                    self.assertEqual(client.complete('测试').stop_reason, expected)
                else:
                    with self.assertRaises(LLMError) as caught:
                        client.complete('测试')
                    self.assertEqual(caught.exception.code, expected)

    def test_text_block_response_and_reasoning_are_normalized(self):
        with patch.object(network.httpx, 'post', return_value=self.response(
                [{'type': 'text', 'text': '第一段'}, {'type': 'text', 'text': '第二段'}],
                reasoning_content='推理内容')):
            result = self.make_client().complete('测试')
        self.assertEqual(result.text, '第一段\n第二段')
        self.assertEqual(result.thinking, '推理内容')

    def test_http_retry_and_pause_keep_existing_control(self):
        client = self.make_client(max_retries=2)
        cancelled = [False]
        client._cancel_check = lambda: cancelled[0]
        def fail_once(*args, **kwargs):
            cancelled[0] = True
            return SimpleNamespace(status_code=503, text='offline failure')
        with patch.object(network.httpx, 'post', side_effect=fail_once) as post, patch.object(
                network.time, 'sleep'):
            with self.assertRaises(LLMError) as caught:
                client.complete('测试')
        self.assertEqual(caught.exception.code, 'llm_cancelled')
        self.assertEqual(post.call_count, 1)

    def test_http_error_classification_is_preserved(self):
        for status, code, retryable in [(400, 'llm_http_4xx', False),
                                         (429, 'llm_rate_limited', True),
                                         (503, 'llm_http_5xx', True)]:
            with self.subTest(status=status), patch.object(network.httpx, 'post', return_value=
                    SimpleNamespace(status_code=status, text='offline failure')) as post, patch.object(
                    network.time, 'sleep'):
                with self.assertRaises(LLMError) as caught:
                    self.make_client(max_retries=2).complete('测试')
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.retryable, retryable)
            self.assertEqual(post.call_count, 2 if retryable else 1)

    def test_ark_access_denied_uses_fixed_message_without_response_details(self):
        response = SimpleNamespace(status_code=403, text='private-response-marker',
                                   json=lambda: {'error': {'code': 'AccessDenied',
                                                          'message': 'private-response-marker'}})
        with patch.object(network.httpx, 'post', return_value=response) as post:
            with self.assertRaises(LLMError) as caught:
                self.make_client(max_retries=2).complete('测试')
        self.assertEqual(caught.exception.code, 'ark_access_denied')
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn('private-response-marker', str(caught.exception))
        self.assertIn('当前 Ark 凭据无权访问所选模型', str(caught.exception))
        self.assertEqual(post.call_count, 1)

    def test_timeout_retry_and_transport_errors_are_preserved(self):
        with patch.object(network.httpx, 'post', side_effect=[
                network.httpx.ReadTimeout('offline timeout'), self.response()]) as post, patch.object(
                network.time, 'sleep'):
            result = self.make_client(timeout_s=7, max_retries=2).complete('测试')
        self.assertEqual(result.attempts, 2)
        self.assertEqual(post.call_args.kwargs['timeout'], 7)
        for error, code in [(network.httpx.ReadTimeout('offline timeout'), 'llm_timeout'),
                             (network.httpx.ConnectError('offline failure'), 'llm_transport')]:
            with self.subTest(code=code), patch.object(network.httpx, 'post', side_effect=error):
                with self.assertRaises(LLMError) as caught:
                    self.make_client(max_retries=1).complete('测试')
            self.assertEqual(caught.exception.code, code)
            self.assertTrue(caught.exception.retryable)

    def test_openai_and_qwen_use_their_own_chat_payloads(self):
        for provider in ('openai', 'qwen'):
            with self.subTest(provider=provider), patch.object(
                    network.httpx, 'post', return_value=self.response()) as post:
                preset = product_config.PRESETS[provider]
                profile = product_config.ModelProfile(provider, preset.model, 'fixture-key', vision=True)
                result = ModelClient(**profile.client_settings()).complete(
                    '找按钮', images=[Image.new('RGB', (3, 2))], system='回答 JSON')
                self.assertEqual(result.text, '模型正文')
                self.assertEqual(post.call_args.args[0], preset.base_url + '/chat/completions')
                kwargs = post.call_args.kwargs
                self.assertEqual(kwargs['headers']['authorization'], 'Bearer fixture-key')
                payload = kwargs['json']
                self.assertEqual(payload['messages'][1]['content'][0]['type'], 'image_url')
                self.assertNotIn('thinking', payload)
                self.assertIn('max_completion_tokens' if provider == 'openai' else 'max_tokens', payload)
                if provider == 'openai':
                    self.assertNotIn('temperature', payload)
                    self.assertIs(payload['store'], False)

    def test_text_only_profile_blocks_images_before_network(self):
        profile = product_config.ModelProfile('openai', 'gpt-5.4-mini', 'fixture-key')
        with patch.object(network.httpx, 'post') as post, self.assertRaises(LLMError) as caught:
            ModelClient(**profile.client_settings()).complete('找按钮', images=[Image.new('RGB', (3, 2))])
        self.assertEqual(caught.exception.code, 'vision_unavailable')
        post.assert_not_called()

    def test_upstream_echo_of_key_is_not_exposed(self):
        bad = SimpleNamespace(status_code=401, text='echo: fake-ark-key')
        with patch.object(network.httpx, 'post', return_value=bad), self.assertRaises(LLMError) as caught:
            self.make_client().complete('测试')
        self.assertNotIn('fake-ark-key', str(caught.exception))

    def test_explicit_anthropic_client_keeps_messages_protocol(self):
        client = ModelClient(base_url='https://offline.invalid', model='offline-model',
                             auth_token='offline-token', api_key='offline-key')
        response = SimpleNamespace(status_code=200, json=lambda: {
            'content': [{'type': 'text', 'text': '回答'}], 'stop_reason': 'end_turn'})
        with patch.object(network.httpx, 'post', return_value=response) as post:
            self.assertEqual(client.complete('测试').text, '回答')
        self.assertEqual(post.call_args.args[0], 'https://offline.invalid/v1/messages')
        self.assertEqual(post.call_args.kwargs['headers']['x-api-key'], 'offline-key')


if __name__ == '__main__':
    unittest.main()
