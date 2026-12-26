"""Prepare just one temporary input for font recognition and local OCR."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from pdftrans.engine.models import Execution, JobWarning
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslationError

from .compatibility.fonts import embed_emphasis
from .compatibility.traits import Face, descriptor_face

_LANG = {
    "en": "eng",
    "zh-CN": "chi_sim",
    "zh-TW": "chi_tra",
    "ja": "jpn",
    "ko": "kor",
    "fr": "fra",
    "de": "deu",
    "es": "spa",
    "it": "ita",
    "pt": "por",
    "ru": "rus",
    "ar": "ara",
    "nl": "nld",
    "tr": "tur",
    "pl": "pol",
    "vi": "vie",
}


def _read_fonts(doc, page, fonts: dict[int, str], descriptors: dict[str, Face] | None):
    for xref, ext, kind, face, *_ in page.get_fonts():
        if ext == "n/a" and kind == "Type1":
            fonts[xref] = face
        if xref and descriptors is not None and face not in descriptors:
            descriptors[face] = descriptor_face(doc, xref)


def _image_dominated(page) -> bool:
    """Count the union of visible image boxes, including tiled scans."""
    import pymupdf

    rect = page.rect
    if rect.is_empty:
        return False
    images = page.get_image_info()
    threshold = 0.7 * rect.get_area()
    # Use exact area for single images. For tiles, sample a bounded grid of
    # cell centres so overlapping images cannot add up to a false full page.
    size = 128
    rows = [0] * size
    rotation = page.rotation_matrix
    for image in images:
        box = (pymupdf.Rect(image["bbox"]) * rotation) & rect
        if box.get_area() >= threshold:
            return True
        if box.is_empty or len(images) == 1:
            continue
        left, right = (round(x * size / rect.width) for x in (box.x0, box.x1))
        mask = (1 << right) - (1 << left)
        top, bottom = (round(y * size / rect.height) for y in (box.y0, box.y1))
        for row in range(top, bottom):
            rows[row] |= mask
    return sum(row.bit_count() for row in rows) >= size * size * 0.7


def _scan_kind(page) -> str | None:
    import pymupdf

    text = str(page.get_text()).strip()
    if len(text) > 32 or not _image_dominated(page):
        return None
    if not text:
        return "scan"
    if re.fullmatch(r"(?:page\s*)?\d{1,4}(?:\s*/\s*\d{1,4})?", text, re.IGNORECASE):
        words = page.get_text("words")
        boxes = [pymupdf.Rect(word[:4]) * page.rotation_matrix for word in words]
        if boxes and (
            max(box.y1 for box in boxes) <= page.rect.height * 0.1
            or min(box.y0 for box in boxes) >= page.rect.height * 0.9
        ):
            return "scan"
    # A short caption or formula may already be the entire text layer.
    return "sparse"


def _select_scans(doc, job: Execution, tracker, warnings, fonts, descriptors) -> list[int]:
    pages = job.options.selected_pages(doc.page_count)
    scans, sparse = [], []
    for number in pages:
        tracker.check()
        page = doc[number - 1]
        if job.options.ocr != "on":
            _read_fonts(doc, page, fonts, descriptors)
        kind = _scan_kind(page)
        if kind == "scan":
            scans.append(number)
        elif kind == "sparse":
            sparse.append(number)
    if sparse:
        warnings.append(JobWarning(code="sparse_text", pages=sparse))
    if scans and job.options.ocr == "off":
        if len(scans) == len(pages):
            raise TranslationError("no_text_layer")
        warnings.append(JobWarning(code="untranslated_scans", pages=scans))
        return []
    return scans


def prepare_source(
    job: Execution,
    tracker: JobExecutionTracker,
    warnings: list[JobWarning],
    descriptors: dict[str, Face] | None = None,
) -> Path:
    """0.8.2 can mask scanned text but does not recognize pure pixels.

    Keep the original page, its images, links and bookmarks. Only overlay invisible
    glyphs from MuPDF's local OCR, without fetching language data or replacing artwork.
    """
    import pymupdf

    with pymupdf.open(job.source) as doc:
        fonts: dict[int, str] = {}
        scans = _select_scans(doc, job, tracker, warnings, fonts, descriptors)
        path = job.paths.work / "prepared.pdf"
        if not embed_emphasis(doc, fonts) and not scans:
            # 0.8.2 adds language, format and temporary suffixes to the stem.
            # Keep headroom for them before any paid requests have been sent.
            if len(job.source.stem.encode()) <= 192 and job.source.stem not in {".", ".."}:
                return job.source
            tracker.check()
            shutil.copyfile(job.source, path)
            return path
        if scans:
            empty = _recognize(doc, scans, job.options.lang_in, tracker)
            if empty:
                if (
                    job.options.strict
                    or job.options.ocr == "on"
                    or (len(empty) == len(scans) and not _other_text(doc, job, empty, tracker))
                ):
                    raise TranslationError("no_text_layer")
                warnings.append(JobWarning(code="untranslated_scans", pages=empty))
        tracker.check()
        doc.save(path)
        return path


def _other_text(doc, job: Execution, empty: list[int], tracker: JobExecutionTracker) -> bool:
    # Only inspect other selected pages after all candidate scans came back empty.
    skipped = set(empty)
    for number in job.options.selected_pages(doc.page_count):
        if number not in skipped:
            tracker.check()
            if any(c.isalpha() for c in doc[number - 1].get_text()):
                return True
    return False


def _read_scan(pixels, language: str, data: str, tracker: JobExecutionTracker) -> bytes | None:
    import pymupdf
    from pymupdf import mupdf

    raw = pixels.pdfocr_tobytes(language=language, tessdata=data)
    with pymupdf.open("pdf", raw) as ocr:
        words = str(ocr[0].get_text()).split()
    if not words:
        return None
    if "|" not in words:
        return raw
    # A thin glyph can be mistaken for a vertical rule and typeset with
    # Tesseract's invisible font. Retry only that raster at higher contrast.
    # Accept the second recognition only if all other words still agree.
    tracker.check()
    try:
        pixels.gamma_with(2.0)
        candidate = pixels.pdfocr_tobytes(language=language, tessdata=data)
        with pymupdf.open("pdf", candidate) as ocr:
            retry = str(ocr[0].get_text()).split()
    except (RuntimeError, ValueError, OSError, mupdf.FzErrorBase):
        return raw
    if len(retry) == len(words) and all(
        a == b or (a == "|" and len(b) == 1 and b.isalnum())
        for a, b in zip(words, retry, strict=True)
    ):
        return candidate
    return raw


def _recognize(doc, scans: list[int], lang_in: str, tracker: JobExecutionTracker) -> list[int]:
    import pymupdf
    from pymupdf import mupdf

    language = _LANG.get(lang_in, _LANG.get(lang_in.split("-")[0]))
    try:
        data = pymupdf.get_tessdata()
    except (RuntimeError, OSError):
        data = None
    if not language or not data or not (Path(data) / f"{language}.traineddata").is_file():
        raise TranslationError("ocr_data_unavailable")
    empty: list[int] = []
    for number in scans:
        tracker.check()
        page = doc[number - 1]
        try:
            pixels = page.get_pixmap(dpi=144)
            # Do not add a second text layer over an existing page number.
            for word in page.get_text("words"):
                box = pymupdf.Rect(word[:4]) * page.rotation_matrix * pymupdf.Matrix(2, 2)
                pixels.set_rect(box.irect, (255, 255, 255))
            raw = _read_scan(pixels, language, data, tracker)
            tracker.check()
            if raw is None:
                empty.append(number)
                continue
            with pymupdf.open("pdf", raw) as ocr:
                for image in ocr[0].get_images():
                    ocr[0].delete_image(image[0])
                rotation = page.rotation
                if rotation:
                    page.set_rotation(0)
                try:
                    page.show_pdf_page(page.rect, ocr, 0, rotate=rotation, keep_proportion=False)
                finally:
                    if rotation:
                        page.set_rotation(rotation)
        except (RuntimeError, ValueError, OSError, mupdf.FzErrorBase) as exc:
            raise TranslationError("ocr_failed") from exc
    return empty
