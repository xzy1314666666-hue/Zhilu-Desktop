"""指路只使用用户在设置中启用的模型服务。"""

from dataclasses import asdict, dataclass, field
import json
import re
from threading import RLock

from . import windows_credentials

ARK_BASE_URL = 'https://ark.cn-beijing.volces.com/api/v3'
ARK_MODEL = 'doubao-seed-2-1-pro-260915'
ARK_VOICE_MODEL = 'doubao-seed-2-1-lite-260915'
profile_change = RLock()


@dataclass(frozen=True)
class Preset:
    name: str
    protocol: str
    base_url: str
    model: str
    voice_model: str
    key_page_url: str


PRESETS = {
    'ark': Preset('方舟（豆包）', 'ark-chat', ARK_BASE_URL, ARK_MODEL, ARK_VOICE_MODEL,
                  'https://ark.volcengine.com/region:cn-beijing/apikey'),
    'openai': Preset('OpenAI', 'openai-chat', 'https://api.openai.com/v1',
                     'gpt-5.4-mini', 'gpt-transcribe', 'https://platform.openai.com/api-keys'),
    'qwen': Preset('阿里云百炼（通义千问）', 'qwen-chat', 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                   'qwen3-vl-plus', 'qwen3-asr-flash',
                   'https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key'),
}


@dataclass(frozen=True)
class ModelProfile:
    provider: str
    model: str
    api_key: str = field(repr=False)
    workspace: str = ''
    vision: bool = False
    voice: bool = False

    def __post_init__(self):
        if (self.provider not in PRESETS or not re.fullmatch(r'[\w./:-]{1,200}', self.model)
                or not re.fullmatch(r'[!-~]{1,2000}', self.api_key)
                or type(self.vision) is not bool or type(self.voice) is not bool):
            raise ValueError('请核对 API Key 和模型 ID，避免空格和换行。')
        if self.workspace and (self.provider != 'qwen'
                               or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', self.workspace)):
            raise ValueError('请填写百炼北京地域的业务空间 ID。')

    @property
    def preset(self):
        return PRESETS[self.provider]

    @property
    def base_url(self):
        if self.workspace:
            return f'https://{self.workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'
        return self.preset.base_url

    def client_settings(self, *, model=None, allow_images=None):
        return {'protocol': self.preset.protocol, 'base_url': self.base_url, 'api_key': self.api_key,
                'model': model or self.model, 'allow_images': self.vision if allow_images is None else allow_images}


def active_profile():
    with profile_change:
        try:
            data = windows_credentials.read()
            return ModelProfile(**json.loads(data)) if data is not None else None
        except (OSError, ValueError, TypeError):
            return None


def save_profile(profile):
    windows_credentials.write(json.dumps(asdict(profile), ensure_ascii=False).encode('utf-8'))


def remove_profile():
    windows_credentials.delete()


def product_settings():
    profile = active_profile()
    if profile is None:
        return {'protocol': 'ark-chat', 'api_key': None, 'allow_images': False}
    return profile.client_settings()


def follow_settings():
    """自动复查沿用已验证的视觉模型。"""
    return product_settings()
