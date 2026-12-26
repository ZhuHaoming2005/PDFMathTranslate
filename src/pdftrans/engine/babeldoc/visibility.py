"""Corroborate translated text with the saved, displayed target pane."""

from __future__ import annotations

import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from functools import cache
from itertools import accumulate

from pdftrans.translators.types import TranslationError
from pdftrans.translators.validation import has_text


def pane_rect(page, side: str):
    """Page rectangles are displayed, text extraction uses unrotated coordinates."""
    rect = page.rect
    if side == "left":
        rect.x1 = rect.x0 + rect.width / 2
    elif side == "right":
        rect.x0 += rect.width / 2
    return rect * page.derotation_matrix


def _normalize(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def target_samples(paragraphs: list[dict]) -> tuple[str, ...] | None:
    """Keep at most eight short fragments per page, only in this attempt's memory."""
    samples: dict[str, None] = {}
    fallback: str | None = None
    for paragraph in paragraphs:
        source = _normalize(
            "".join(
                run["StyledSourceText"]["text"]
                for run in paragraph.get("source_content", ())
                if "StyledSourceText" in run
            )
        )
        for run in paragraph.get("content", ()):
            if "TranslatedText" not in run:
                continue
            raw = run["TranslatedText"]["value"]["unicode"]
            if not has_text(raw):
                continue
            target = _normalize(raw)
            fallback = fallback or target[:8]
            # Prefer new words to numbers, retained names and untranslated headers.
            end = max(0, len(target) - 8)
            for position in (0, end // 2, end):
                sample = target[position : position + 8]
                if sample not in source and any(c.isalpha() for c in sample):
                    samples[sample] = None
                    if len(samples) == 8:
                        return tuple(samples)
    if fallback is None:
        return None
    return tuple(samples) or ((fallback,) if fallback else ())


def _painted_spans(page, clip) -> Iterator[tuple[str, tuple]]:
    import pymupdf

    # Do not extract image data from scans. MuPDF marks invisible OCR layers
    # and unpainted text with zero alpha or neither fill nor stroke.
    # OCR layouts can paint the first glyph of every line, then the second.
    # Restore spatial order before looking for contiguous target fragments.
    data = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT, clip=clip, sort=True)
    for block in data["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                if span["alpha"] and span["char_flags"] & 0x30 and has_text(span["text"]):
                    yield _normalize(span["text"]), span["bbox"]


def _contrast(page, clip, box: tuple) -> bool:
    import pymupdf

    rect = (pymupdf.Rect(box) & clip) * page.rotation_matrix
    if rect.is_empty or rect.is_infinite:
        return False
    # Render only the matching text region. A white font may be perfectly
    # legible on dark paper. A solid patch also catches fully covered text.
    scale = min(2.0, 1024 / max(rect.width, rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=rect, annots=False)
    return not pix.is_unicolor


def _matches(text: str, samples: tuple[str, ...]) -> Iterator[tuple[int, int]]:
    """Find candidate ranges in reading order, including masked duplicates."""
    offset = 0
    while True:
        hits = [(i, i + len(s)) for s in samples if (i := text.find(s, offset)) >= 0]
        if not hits:
            return
        start, end = min(hits)
        yield start, end
        offset = start + 1


def verify_target(page, side: str, samples: tuple[str, ...]) -> bool:
    """Reject clearly blank targets and report uncertainty for ambiguous extraction."""
    clip = pane_rect(page, side)
    spans = list(_painted_spans(page, clip))
    text = "".join(value for value, _ in spans)
    if not spans or (
        any(c.isalpha() for sample in samples for c in sample)
        and not any(c.isalpha() for c in text)
    ):
        raise TranslationError("blank_artifact_page")

    # A single visible prefix cannot vouch for a masked suffix in another
    # font run. Reuse render checks across overlapping samples.
    @cache
    def visible(index: int) -> bool:
        return _contrast(page, clip, spans[index][1])

    ends = list(accumulate(len(value) for value, _ in spans))
    limit = 4
    count = 0
    partial = False
    for count, (start, end) in enumerate(_matches(text, samples), 1):
        if count > limit:
            return False  # Untested occurrences prevent a definite blank verdict.
        first, last = bisect_right(ends, start), bisect_left(ends, end)
        painted = [visible(i) for i in range(first, last + 1) if spans[i][0]]
        if painted and all(painted):
            return True
        partial |= any(painted)
    if partial:
        return False
    if not count:
        if any(visible(i) for i in range(min(len(spans), limit))):
            return not samples
        if len(spans) > limit:
            return False
    raise TranslationError("blank_artifact_page")
