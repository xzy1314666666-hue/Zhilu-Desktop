"""模型通信客户端：从显式参数或环境变量读取配置，处理图片编码、响应与重试。
不把历史机器的网关、模型名称或试验结论作为当前配置。"""

from __future__ import annotations

import base64
import io
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from PIL import Image

from .product_config import ARK_BASE_URL, ARK_MODEL

class _Unset:
    """哨兵：区分"没传参"与"显式传 None"。

    调用方传 thinking=None 表示"不要往请求里加 thinking 字段、完全用网关默认"，
    这与"用项目默认设置"是两回事，必须能分开表达。
    """

    def __repr__(self) -> str:  # pragma: no cover - 仅用于调试打印
        return "<未指定>"


UNSET = _Unset()

DEFAULT_TIMEOUT_S = 120.0
# 必须给足。实测（2026-09-16）：同一张图、同样的提示词，模型在 thinking 块上
# 花的 token 从 700 到 2000+ 不等。设成 2048 会偶发地把额度全用光、正文为空，
# 表现为"HTTP 200 但回答为空"，极易误判成网关故障。设大上限本身不额外花钱
# ——只有真正生成才计费——所以给到 8192 换掉这个偶发故障是划算的。
DEFAULT_MAX_TOKENS = 8192
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_BASE_S = 1.5

# 默认关闭推理块。实测（2026-09-16，同一目标"查看当前时间"各 2 次）：
#   含 thinking : 命中 2/2，平均延迟 3164ms，平均输出 508 token
#   关闭 thinking: 命中 2/2，平均延迟 1222ms，平均输出  80 token
# 延迟降到 1/2.6、输出 token 降到 1/6.4，精度没掉。1222ms 已达成本阶段定的
# p50 ≤ 1.5s 目标——这是"点球 2 秒出结果"能成立的前提。
#
# 【但要警惕】以上只有 4 个样本、且都是"任务栏时钟"这种位置最固定的简单目标。
# 关掉推理对**难样本**（自绘界面、密集菜单）的影响尚未测，可能显著掉精度。
# S1 正式评测必须把 thinking on/off 作为一个对照维度跑满 100 张图。
#
# 取值：None = 用网关默认；{"type": "disabled"} = 关闭；{"type": "enabled", ...} = 开启
DEFAULT_THINKING: dict[str, Any] | None = {"type": "disabled"}

# 设 ZHILU_THINKING=on 可临时恢复默认（含推理），用于人工对比排查。
if os.environ.get("ZHILU_THINKING", "").lower() in ("on", "1", "true", "enabled"):
    DEFAULT_THINKING = None


