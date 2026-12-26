"""Pinned 0.8.2 stage schema. Absence of evidence must never become zero failures."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pdftrans.config.models import JobOptions
from pdftrans.engine.models import Artifact, Execution, JobWarning, PageMapping, ParagraphSummary
from pdftrans.translators.numbers import number_issue
from pdftrans.translators.types import TranslationError

from .compatibility.captures import CAPTURE_ERRORS, read_stage, stage_index, stage_pages
from .links import restore_links
from .rich_text.styles import StylePlan
from .selection import PageSelection, restore_pages
from .visibility import pane_rect, verify_target


def _variant(value: object, name: str) -> dict | None:
    """The Rust capture encodes one enum variant as a single-key object."""
    if isinstance(value, dict) and len(value) == 1:
        payload = value.get(name)
        if isinstance(payload, dict):
            return payload
    return None


def _lost_formula(formulas: object) -> bool:
    """Validate every entry even if an earlier formula was lost."""
    if not isinstance(formulas, list):
        raise ValueError("invalid formula report")
    seen: set[int] = set()
    lost = False
    for index, state in formulas:
        if stage_index(index) in seen:
            raise ValueError("duplicate formula ID")
        seen.add(index)
        if _variant(state, "Lost") is not None:
            lost = True
        else:
            count = (_variant(state, "Retained") or {}).get("occurrences")
            if type(count) is not int or count < 1:
                raise ValueError("unknown formula disposition")
    return lost


def _visible_text(runs: list[dict]) -> str:
    parts = []
    for run in runs:
        if source := run.get("StyledSourceText"):
            parts.append(source.get("spaced", source["text"]))
        elif translated := run.get("TranslatedText"):
            parts.append(translated["value"]["unicode"])
        else:
            # Do not count formula or style IDs, or join digits across a formula.
            parts.append(" ")
    return "".join(parts)


def _record(summary: ParagraphSummary, paragraph: dict, identifier: str):
    outcome = paragraph.get("translation_outcome")
    translated = _variant(outcome, "Translated")
    if translated is not None:
        if _lost_formula(translated.get("formulas", [])):
            summary.formula_issues.append(identifier)
        if paragraph.get("source_content") and paragraph.get("content"):
            issue = number_issue(
                _visible_text(paragraph["source_content"]), _visible_text(paragraph["content"])
            )
            if issue == "number_changed":
                summary.number_issues.append(identifier)
            elif issue == "number_review":
                summary.number_reviews.append(identifier)
        summary.translated += 1
        return
    passthrough = _variant(outcome, "Passthrough")
    reason = passthrough.get("reason") if passthrough else None
    if _variant(reason, "Failed") is not None:
        summary.failed_ids.append(identifier)
    elif _variant(reason, "Skipped") is not None or reason in (
        "InvisibleMetadata",
        "NoTranslatedText",
        "ReturnedUnchanged",
    ):
        # 0.8.2 uses unit variants for invisible OCR metadata, formula-only
        # output and literal returns (e.g. names). None are new translations.
        summary.skipped += 1
        if reason == "ReturnedUnchanged":
            summary.unchanged_ids.append(identifier)
    else:
        summary.unknown += 1


def _read_part(
    path: Path,
    part: int,
    part_size: int,
    summary: ParagraphSummary,
    check: Callable[[], None] | None,
    styles: StylePlan | None,
) -> set[int]:
    document = read_stage(path)
    pages = stage_pages(document, part, part_size)
    for number, page in pages.items():
        if check:
            check()
        ids: set[int] = set()
        for paragraph in page["paragraphs"]:
            key = paragraph.get("id")
            if type(key) is not int or key < 0 or key in ids:
                summary.unknown += 1
                continue
            ids.add(key)
            _record(summary, paragraph, f"{part}:{number}:{key}")
        if styles is not None:
            styles.observe(document, page, number, part)
    return set(pages)


def summarize(
    captures: Path,
    expected_parts: set[int] | None = None,
    expected_pages: set[int] | None = None,
    part_size: int = 0,
    *,
    check: Callable[[], None] | None = None,
    styles: StylePlan | None = None,
) -> ParagraphSummary:
    summary = ParagraphSummary()
    found: set[int] = set()
    pages: set[int] = set()
    try:
        for path in sorted(captures.glob("*/part-*/translation.json.zst")):
            if check:
                check()
            part = int(path.parent.name.removeprefix("part-"))
            if part < 0 or part in found:
                raise ValueError("invalid or duplicate capture")
            found.add(part)
            pages.update(_read_part(path, part, part_size, summary, check, styles))
            # Free the large translation tree before loading any layout evidence.
            if styles is not None and styles.pending:
                if check:
                    check()
                styles.layout(
                    read_stage(path.with_name("typesetting.json.zst")), part, part_size, check
                )
        summary.verified = (
            bool(found)
            and bool(pages)
            and not summary.unknown
            and (expected_parts is None or found == expected_parts)
            and (expected_pages is None or expected_pages == pages)
        )
    except CAPTURE_ERRORS:
        summary.verified = False
    if summary.verified:
        summary.failed = len(summary.failed_ids)
    return summary


def adjudicate(
    summary: ParagraphSummary, strict: bool, term_error: str | None
) -> tuple[list[JobWarning], str | None]:
    warnings = []
    if term_error:
        warnings.append(JobWarning(code="term_extraction_failed", detail=term_error))
    if not summary.verified:
        if strict:
            return warnings, "verification_unavailable"
        warnings.append(JobWarning(code="verification_incomplete"))
    if summary.failed_ids:
        warning = JobWarning(
            code="partial_failure",
            detail=str(len(summary.failed_ids)),
            paragraphs=summary.failed_ids,
        )
        warnings.append(warning)
        if summary.verified and not summary.translated:
            return warnings, "translation_failed"
        if strict:
            return warnings, warning.code
    unchanged = summary.unchanged_ids if summary.verified and not summary.translated else []
    for code, paragraphs in (
        ("number_review", summary.number_reviews),
        ("formula_lost", summary.formula_issues),
        ("number_changed", summary.number_issues),
        ("translation_unchanged", unchanged),
    ):
        if paragraphs:
            warnings.append(JobWarning(code=code, paragraphs=paragraphs))
            if strict and code != "number_review":
                return warnings, code
    return warnings, None


def translated_pages(options: JobOptions, count: int) -> list[int]:
    return options.selected_pages(count) if options.only_selected else list(range(1, count + 1))


def page_mapping(
    options: JobOptions, count: int, kind: Literal["mono", "dual"]
) -> list[PageMapping]:
    """Map a source page to the translation pane (one-based, including retained pages)."""
    mapping = []
    for index, page in enumerate(translated_pages(options, count), 1):
        target = index
        side: Literal["full", "left", "right"] = "full"
        if kind == "dual":
            if options.dual_layout == "alternating":
                target = index * 2 - int(options.translation_first)
            else:
                side = "left" if options.translation_first else "right"
        mapping.append(
            PageMapping(source_page=page, artifact_page=target, artifact_kind=kind, side=side)
        )
    return mapping


def input_page_count(source: Path, options: JobOptions) -> int:
    import pymupdf

    try:
        with pymupdf.open(source) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or not pdf.page_count:
                raise TranslationError("invalid_pdf")
            count = pdf.page_count
    except (OSError, RuntimeError, ValueError) as exc:
        raise TranslationError("invalid_pdf") from exc
    try:
        options.selected_pages(count)
    except ValueError as exc:
        raise TranslationError("invalid_pages") from exc
    return count


def _restore_bookmarks(source, pdf, mapping: list[PageMapping]):
    # BabelDOC skips TOC migration for alternating pages and some split/mono outputs.
    pages = {entry.source_page: entry.artifact_page for entry in mapping}
    toc = []
    # Removing a parent must not attach its children to the previous sibling.
    ancestors = []
    for depth, title, page in source.get_toc():
        while ancestors and ancestors[-1] >= depth:
            ancestors.pop()
        if page in pages:
            ancestors.append(depth)
            toc.append([len(ancestors), title, pages[page]])
    if pdf.get_toc() != toc:
        pdf.set_toc(toc)


def _pane_text(page, side: str) -> str:
    if side == "full":
        return page.get_text()
    return page.get_text(clip=pane_rect(page, side))


def _verify_pages(
    source, pdf, mapping: list[PageMapping], options: JobOptions, check: Callable[[], None]
) -> set[int]:
    """Return source pages whose geometry or reference pane cannot be trusted."""
    dual = mapping[0].artifact_kind == "dual"
    alternating = dual and options.dual_layout == "alternating"
    if (
        pdf.needs_pass
        or not pdf.is_pdf
        or pdf.page_count != len(mapping) * (2 if alternating else 1)
    ):
        raise TranslationError("page_count_mismatch")
    uncertain: set[int] = set()
    for item in mapping:
        check()
        original = source[item.source_page - 1]
        page = pdf[item.artifact_page - 1]
        width = original.rect.width
        expected_width = width * (2 if dual and not alternating else 1)
        if (
            abs(page.rect.width - expected_width) > 1
            or abs(page.rect.height - original.rect.height) > 1
        ):
            uncertain.add(item.source_page)
        if not page.get_contents() and original.get_contents():
            raise TranslationError("blank_artifact_page")
        if dual:
            if alternating:
                ref = pdf[item.artifact_page - 1 + (1 if options.translation_first else -1)]
                side = "full"
                if (
                    abs(ref.rect.width - width) > 1
                    or abs(ref.rect.height - original.rect.height) > 1
                ):
                    uncertain.add(item.source_page)
            else:
                ref = page
                side = "right" if options.translation_first else "left"
            # Comparing the original half detects swaps that page counts alone cannot.
            original_text = "".join(original.get_text().split())[:80]
            if original_text and original_text not in "".join(_pane_text(ref, side).split()):
                uncertain.add(item.source_page)
    return uncertain


def _apply_layout(
    source,
    pdf,
    mapping: list[PageMapping],
    styles: StylePlan,
    check: Callable[[], None],
    uncertain: set[int],
):
    if not uncertain:
        _restore_bookmarks(source, pdf, mapping)
    if not styles.pages:
        return
    fonts = styles.fonts.embed(pdf)
    for entry in mapping:
        if emphasis := styles.pages.get(entry.source_page):
            check()
            if entry.source_page in uncertain:
                styles.lost.update(emphasis.paragraphs)
                continue
            page = pdf[entry.artifact_page - 1]
            styles.lost.update(emphasis.apply(page, entry.side, fonts))


def _verify_saved_text(
    pdf,
    mapping: list[PageMapping],
    styles: StylePlan,
    check: Callable[[], None],
    uncertain: set[int],
) -> list[int]:
    """A drawing or text on the original half cannot prove a translated page is usable."""
    unverified: list[int] = []
    for entry in mapping:
        samples = styles.samples.get(entry.source_page)
        if samples is None:
            continue
        check()
        ambiguous = entry.artifact_kind == "dual" and entry.source_page in uncertain
        if ambiguous and entry.side != "full":
            # A split pane or the reference side may be misplaced. Still test
            # every independently identifiable page before reporting ambiguity.
            unverified.append(entry.source_page)
            continue
        page = pdf[entry.artifact_page - 1]
        if not verify_target(page, entry.side, samples) or ambiguous:
            unverified.append(entry.source_page)
    return unverified


def _stage_pdf(result: Any, kind: str, staging: Path) -> Path:
    path = getattr(result, f"{kind}_pdf_path", None)
    if not path or Path(path).resolve().parent != staging.resolve() or not Path(path).is_file():
        raise TranslationError("missing_artifact")
    return Path(path).replace(staging / f"{kind}.pdf")


def _verify_pdf(
    source,
    file: Path,
    kind: Literal["mono", "dual"],
    options: JobOptions,
    selection: PageSelection,
    warnings: list[JobWarning],
    check: Callable[[], None],
    styles: StylePlan,
) -> tuple[Artifact, list[PageMapping]]:
    import pymupdf

    mapping = page_mapping(options, source.page_count, kind)
    if selection.restore:
        with pymupdf.open(file) as pdf:
            restore_pages(source, pdf, selection, kind, options, check)
    with pymupdf.open(file) as pdf:
        uncertain = _verify_pages(source, pdf, mapping, options, check)
        if uncertain:
            warnings.append(
                JobWarning(code="mapping_unavailable", detail=kind, pages=sorted(uncertain))
            )
        _apply_layout(source, pdf, mapping, styles, check, uncertain)
        if skipped := restore_links(source, pdf, mapping, uncertain, check):
            warnings.append(JobWarning(code="links_incomplete", detail=kind, pages=skipped))
        if pdf.is_dirty:
            pdf.saveIncr()
    with pymupdf.open(file) as pdf:
        unverified = _verify_saved_text(pdf, mapping, styles, check, uncertain)
        if unverified:
            warnings.append(JobWarning(code="artifact_unverified", detail=kind, pages=unverified))
            if options.strict:
                raise TranslationError("verification_unavailable")
        artifact = Artifact(
            kind=kind, filename=file.name, size=file.stat().st_size, pages=pdf.page_count
        )
    return artifact, [] if uncertain else mapping


def verify_artifacts(
    job: Execution,
    result: Any,
    warnings: list[JobWarning],
    selection: PageSelection,
    check: Callable[[], None],
    styles: StylePlan,
) -> tuple[list[Artifact], list[PageMapping]]:
    import pymupdf

    artifacts: list[Artifact] = []
    mappings: list[PageMapping] = []
    staging = job.paths.staging
    try:
        with pymupdf.open(job.source) as source:
            for kind in ("mono", "dual"):
                if job.options.output not in ("both", kind):
                    continue
                file = _stage_pdf(result, kind, staging)
                artifact, mapping = _verify_pdf(
                    source, file, kind, job.options, selection, warnings, check, styles
                )
                artifacts.append(artifact)
                mappings.extend(mapping)
        glossary = result.auto_extracted_glossary_path
        if (
            glossary
            and Path(glossary).is_file()
            and Path(glossary).resolve().parent == staging.resolve()
        ):
            file = staging / "glossary.csv"
            Path(glossary).replace(file)
            artifacts.append(
                Artifact(kind="glossary", filename=file.name, size=file.stat().st_size)
            )
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        raise TranslationError("invalid_artifact") from exc
    return artifacts, mappings
