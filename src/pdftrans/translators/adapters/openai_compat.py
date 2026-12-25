from urllib.parse import quote

import httpx

from pdftrans.config.languages import language_for
from pdftrans.config.models import ProviderProfile

from ..base import Adapter, ProviderData, prompt_for, response_object
from ..presets import PRESETS
from ..types import Payload, TranslateRequest, TranslateResponse, TranslationError


class OpenAICompatibleAdapter(Adapter):
    llm = True

    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        opts = profile.options
        preset = PRESETS.get(profile.preset or "")
        body: dict[str, object] = {
            "model": profile.model_id,
            "messages": [{"role": "user", "content": prompt_for(request)}],
        }
        if opts.temperature is not None:
            body["temperature"] = opts.temperature
        if opts.max_tokens:
            body["max_tokens"] = opts.max_tokens
        if (
            opts.json_mode
            and request.rate_limit_params.get("request_json_mode")
            and (preset is None or preset.json_mode)
        ):
            body["response_format"] = {"type": "json_object"}
        if profile.preset == "deepseek" and opts.thinking_mode:
            body["thinking"] = {"type": opts.thinking_mode}
            if opts.thinking_mode == "enabled" and opts.reasoning_effort:
                body["reasoning_effort"] = opts.reasoning_effort
        return Payload(profile.base_url + "/chat/completions", body)

    def parse(self, data: ProviderData) -> TranslateResponse:
        choice = response_object(data)["choices"][0]
        reason = choice.get("finish_reason")
        message = choice["message"]
        if reason in {"content_filter", "tool_calls", "function_call", "refusal"} or message.get(
            "refusal"
        ):
            raise TranslationError("invalid_response")
        return TranslateResponse(message["content"], truncated=reason in {"length", "max_tokens"})


class AzureOpenAIAdapter(OpenAICompatibleAdapter):
    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        payload = super().prepare(profile, request)
        deployment = quote(profile.model_id, safe="")
        if not isinstance(payload.body, dict):
            raise TranslationError("invalid_request")
        body = payload.body.copy()
        body.pop("model")
        return Payload(
            f"{profile.base_url}/openai/deployments/{deployment}/chat/completions",
            body,
            {"api-version": profile.options.api_version or "2024-10-21"},
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        request.headers["api-key"] = key


class QwenMTAdapter(OpenAICompatibleAdapter):
    llm = False

    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        return Payload(
            profile.base_url + "/chat/completions",
            {
                "model": profile.model_id,
                "messages": [{"role": "user", "content": request.text}],
                "translation_options": {
                    "source_lang": language_for("qwen_mt", request.lang_in),
                    "target_lang": language_for("qwen_mt", request.lang_out),
                },
            },
        )
