from dataclasses import asdict

from pdftrans.config.models import ProviderProfile

from .adapters.anthropic import AnthropicAdapter
from .adapters.deepl import DeepLAdapter
from .adapters.mt import AzureMTAdapter, BingAdapter, GoogleAdapter, TencentMTAdapter
from .adapters.openai_compat import AzureOpenAIAdapter, OpenAICompatibleAdapter, QwenMTAdapter
from .base import TranslatorAdapter
from .presets import ENDPOINTS, PRESETS, reasoning_levels

ADAPTERS: dict[str, TranslatorAdapter] = {
    "openai_compatible": OpenAICompatibleAdapter(),
    "deepl": DeepLAdapter(),
    "anthropic": AnthropicAdapter(),
    "azure_openai": AzureOpenAIAdapter(),
    "qwen_mt": QwenMTAdapter(),
    "azure_mt": AzureMTAdapter(),
    "tencent_mt": TencentMTAdapter(),
    "google": GoogleAdapter(),
    "bing": BingAdapter(),
}


def provider_schema(*, include_schema: bool = True) -> dict[str, object]:
    return {
        **({"schema": ProviderProfile.model_json_schema()} if include_schema else {}),
        "providers": [
            {
                "id": key,
                "llm": adapter.llm,
                "endpoint": ENDPOINTS.get(key),
                "reasoning_levels": reasoning_levels(key),
            }
            for key, adapter in ADAPTERS.items()
        ],
        "presets": {
            name: {
                **asdict(preset),
                "reasoning_levels": reasoning_levels("openai_compatible", name),
            }
            for name, preset in PRESETS.items()
        },
    }
