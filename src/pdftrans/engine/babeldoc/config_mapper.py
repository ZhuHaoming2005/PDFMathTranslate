from __future__ import annotations

import hashlib
from functools import cache
from typing import Any

from pdftrans.engine.models import Execution
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.registry import ADAPTERS
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslationError

from .accepted import AcceptedBatches
from .assets import supports_captures
from .bridge import BabelDOCTranslatorBridge
from .hints import StyleHints
from .layout import AlignedLayout


@cache
def _tracked_config():
    """Load the engine lazily and retain only the subclass between jobs."""
    from babeldoc.format.pdf.translation_config import TranslationConfig

    class TrackedParts(TranslationConfig):
        # BabelDOC 0.8.2 discards each part before returning the final PDF.
        # Inspect the evidence in place and preserve its normal cleanup.
        def cleanup_part_working_dir(self, part_index: int):
            try:
                work = getattr(self, "_part_working_dirs", {}).get(part_index)
                batches = getattr(self.translator, "accepted", None)
                if work is not None and batches is not None:
                    batches.finish_part(work)
            finally:
                super().cleanup_part_working_dir(part_index)

    return TrackedParts


def make_config(
    job: Execution,
    resources: Resources,
    tracker: JobExecutionTracker,
    model: Any,
    style_hints: StyleHints | None = None,
    accepted: AcceptedBatches | None = None,
):
    from babeldoc.format.pdf.translation_config import TranslationConfig
    from babeldoc.glossary import Glossary

    options = job.options
    capture = supports_captures()
    if options.strict and not capture:
        raise TranslationError("verification_unavailable")
    glossaries = []
    mt_glossary_digest = ""
    if job.glossary:
        try:
            glossaries.append(Glossary.from_csv(job.glossary, options.lang_out))
            # BabelDOC renders the active terms into each LLM prompt, already
            # hashed in full by cache_key. An unrelated CSV edit must not evict
            # all batches, retries and term extractions. MT gets plain text.
            if not options.no_cache and not ADAPTERS[job.main.provider].llm:
                with job.glossary.open("rb") as stream:
                    mt_glossary_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, ValueError, KeyError) as exc:
            raise TranslationError("invalid_glossary") from exc
    main: Any = BabelDOCTranslatorBridge(
        job.main,
        options,
        resources,
        tracker,
        glossary_digest=mt_glossary_digest,
        style_hints=style_hints if capture else None,
        accepted=accepted if capture else None,
    )
    term: Any = BabelDOCTranslatorBridge(
        job.term,
        options,
        resources,
        tracker,
        term=True,
        accepted=accepted if capture else None,
    )
    split = (
        TranslationConfig.create_max_pages_per_part_split_strategy(options.pages_per_part)
        if options.pages_per_part
        else None
    )
    config_type = TranslationConfig
    if split and capture and accepted is not None and (main.pipeline.adapter.llm or accepted.terms):
        config_type = _tracked_config()
    return config_type(
        translator=main,
        term_extraction_translator=term,
        input_file=job.source,
        working_dir=job.paths.work,
        output_dir=job.paths.staging,
        capture_stages=capture,
        capture_dir=job.paths.captures,
        doc_layout_model=(
            AlignedLayout(model, style_hints.originals if capture and style_hints else None)
            if options.ocr != "on"
            else model
        ),
        lang_in=options.lang_in,
        lang_out=options.lang_out,
        pages=options.pages,
        only_include_translated_page=options.only_selected,
        split_strategy=split,
        use_alternating_pages_dual=options.dual_layout == "alternating",
        dual_translate_first=options.translation_first,
        no_mono=options.output == "dual",
        no_dual=options.output == "mono",
        min_text_length=options.min_text_length,
        ocr_mode=options.ocr,
        auto_extract_glossary=options.extract_terms,
        save_auto_extracted_glossary=options.extract_terms,
        glossaries=glossaries,
        qps=max(1, int(job.main.qps)),
        pool_max_workers=job.main.concurrency,
        term_pool_max_workers=job.term.concurrency,
        use_rich_pbar=False,
    )
