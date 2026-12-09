"""模型调用、输出契约与提示词。

契约的单一事实源是 schemas.py：结构体定义、提示词渲染、解析校验三者共用它。
"""

from .client import LLMError, LLMResult, ModelClient, Usage
from .product_config import product_settings
from .schemas import GroundingResponse, assert_field_specs_match_struct, parse_response

__all__ = [
    "GroundingResponse",
    "LLMError",
    "LLMResult",
    "ModelClient",
    "Usage",
    "assert_field_specs_match_struct",
    "parse_response",
    "product_settings",
]
