import json
import re
from dataclasses import dataclass, field, replace
from typing import Literal, TypeGuard, cast

from pydantic import BaseModel, Field

BATCH_INPUT = "## Here is the input:"
SINGLE_INPUT = "Now translate the following text:"
_JSON_TOKENS = re.compile(r'"(?:[^"\\]++|\\.)*+"|[ \n\r\t]+')


def is_rows(value: object) -> TypeGuard[list[dict[str, object]]]:
    return isinstance(value, list) and all(
        isinstance(row, dict) for row in cast(list[object], value)
    )


def _compact_json(text: str) -> str:
    # Retain the exact bytes of string literals, including Unicode escapes,
    # quoted whitespace and backslashes. A parse / dump cycle could alter them.
    return _JSON_TOKENS.sub(lambda m: m[0] if m[0][0] == '"' else "", text)


def _compact_example(prefix: str) -> str:
    # Only the stock, paired JSON example before the document context.
    header, marker, rest = prefix.partition("### Example\nInput:\n")
    if not marker or "## Contextual Hints" in header:
        return prefix
    example, separator, context = rest.partition("\n\n")
    source, output, target = example.partition("\nOutput:\n")
    if not output or not separator:
        return prefix
    try:
        before, after = json.loads(source), json.loads(target)
    except (ValueError, RecursionError):
        return prefix
    match before, after:
        case [{"id": 0, "input": str(), "layout_label": str()}], [{"id": 0, "output": str()}]:
            return (
                header
                + marker
                + _compact_json(source)
                + output
                + _compact_json(target)
                + separator
                + context
            )
        case _:
            return prefix


class TranslationError(Exception):
    """Safe to expose to callers. Never store HTTP bodies, credentials or prompts."""

    def __init__(
        self, code: str, *, fatal: bool = False, retryable: bool = False, retry_after: float = 0
    ):
        super().__init__(code)
        self.code = code
        self.fatal = fatal
        self.retryable = retryable
        self.retry_after = retry_after


class Cancelled(TranslationError):
    def __init__(self):
        super().__init__("cancelled")


@dataclass(frozen=True)
class TranslateRequest:
    text: str
    lang_in: str
    lang_out: str
    path: Literal["plain", "llm"] = "plain"
    purpose: Literal["main", "term", "fallback", "test"] = "main"
    glossary_digest: str = ""
    rate_limit_params: dict[str, int | bool] = field(default_factory=dict[str, int | bool])

    @property
    def is_batch(self) -> bool:
        return (
            self.path == "llm"
            and self.purpose not in {"term", "fallback"}
            and (bool(self.rate_limit_params.get("request_json_mode")) or BATCH_INPUT in self.text)
        )

    def input_parts(self) -> tuple[str, str]:
        """Split the template at the actual input, even if the PDF quotes the prompt."""
        if self.path != "llm":
            return "", self.text
        if self.is_batch:
            # A newline in the JSON string itself is always escaped.
            sep = BATCH_INPUT + "\n" if BATCH_INPUT + "\n" in self.text else BATCH_INPUT
            prefix, marker, data = self.text.rpartition(sep)
        else:
            prefix, marker, data = self.text.partition(SINGLE_INPUT)
        return (prefix + marker, data) if marker else ("", self.text)

    def compact_batch(self) -> "TranslateRequest":
        """Remove JSON formatting only. Preserve strings, escapes and the complete prompt."""
        if not self.is_batch:
            return self
        prefix, data = self.input_parts()
        if not prefix or not data.lstrip().startswith("["):
            return self
        try:
            rows = json.loads(data)
        except (ValueError, RecursionError):
            return self
        if (
            not is_rows(rows)
            or not rows
            or not all("id" in row and isinstance(row.get("input"), str) for row in rows)
        ):
            return self
        compact = _compact_example(prefix) + _compact_json(data)
        return replace(self, text=compact) if compact != self.text else self


class Usage(BaseModel):
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    characters: int = 0

    def add(self, other: "Usage") -> None:
        for key in type(self).model_fields:
            setattr(self, key, getattr(self, key) + getattr(other, key))


class UsageBreakdown(BaseModel):
    main: Usage = Field(default_factory=Usage)
    term: Usage = Field(default_factory=Usage)
    fallback: Usage = Field(default_factory=Usage)
    retry: Usage = Field(default_factory=Usage)
    unknown_usage: int = 0
    cache_hits: int = 0

    def categories(self) -> tuple[tuple[str, Usage], ...]:
        return (
            ("main", self.main),
            ("term", self.term),
            ("fallback", self.fallback),
            ("retry", self.retry),
        )

    def add(self, other: "UsageBreakdown") -> None:
        for name, usage in other.categories():
            getattr(self, name).add(usage)
        self.unknown_usage += other.unknown_usage
        self.cache_hits += other.cache_hits

    @property
    def total_tokens(self) -> int:
        return sum(row.total_tokens for _, row in self.categories())


@dataclass(frozen=True)
class TranslateResponse:
    """Content only. The pipeline accounts for usage before parsing the response."""

    text: str | None
    truncated: bool = False


@dataclass(frozen=True)
class Payload:
    """Effective, credential-free request. Authentication is applied only at send time."""

    url: str
    body: dict[str, object] | list[dict[str, str]]
    params: dict[str, str] = field(default_factory=dict[str, str])
    headers: dict[str, str] = field(default_factory=dict[str, str])
    response_format: Literal["text", "escaped", "inline"] = "text"
