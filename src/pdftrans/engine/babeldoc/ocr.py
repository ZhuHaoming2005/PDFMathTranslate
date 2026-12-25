"""Prepare just one temporary input for font recognition and local OCR."""

from __future__ import annotations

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
        pages = job.options.selected_pages(doc.page_count)
        scans = []
        fonts: dict[int, str] = {}
        for number in pages:
            tracker.check()
            page = doc[number - 1]
            if job.options.ocr != "on":
                _read_fonts(doc, page, fonts, descriptors)
            if str(page.get_text()).strip():
                continue
            if any(
                pymupdf.Rect(image["bbox"]).get_area() >= page.rect.get_area() * 0.7
                for image in page.get_image_info()
            ):
                scans.append(number)
        if scans and job.options.ocr == "off":
            if len(scans) == len(pages):
                raise TranslationError("no_text_layer")
            warnings.append(JobWarning(code="untranslated_scans", detail=",".join(map(str, scans))))
            scans.clear()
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
            _recognize(doc, scans, job.options.lang_in, tracker)
        tracker.check()
        doc.save(path)
        return path


def _recognize(doc, scans: list[int], lang_in: str, tracker: JobExecutionTracker):
    import pymupdf

    language = _LANG.get(lang_in, _LANG.get(lang_in.split("-")[0]))
    try:
        data = pymupdf.get_tessdata()
    except (RuntimeError, OSError):
        data = None
    if not language or not data or not (Path(data) / f"{language}.traineddata").is_file():
        raise TranslationError("ocr_data_unavailable")
    for number in scans:
        tracker.check()
        page = doc[number - 1]
        try:
            pixels = page.get_pixmap(dpi=144)
            raw = pixels.pdfocr_tobytes(language=language, tessdata=data)
            with pymupdf.open("pdf", raw) as ocr:
                if not str(ocr[0].get_text()).strip():
                    raise TranslationError("no_text_layer")
                for image in ocr[0].get_images():
                    ocr[0].delete_image(image[0])
                page.show_pdf_page(page.rect, ocr, 0)
        except (RuntimeError, ValueError, OSError) as exc:
            raise TranslationError("ocr_failed") from exc