class LLMError(RuntimeError):
    """模型调用失败。带分类，便于上层决定是否重试。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(f"[{code}] {message}")


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.input_tokens + other.input_tokens,
                     self.output_tokens + other.output_tokens)


@dataclass
class LLMResult:
    text: str
    thinking: str
    model: str
    stop_reason: str
    usage: Usage
    latency_ms: int
    attempts: int
    raw: dict[str, Any] = field(default_factory=dict)


def fit_long_edge(size: tuple[int, int], max_edge: int | None) -> tuple[int, int]:
    """把长边缩到 max_edge 的等比尺寸；长边本来就 ≤ max_edge（或 max_edge=None）时原样返回。

    **只缩不放**：小屏截图不许被放大（放大只增字节、不增信息）。

    ★ 这是缩放公式的**唯一正本**，有两个消费者，谁都不许自己再算一遍：
      ① `_encode_image` —— 真正编码出去的那张图；
      ② `pipeline._ask`  —— 写给模型的提示词里报的尺寸（`prompts.py:70/:100/:105`
         三处会把它写进提示词，**模型会拿它做算术**）。两处各算一遍 = 两处漂移，
         正是本项目反复踩的老毛病。
    """
    w, h = int(size[0]), int(size[1])
    if max_edge is None or max(w, h) <= max_edge:
        return (w, h)
    ratio = max_edge / max(w, h)
    return (max(1, round(w * ratio)), max(1, round(h * ratio)))


def _encode_image(img: Image.Image, *, max_edge: int | None = None,
                  fmt: str = "PNG", quality: int | None = None) -> tuple[str, str]:
    """把 PIL 图像编码成 base64 和 media_type。"""
    new_size = fit_long_edge(img.size, max_edge)
    if new_size != img.size:
        img = img.resize(new_size, Image.LANCZOS)

    save_kw: dict[str, Any] = {}
    if quality is not None:
        if fmt.upper() not in ("JPEG", "JPG"):
            raise ValueError(f"quality 只对 JPEG 有意义，fmt={fmt!r}")
        save_kw["quality"] = int(quality)

    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kw)
    media = "image/png" if fmt.upper() == "PNG" else "image/jpeg"
    return base64.b64encode(buf.getvalue()).decode("ascii"), media


class ModelClient:
    """对接模型服务的聊天和视觉请求。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        auth_token: str | None = None,
        api_key: str | None = None,
        protocol: str = 'anthropic',
        allow_images: bool = True,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ):
        if protocol not in ('anthropic', 'ark-chat', 'openai-chat', 'qwen-chat'):
            raise ValueError(f'不支持的模型协议：{protocol}')
        self.protocol = protocol
        self.chat = protocol != 'anthropic'
        self.allow_images = allow_images
        if self.chat:
            # 产品凭据由 product_settings 显式注入；禁止混用全局 Anthropic 配置。
            self.base_url = (base_url or ARK_BASE_URL).rstrip('/')
            self.model = model or ARK_MODEL
            self.auth_token = None
            self.api_key = api_key
        else:
            self.base_url = (base_url or os.environ.get("ANTHROPIC_BASE_URL")
                             or "https://api.anthropic.com").rstrip("/")
            self.model = model or os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-5"
            self.auth_token = auth_token or os.environ.get("ANTHROPIC_AUTH_TOKEN")
            self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.total_usage = Usage()

        if not self.auth_token and not self.api_key:
            raise LLMError("no_credentials",
                           "请在设置 → 模型服务中连接你的 API Key。" if self.chat
                           else "既没有 ANTHROPIC_AUTH_TOKEN 也没有 ANTHROPIC_API_KEY")

        self._headers = {"content-type": "application/json"}
        if self.chat:
            self._headers['authorization'] = f'Bearer {self.api_key}'
        else:
            self._headers['anthropic-version'] = '2023-06-01'
            if self.auth_token:
                self._headers["authorization"] = f"Bearer {self.auth_token}"
            if self.api_key:
                self._headers["x-api-key"] = self.api_key

    # ── 核心调用 ────────────────────────────────────────────────────────────

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        images: list[Image.Image] | None = None,
        image_labels: list[str] | None = None,
        max_edge: int | None = None,
        fmt: str = "PNG",
        quality: int | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = 0.2,
        extra_text: str | None = None,
        thinking: dict[str, Any] | None | _Unset = UNSET,
        extra_body: dict[str, Any] | None = None,
    ) -> LLMResult:
        """发一次请求。带超时与指数退避重试。

        images 的每张图会按 max_edge 缩放（`fit_long_edge`，只缩不放）、按
        fmt/quality 编码后以 base64 传入。默认 PNG 原尺寸——**不改默认值**：
        换格式是调用方（产品）的决定，不是客户端的。
        temperature 默认 0.2——坐标类任务需要确定性。
        thinking 不传时用 DEFAULT_THINKING（本机实测为关闭）。显式传 None 表示
                 "不加该字段、用网关默认"，传 {"type": "disabled"} 表示关闭。
                 thinking 是本网关的非标准扩展；关掉后响应里的 thinking 块消失，
                 正文照常返回，已实测网关接受该参数。
        extra_body 直接合并进请求体，用于试探网关的其他非标准参数。
        """
        if images and not self.allow_images:
            raise LLMError('vision_unavailable', '当前模型未通过视觉测试，请切换到只问文字或更换模型。')
        if isinstance(thinking, _Unset):
            thinking = {'ark-chat': {'type': 'disabled'}, 'anthropic': DEFAULT_THINKING}.get(self.protocol)
        content: list[dict[str, Any]] = []
        if image_labels is not None and len(image_labels) != len(images or ()):
            raise ValueError('图像标签数量与图像数量不一致')
        for index, img in enumerate(images or []):
            if image_labels is not None:
                content.append({'type': 'text', 'text': image_labels[index]})
            b64, media = _encode_image(img, max_edge=max_edge, fmt=fmt, quality=quality)
            if self.chat:
                content.append({'type': 'image_url',
                                'image_url': {'url': f'data:{media};base64,{b64}'}})
            else:
                content.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": media, "data": b64},
                })
        content.append({"type": "text", "text": prompt})
        if extra_text:
            content.append({"type": "text", "text": extra_text})

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": max(0.0, min(1.0, temperature)),
            "messages": [{"role": "user", "content": content}],
        }
        if self.protocol == 'openai-chat':
            payload['max_completion_tokens'] = payload.pop('max_tokens')
            del payload['temperature']
            payload['store'] = False
        if system:
            if self.chat:
                payload['messages'].insert(0, {'role': 'system', 'content': system})
            else:
                payload["system"] = system
        if thinking is not None:
            payload["thinking"] = thinking
        if extra_body:
            payload.update(extra_body)

        endpoint = '/chat/completions' if self.chat else '/v1/messages'
        url = f"{self.base_url}{endpoint}"
        last_error: LLMError | None = None

        for attempt in range(1, self.max_retries + 1):
            # 在途 HTTP 不强杀；暂停后禁止网络层再启动后续重试。
            cancelled = getattr(self, '_cancel_check', None)
            if cancelled is not None and cancelled():
                raise LLMError('llm_cancelled', '请求已暂停')
            started = time.time()
            try:
                resp = httpx.post(url, headers=self._headers, json=payload,
                                  timeout=self.timeout_s)
            except httpx.TimeoutException:
                last_error = LLMError("llm_timeout",
                                      f"请求超时（{self.timeout_s}s）", retryable=True)
            except httpx.HTTPError:
                last_error = LLMError("llm_transport", "无法连接模型服务，请检查网络。", retryable=True)
            else:
                latency_ms = int((time.time() - started) * 1000)

                if resp.status_code == 200:
                    try:
                        return self._handle_success(resp.json(), latency_ms, attempt)
                    except (ValueError, TypeError, AttributeError, KeyError):
                        raise LLMError('llm_invalid_response', '模型服务返回了无法读取的响应。') from None

                if self.protocol == 'ark-chat' and resp.status_code in (403, 404):
                    try:
                        error_data = resp.json()
                    except ValueError:
                        error_data = {}
                    error = error_data.get('error') if isinstance(error_data, dict) else None
                    if isinstance(error, dict) and error.get('code') == 'ModelNotOpen':
                        raise LLMError('ark_model_not_open', '所选方舟模型尚未开通。')
                    if isinstance(error, dict) and error.get('code') == 'AccessDenied':
                        # 仅给出固定说明，避免服务端错误正文携带凭据或账号信息。
                        raise LLMError('ark_access_denied',
                                       '当前 Ark 凭据无权访问所选模型，请检查密钥、模型开通状态与访问权限。')

                # 4xx 里只有 429 值得重试；其余是请求本身的问题，重试没意义
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_error = LLMError(
                        "llm_http_5xx" if resp.status_code >= 500 else "llm_rate_limited",
                        f"HTTP {resp.status_code}，模型服务暂时无法完成请求，请检查用量或稍后重试。", retryable=True)
                else:
                    hint = {401: '请检查 API Key。', 403: '请检查模型权限和账户状态。',
                            404: '请检查模型 ID 和模型开通状态。'}.get(resp.status_code, '请检查模型服务配置。')
                    raise LLMError("llm_http_4xx", f"HTTP {resp.status_code}，{hint}")

            if attempt < self.max_retries and last_error and last_error.retryable:
                delay = DEFAULT_BACKOFF_BASE_S ** attempt + random.uniform(0, 0.4)
                time.sleep(delay)

        raise last_error or LLMError("llm_unknown", "未知失败")

    def _handle_success(self, data: dict[str, Any], latency_ms: int, attempts: int) -> LLMResult:
        """从响应里正确取出正文。

        【关键】必须遍历 content 找 type == "text"。本网关的模型会先输出
        一个 type == "thinking" 的块，直接取 content[0] 会拿到空字符串。
        """
        usage_data = data.get('usage') or {}
        stop_reason = data.get("stop_reason", "")
        blocks = data.get("content", [])
        if self.chat:
            choices = data.get('choices') or []
            choice = choices[0] if choices else {}
            message = choice.get('message') or {}
            content = message.get('content')
            blocks = ([{'type': 'text', 'text': content}] if isinstance(content, str)
                      else content if isinstance(content, list) else [])
            if message.get('reasoning_content'):
                blocks = [*blocks, {'type': 'thinking', 'thinking': message['reasoning_content']}]
            finish = choice.get('finish_reason', '')
            stop_reason = {'stop': 'end_turn', 'length': 'max_tokens',
                           'content_filter': 'refusal'}.get(finish, finish)
            if message.get('refusal'):
                stop_reason = 'refusal'
            usage_data = {'input_tokens': usage_data.get('prompt_tokens', 0),
                          'output_tokens': usage_data.get('completion_tokens', 0)}
        text_parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
        thinking_parts = [b.get("thinking", "") for b in blocks if b.get("type") == "thinking"]
        text = "\n".join(p for p in text_parts if p).strip()
        thinking = "\n".join(p for p in thinking_parts if p).strip()

        # 安全拒答是静默失败：HTTP 200 但模型拒绝回答。不显式处理的话，
        # 用户只会看到"AI 没响应"而不知道原因。
        if stop_reason == "refusal":
            raise LLMError("llm_refusal", "模型拒绝处理该内容。")

        # 命中 max_tokens 时正文可能被截断，甚至被 thinking 整个吃掉而为空。
        if stop_reason == "max_tokens" and not text:
            raise LLMError(
                "llm_truncated",
                f"输出额度被耗尽且正文为空（output_tokens={usage_data.get('output_tokens')}）。"
                "通常是 max_tokens 太小、全被 thinking 块占用。调大 max_tokens 重试。",
                retryable=False,
            )

        if not text:
            raise LLMError("llm_empty_text", "模型未返回文字。")

        u = usage_data
        usage = Usage(int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0)))
        self.total_usage = self.total_usage + usage

        return LLMResult(
            text=text,
            thinking=thinking,
            model=data.get("model", self.model),
            stop_reason=stop_reason,
            usage=usage,
            latency_ms=latency_ms,
            attempts=attempts,
            raw=data,
        )
