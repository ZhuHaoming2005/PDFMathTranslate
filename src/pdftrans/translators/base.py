from __future__ import annotations

from email.utils import parsedate_to_datetime
from time import time
from typing import Any, Protocol, TypeGuard

import httpx

from pdftrans.config.models import ProviderProfile

from .types import Payload, TranslateRequest, TranslateResponse, TranslationError, Usage

type JsonObject = dict[str, Any]
type ProviderData = JsonObject | list[Any]


def is_object(value: object) -> TypeGuard[JsonObject]:
    return isinstance(value, dict)


def response_object(data: ProviderData) -> JsonObject:
    if not isinstance(data, dict):
        raise TranslationError("invalid_response")
    return data


class TranslatorAdapter(Protocol):
    llm: bool

    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload: ...
    def authenticate(self, request: httpx.Request, key: str) -> None: ...
    def usage(self, data: ProviderData) -> Usage: ...
    def parse(self, data: ProviderData) -> TranslateResponse: ...


def usage_count(value: object) -> int:
    """Read each provider counter independently so one bad field cannot erase the rest."""
    if type(value) is int:
        return max(0, value)
    if isinstance(value, str) and len(value) <= 20 and value.isdecimal():
        return int(value)
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return 0


def single_translation(rows: ProviderData) -> JsonObject:
    """MT adapters submit one text to one language per request."""
    if not isinstance(rows, list) or len(rows) != 1 or not is_object(rows[0]):
        raise TranslationError("invalid_response")
    return rows[0]


class Adapter:
    llm = False

    def authenticate(self, request: httpx.Request, key: str) -> None:
        if key:
            request.headers["Authorization"] = "Bearer " + key

    def _prompt_tokens(self, raw: JsonObject, cached: int) -> int:
        return usage_count(raw.get("prompt_tokens")) or usage_count(raw.get("input_tokens"))

    def usage(self, data: ProviderData) -> Usage:
        raw = data.get("usage") if isinstance(data, dict) else None
        if not is_object(raw):
            return Usage()
        details = raw.get("prompt_tokens_details")
        completion = usage_count(raw.get("completion_tokens")) or usage_count(
            raw.get("output_tokens")
        )
        cached = (
            usage_count(raw.get("prompt_cache_hit_tokens"))
            or usage_count(raw.get("cache_read_input_tokens"))
            or (usage_count(details.get("cached_tokens")) if is_object(details) else 0)
        )
        prompt = self._prompt_tokens(raw, cached)
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            total_tokens=usage_count(raw.get("total_tokens")) or prompt + completion,
        )


def prompt_for(req: TranslateRequest) -> str:
    if req.path == "llm":
        return req.text
    return (
        f"Translate the following text from {req.lang_in} to {req.lang_out}. "
        "Return only the translation. Preserve every placeholder, formula, and style tag.\n\n"
        + req.text
    )


def http_error(response: httpx.Response) -> TranslationError:
    status = response.status_code
    delay = response.headers.get("Retry-After", "0")
    try:
        seconds = float(delay)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(delay).timestamp() - time()
        except (TypeError, ValueError, OverflowError):
            seconds = 0
    return TranslationError(
        str(status),
        fatal=status in (401, 403, 404),
        retryable=status in (408, 425, 429) or 500 <= status < 600,
        retry_after=max(0, min(seconds, 3600)),
    )
