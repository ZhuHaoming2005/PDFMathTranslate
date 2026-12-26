"""The engine may stage files and report a result. Publication belongs to its caller."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from pdftrans.engine.models import Execution, JobEvent, JobWarning, ParagraphSummary, Result
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import Cancelled, TranslationError

from .compatibility.accepted import AcceptedBatches
from .config_mapper import make_config
from .events import progress_event
from .ocr import prepare_source
from .rich_text.hints import StyleHints
from .rich_text.styles import StylePlan
from .selection import PageSelection
from .verifier import adjudicate, input_page_count, summarize, verify_artifacts

logger = logging.getLogger(__name__)


async def _watch_cancel(config, tracker: JobExecutionTracker):
    while True:
        if tracker.cancel_event.is_set() and config.progress_monitor is not None:
            config.cancel_translation()
            return
        await asyncio.sleep(0.025)


async def _translate(config, tracker: JobExecutionTracker, emit: Callable[[JobEvent], None]):
    from babeldoc.format.pdf.high_level import async_translate

    watcher = asyncio.create_task(_watch_cancel(config, tracker))
    result = None
    try:
        async for event in async_translate(config):
            if event["type"] == "finish":
                result = event["translate_result"]
            elif progress := progress_event(event):
                emit(progress)
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
    tracker.check()
    if result is None:
        raise TranslationError("engine_failed")
    return result


def _stopped(
    exc: BaseException,
    tracker: JobExecutionTracker,
    summary: ParagraphSummary,
    warnings: list[JobWarning],
) -> Result:
    usage, fatal = tracker.report()
    if fatal:
        error = fatal
    elif tracker.cancel_event.is_set() or isinstance(exc, Cancelled):
        return Result(status="cancelled", usage=usage)
    elif isinstance(exc, TranslationError):
        error = exc.code
    else:
        logger.warning("Engine stopped (%s)", type(exc).__name__)
        error = "engine_failed"
    return Result(status="failed", error=error, summary=summary, warnings=warnings, usage=usage)


def execute(
    job: Execution,
    model: Any,
    resources: Resources,
    tracker: JobExecutionTracker,
    emit: Callable[[JobEvent], None],
) -> Result:
    summary = ParagraphSummary()
    warnings = []
    try:
        tracker.check()
        job.paths.create()
        count = input_page_count(job.source, job.options)
        options = job.options
        selection = PageSelection.plan(options, count)
        hints = StyleHints(job.paths.captures, selection.parts) if options.ocr != "on" else None
        prepared = replace(
            job,
            source=prepare_source(job, tracker, warnings, hints.descriptors if hints else None),
            options=options.model_copy(update={"only_selected": True})
            if selection.restore
            else options,
        )
        accepted = None
        if not options.no_cache:
            accepted = AcceptedBatches(resources, tracker, extract_terms=options.extract_terms)
        config = make_config(prepared, resources, tracker, model, hints, accepted)
        result = asyncio.run(_translate(config, tracker, emit))
        tracker.check()
        if hints:
            hints.release_index()
        emit(JobEvent(type="progress", stage="Verifying translation", progress=99.9))
        styles = StylePlan(hints, rich_text=hints is not None)
        summary = summarize(
            job.paths.captures,
            selection.parts,
            selection.pages,
            selection.part_size,
            check=tracker.check,
            styles=styles,
        )
        issues, error = adjudicate(summary, options.strict, tracker.term_error)
        warnings.extend(issues)
        if tracker.context_exceeded and summary.failed_ids:
            warnings.append(JobWarning(code="context_length"))
            if error == "translation_failed":
                error = "context_length"
        if error:
            raise TranslationError(error)
        # Stage coverage alone cannot certify a PDF that failed its final check.
        stage_verified = summary.verified
        summary.verified = False
        manifest, mapping = verify_artifacts(
            job, result, warnings, selection, tracker.check, styles
        )
        summary.verified = stage_verified and not any(
            issue.code == "artifact_unverified" for issue in warnings
        )
        if styles.lost:
            summary.style_issues = sorted(styles.lost)
            warnings.append(JobWarning(code="style_lost", paragraphs=summary.style_issues))
            if options.strict:
                raise TranslationError("style_lost")
        tracker.check()
        if accepted and summary.verified and summary.translated and not warnings:
            glossary = next((a for a in manifest if a.kind == "glossary"), None)
            accepted.commit(
                job.paths.work, job.paths.staging / glossary.filename if glossary else None
            )
            tracker.check()
        return Result(
            status="completed",
            usage=tracker.snapshot(),
            summary=summary,
            warnings=warnings,
            manifest=manifest,
            page_map=mapping,
        )
    except (asyncio.CancelledError, Exception) as exc:
        return _stopped(exc, tracker, summary, warnings)
