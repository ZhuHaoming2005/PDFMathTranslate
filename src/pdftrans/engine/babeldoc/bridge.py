"""BabelDOC 0.8.2's RustTranslatorService callback contract."""

import threading

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.translators.pipeline import Resources, TranslationPipeline
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import SINGLE_INPUT, TranslateRequest, TranslationError, Usage

from .compatibility.accepted import AcceptedBatches
from .rich_text.hints import StyleHints


class _Counter:
    def __init__(self):
        self.value = 0


class BabelDOCTranslatorBridge:
    def __init__(
        self,
        profile: ProviderProfile,
        options: JobOptions,
        resources: Resources,
        tracker: JobExecutionTracker,
        *,
        term: bool = False,
        glossary_digest: str = "",
        style_hints: StyleHints | None = None,
        accepted: AcceptedBatches | None = None,
    ):
        self.options = options
        self.term = term
        self.glossary_digest = glossary_digest
        self.style_hints = style_hints
        self.accepted = accepted
        self._lock = threading.Lock()
        self.token_count = _Counter()
        self.prompt_token_count = _Counter()
        self.completion_token_count = _Counter()
        self.cache_hit_prompt_token_count = _Counter()
        self.pipeline = TranslationPipeline(
            profile,
            resources,
            tracker,
            no_cache=options.no_cache,
            on_usage=self._record,
            native_row_fallback=not term,
        )
        self.name = profile.provider
        self.lang_in = options.lang_in
        self.lang_out = options.lang_out

    def _record(self, usage: Usage):
        with self._lock:
            self.token_count.value += usage.total_tokens
            self.prompt_token_count.value += usage.prompt_tokens
            self.completion_token_count.value += usage.completion_tokens
            self.cache_hit_prompt_token_count.value += usage.cached_tokens

    def translate(self, text: str, rate_limit_params: dict | None = None) -> str:
        return self._send(text, False, rate_limit_params)

    def do_llm_translate(
        self, text: str | None, rate_limit_params: dict | None = None
    ) -> str | None:
        if not self.pipeline.adapter.llm:
            raise NotImplementedError
        return self._send(text, True, rate_limit_params) if text is not None else None

    llm_translate = do_llm_translate
    do_translate = translate

    def _send(self, text: str, llm: bool, params: dict | None) -> str:
        # Rust uses an already-templated, non-JSON llm_translate call for individual retries.
        fallback = self.pipeline.adapter.llm and (
            not llm or SINGLE_INPUT in text and not (params or {}).get("request_json_mode")
        )
        request = TranslateRequest(
            text,
            self.lang_in,
            self.lang_out,
            "llm" if llm else "plain",
            "term" if self.term else ("fallback" if fallback else "main"),
            self.glossary_digest,
            params or {},
        )
        try:
            if self.term and llm and self.accepted and self.accepted.terms:
                return self.pipeline.translate(request, batch=self.accepted.terms.translate)
            if self.accepted and request.is_batch and request.input_parts()[0]:
                return self.accepted.translate(request, self.pipeline, self.style_hints)
            if self.accepted and fallback and llm and not self.term:
                return self.accepted.fallback(request, self.pipeline, self.style_hints)
            if self.style_hints is not None:
                return self.style_hints.translate(request, self.pipeline.translate)
            return self.pipeline.translate(request)
        except TranslationError as exc:
            if self.term:
                self.pipeline.tracker.fail(exc, term=True)
            raise

    @staticmethod
    def get_formular_placeholder(placeholder_id: int | str) -> tuple[str, str]:
        return f"{{v{placeholder_id}}}", rf"{{\s*v\s*{placeholder_id}\s*}}"

    @staticmethod
    def get_rich_text_left_placeholder(placeholder_id: int | str) -> tuple[str, str]:
        return (
            f"<style id='{placeholder_id}'>",
            rf"<\s*style\s*id\s*=\s*'\s*{placeholder_id}\s*'\s*>",
        )

    @staticmethod
    def get_rich_text_right_placeholder(placeholder_id: int | str) -> tuple[str, str]:
        return "</style>", r"<\s*/\s*style\s*>"
