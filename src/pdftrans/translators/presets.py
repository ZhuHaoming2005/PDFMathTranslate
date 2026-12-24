"""Only protocol defaults. A profile must be explicitly selected before use."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    endpoint: str
    model: str
    key_env: str | None
    json_mode: bool = True


PRESETS = {
    "openai": Preset("https://api.openai.com/v1", "gpt-4.1-mini", "OPENAI_API_KEY"),
    "deepseek": Preset("https://api.deepseek.com", "deepseek-flash", "DEEPSEEK_API_KEY"),
    "dashscope": Preset(
        "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-turbo", "DASHSCOPE_API_KEY"
    ),
    "gemini": Preset(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.5-flash",
        "GEMINI_API_KEY",
    ),
    "siliconflow": Preset("https://api.siliconflow.cn/v1", "Qwen/Qwen3-8B", "SILICONFLOW_API_KEY"),
    "zhipu": Preset("https://open.bigmodel.cn/api/paas/v4", "glm-4-flash", "ZHIPU_API_KEY"),
    "modelscope": Preset(
        "https://api-inference.modelscope.cn/v1", "Qwen/Qwen3-8B", "MODELSCOPE_API_KEY", False
    ),
    "grok": Preset("https://api.x.ai/v1", "grok-4", "XAI_API_KEY"),
    "groq": Preset("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", "GROQ_API_KEY"),
    "ollama": Preset("http://127.0.0.1:11434/v1", "qwen3:8b", None),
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
