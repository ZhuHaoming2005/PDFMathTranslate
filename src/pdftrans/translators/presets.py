"""Only protocol defaults. A profile must be explicitly selected before use."""

from dataclasses import dataclass
from typing import Literal, get_args

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max", "default"]
OPENAI_EFFORTS = tuple(level for level in get_args(ReasoningEffort) if level != "default")


def reasoning_levels(provider: str, preset: str | None = None) -> tuple[str, ...]:
    """Protocol choices, independent of the user-supplied model or deployment name."""
    if provider == "anthropic":
        return ("low", "medium", "high", "xhigh", "max")
    if provider == "azure_openai":
        return OPENAI_EFFORTS
    if provider != "openai_compatible":
        return ()
    if preset == "deepseek":
        return ("low", "high", "max")
    if preset == "groq":
        return ("none", "default", "low", "medium", "high", "xhigh")
    if preset == "grok":
        return ("none", "low", "medium", "high", "xhigh")
    if preset == "gemini":
        return ("none", "minimal", "low", "medium", "high", "xhigh")
    return OPENAI_EFFORTS


@dataclass(frozen=True)
class Preset:
    endpoint: str
    model: str
    json_mode: bool = True


PRESETS = {
    "openai": Preset("https://api.openai.com/v1", "gpt-4.1-mini"),
    "deepseek": Preset("https://api.deepseek.com", "deepseek-flash"),
    "dashscope": Preset("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-turbo"),
    "gemini": Preset(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.5-flash",
    ),
    "siliconflow": Preset("https://api.siliconflow.cn/v1", "Qwen/Qwen3-8B"),
    "zhipu": Preset("https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
    "modelscope": Preset("https://api-inference.modelscope.cn/v1", "Qwen/Qwen3-8B", False),
    "grok": Preset("https://api.x.ai/v1", "grok-4"),
    "groq": Preset("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "ollama": Preset("http://127.0.0.1:11434/v1", "qwen3:8b"),
}

ENDPOINTS = {
    "deepl": "https://api.deepl.com/v2",
    "anthropic": "https://api.anthropic.com/v1",
    "qwen_mt": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "azure_mt": "https://api.cognitive.microsofttranslator.com",
    "tencent_mt": "https://tmt.tencentcloudapi.com",
    "google": "https://translation.googleapis.com/language/translate/v2",
    "bing": "https://api-edge.cognitive.microsofttranslator.com",
}
