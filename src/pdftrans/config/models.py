from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from pdftrans.translators.presets import (
    ENDPOINTS,
    OPENAI_EFFORTS,
    PRESETS,
    ReasoningEffort,
    reasoning_levels,
)

from .languages import normalize_language

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]
Provider = Literal[
    "openai_compatible",
    "deepl",
    "anthropic",
    "azure_openai",
    "qwen_mt",
    "azure_mt",
    "tencent_mt",
    "google",
    "bing",
]


class Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


def http_base_url(value: str) -> str:
    """Validate a provider or service root before appending API paths."""
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.port == 0
        or re.search(r"[\s\\?#\x00-\x1f\x7f]", value)
    ):
        raise ValueError("Use an HTTP(S) base URL without credentials, query or fragment")
    return value.rstrip("/")


def valid_header_token(value: str) -> bool:
    return value.isascii() and value.isprintable() and value.strip() == value


def validate_api_key(key: SecretStr) -> SecretStr:
    value = key.get_secret_value()
    if not valid_header_token(value) or not value.strip("*"):
        raise ValueError("Invalid API key")
    return key


ApiKey = Annotated[SecretStr, AfterValidator(validate_api_key)]


class ProviderOptions(Model):
    json_mode: bool = False
    compact_json: bool = False
    thinking_mode: Literal["enabled", "disabled"] | None = None
    reasoning_effort: ReasoningEffort | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    context_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    region: Name | None = None
    api_version: Name | None = None
    http2: bool = True


class ProviderProfile(Model):
    provider: Provider = "openai_compatible"
    preset: Name | None = None
    endpoint: str | None = Field(default=None, max_length=2048)
    model: str = Field(default="", max_length=220)
    api_key: ApiKey | None = Field(default=None, exclude=True, repr=False)
    qps: float = Field(default=4, gt=0, le=10000)
    concurrency: int = Field(default=4, ge=1, le=256)
    timeout_sec: float = Field(default=60, gt=0, le=1800)
    retry_limit: int = Field(default=2, ge=0, le=10)
    retry_budget_sec: float = Field(default=180, gt=0, le=3600)
    quota_group: Name | None = None
    options: ProviderOptions = Field(default_factory=ProviderOptions)

    @field_validator("endpoint")
    @classmethod
    def valid_endpoint(cls, value: str | None) -> str | None:
        return http_base_url(value) if value is not None else None

    @model_validator(mode="after")
    def check_provider(self) -> Self:
        if self.preset and (self.provider != "openai_compatible" or self.preset not in PRESETS):
            raise ValueError("Unknown or incompatible preset")
        if self.provider in {"openai_compatible", "azure_openai"} and not (
            self.preset or self.endpoint
        ):
            raise ValueError("Set a provider preset or an explicit endpoint")
        needs_model = self.provider in {"azure_openai", "anthropic", "qwen_mt"} or (
            self.provider == "openai_compatible" and not self.preset
        )
        if needs_model and not self.model.strip():
            raise ValueError("Set an explicit model or deployment")
        if self.preset != "deepseek" and self.options.thinking_mode:
            raise ValueError("Thinking mode is DeepSeek-specific")
        effort = self.options.reasoning_effort
        # Presets can point at custom gateways. Preserve previously valid overrides.
        compatible_override = (
            self.provider == "openai_compatible"
            and self.preset != "deepseek"
            and effort in OPENAI_EFFORTS
        )
        if (
            effort
            and not compatible_override
            and effort not in reasoning_levels(self.provider, self.preset)
        ):
            raise ValueError("Unsupported reasoning effort for this provider")
        return self

    @property
    def base_url(self) -> str:
        if self.endpoint:
            return self.endpoint
        return PRESETS[self.preset].endpoint if self.preset else ENDPOINTS[self.provider]

    @property
    def model_id(self) -> str:
        return self.model or (PRESETS[self.preset].model if self.preset else "")

    @property
    def llm(self) -> bool:
        from pdftrans.translators.registry import ADAPTERS

        return ADAPTERS[self.provider].llm

    def public(self) -> dict[str, object]:
        return {
            **self.model_dump(mode="json"),
            "endpoint": self.base_url,
            "model": self.model_id,
            "llm": self.llm,
            "has_api_key": self.api_key is not None,
        }

    def identity(self) -> dict[str, str | None]:
        return {
            "provider": self.provider,
            "endpoint": self.base_url,
            "model": self.model_id,
        }


