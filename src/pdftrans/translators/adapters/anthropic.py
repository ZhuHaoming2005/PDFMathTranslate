import httpx

from pdftrans.config.models import ProviderProfile

from ..base import Adapter, JsonObject, ProviderData, prompt_for, response_object, usage_count
from ..types import Payload, TranslateRequest, TranslateResponse, TranslationError


class AnthropicAdapter(Adapter):
    llm = True

    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        body: dict[str, object] = {
            "model": profile.model_id,
            "messages": [{"role": "user", "content": prompt_for(request)}],
            "max_tokens": profile.options.max_tokens or 4096,
        }
        if profile.options.reasoning_effort:
            body["output_config"] = {"effort": profile.options.reasoning_effort}
        if profile.options.temperature is not None:
            body["temperature"] = profile.options.temperature
        return Payload(
            profile.base_url + "/messages",
            body,
            headers={"anthropic-version": profile.options.api_version or "2023-06-01"},
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        request.headers["x-api-key"] = key

    def _prompt_tokens(self, raw: JsonObject, cached: int) -> int:
        # Anthropic reports uncached input, cache writes and reads separately.
        return (
            super()._prompt_tokens(raw, cached)
            + usage_count(raw.get("cache_creation_input_tokens"))
            + cached
        )

    def parse(self, data: ProviderData) -> TranslateResponse:
        payload = response_object(data)
        reason = payload.get("stop_reason")
        if reason in {"refusal", "tool_use", "pause_turn"}:
            raise TranslationError("invalid_response")
        content = "".join(item["text"] for item in payload["content"] if item["type"] == "text")
        return TranslateResponse(
            content, truncated=reason in {"max_tokens", "model_context_window_exceeded"}
        )