class Defaults(Model):
    lang_in: str = "en"
    lang_out: str = "zh-CN"
    profile: Name | None = None
    term_profile: Name | None = None

    _normalize = field_validator("lang_in", "lang_out")(normalize_language)


class JobOptions(Defaults):
    pages: str | None = Field(default=None, max_length=4096)
    only_selected: bool = False
    output: Literal["both", "mono", "dual"] = "both"
    dual_layout: Literal["side_by_side", "alternating"] = "side_by_side"
    translation_first: bool = False
    ocr: Literal["off", "auto", "on"] = "auto"
    extract_terms: bool = False
    strict: bool = False
    no_cache: bool = False
    min_text_length: int = Field(default=5, ge=1, le=10000)
    pages_per_part: int | None = Field(default=None, ge=1, le=10000)

    @field_validator("pages")
    @classmethod
    def parse_ranges(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        closed: list[tuple[int, int]] = []
        open_ends: set[int] = set()
        for part in map(str.strip, value.split(",")):
            if not re.fullmatch(r"(?:[1-9]\d{0,6}(?:-[1-9]\d{0,6}|-)?|-[1-9]\d{0,6})", part):
                raise ValueError("Use one-based pages such as 1,3-5,8-")
            first, sep, last = part.partition("-")
            start = int(first or 1)
            if sep and not last:
                open_ends.add(start)
                continue
            end = int(last or first)
            if start > end:
                raise ValueError("Page ranges must be ascending")
            closed.append((start, end))

        # Merge finite intervals without expanding a potentially huge page
        # range. Keep explicit open ends for bounds checks once the PDF is open.
        ranges: list[tuple[int, int]] = []
        for start, end in sorted(closed):
            if ranges and start <= ranges[-1][1] + 1:
                left, right = ranges[-1]
                ranges[-1] = left, max(end, right)
            else:
                ranges.append((start, end))
        parts = [str(a) if a == b else f"{a}-{b}" for a, b in ranges]
        parts.extend(f"{start}-" for start in sorted(open_ends))
        return ",".join(parts)

    def selected_pages(self, count: int) -> list[int]:
        if not self.pages:
            return list(range(1, count + 1))
        selected: set[int] = set()
        for part in self.pages.split(","):
            first, sep, last = part.partition("-")
            start = int(first or 1)
            end = int(last or count) if sep else start
            if start > count or end > count:
                raise ValueError(f"Page selection exceeds the document's {count} pages")
            selected.update(range(start, end + 1))
        return sorted(selected)


class ServerSettings(Model):
    host: str = Field(default="127.0.0.1", min_length=1, max_length=255)
    port: int = Field(default=7860, ge=1, le=65535)
    shared: bool = False
    public_origin: str | None = None
    member_token_env: EnvName | None = None
    admin_token_env: EnvName | None = None
    max_workers: Literal[1] = 1
    workspace_retention_days: int = Field(default=7, ge=1, le=3650)
    cache_target_bytes: int = Field(default=536870912, ge=1)
    max_upload_bytes: int = Field(default=268435456, ge=1024)
    max_glossary_bytes: int = Field(default=4194304, ge=1024)

    @field_validator("public_origin")
    @classmethod
    def validate_origin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        origin = http_base_url(value)
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or parsed.path:
            raise ValueError("Expected an HTTPS origin without a path")
        return "https://" + parsed.netloc.lower().removesuffix(":443")


class AppConfig(Model):
    schema_version: Literal[1] = 1
    app: ServerSettings = Field(default_factory=ServerSettings)
    defaults: Defaults = Field(default_factory=Defaults)
    profiles: dict[Name, ProviderProfile] = Field(default_factory=dict)

    def job_options(self, values: Mapping[str, object] | JobOptions | None = None) -> JobOptions:
        raw = (
            values.model_dump(exclude_unset=True)
            if isinstance(values, JobOptions)
            else values or {}
        )
        return JobOptions.model_validate({**self.defaults.model_dump(), **raw})

    def resolve(self, options: JobOptions) -> tuple[ProviderProfile, ProviderProfile]:
        if not options.profile or options.profile not in self.profiles:
            raise ValueError(
                "Choose a configured profile. Run 'pdftrans profile set --help' to add one."
            )
        main = self.profiles[options.profile]
        if not options.extract_terms:
            return main, main
        term = self.profiles.get(options.term_profile or options.profile)
        if term is None or not term.llm:
            raise ValueError("Term extraction needs a configured LLM profile")
        return main, term
