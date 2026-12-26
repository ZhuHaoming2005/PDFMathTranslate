import pytest

from pdftrans.engine.babeldoc.ocr import _scan_kind


@pytest.mark.parametrize(
    ("boxes", "text", "y", "expected"),
    [
        ([(0, 0, 300, 280)], "", 0, "scan"),
        ([(0, 0, 300, 279)], "", 0, None),
        ([(0, 0, 300, 200), (0, 200, 300, 400)], "", 0, "scan"),
        ([(0, 0, 300, 200), (0, 10, 300, 210)], "", 0, None),
        ([(-200, 0, 100, 400)], "", 0, None),
        ([(0, 0, 300, 400)], "2", 390, "scan"),
        ([(0, 0, 300, 400)], "Page 2 / 3", 18, "scan"),
        ([(0, 0, 300, 400)], "128", 200, "sparse"),
        ([(0, 0, 300, 400)], "A photo caption", 390, "sparse"),
        ([(0, 0, 300, 400)], "This is real text over a page with a background.", 200, None),
        ([], "2", 390, None),
    ],
)
def test_scan_detection(boxes, text, y, expected):
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 3, 4), False)
        pixmap.clear_with(255)
        for rect in boxes:
            page.insert_image(rect, pixmap=pixmap, keep_proportion=False)
        if text:
            page.insert_text((12, y), text, fontsize=9)
        assert _scan_kind(page) == expected
        if not text:
            page.set_rotation(90)
            assert _scan_kind(page) == expected


def test_sparse_text_keeps_the_original_and_warns_only_for_selected_pages(tmp_path):
    import pymupdf

    from pdftrans.config.models import JobOptions, ProviderProfile
    from pdftrans.engine.babeldoc.ocr import prepare_source
    from pdftrans.engine.models import AttemptPaths, Execution
    from pdftrans.translators.tracker import JobExecutionTracker

    source = tmp_path / "partial.pdf"
    with pymupdf.open() as doc:
        pix = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 10, 10), False)
        pix.clear_with(250)
        for _ in range(3):
            page = doc.new_page(width=300, height=400)
            page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
            page.insert_text((20, 380), "A caption")
        doc.save(source)
    paths = AttemptPaths(tmp_path / "work", tmp_path / "captures", tmp_path / "staging")
    paths.create()
    profile = ProviderProfile(preset="ollama")
    job = Execution(source, None, paths, JobOptions(ocr="on", pages="1,3"), profile, profile)
    warnings = []
    assert prepare_source(job, JobExecutionTracker(), warnings) == source
    assert [(w.code, w.pages) for w in warnings] == [("sparse_text", [1, 3])]


def test_second_ocr_pass_must_agree_on_unrelated_words():
    import pymupdf

    from pdftrans.engine.babeldoc.ocr import _read_scan
    from pdftrans.translators.tracker import JobExecutionTracker

    def document(text):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((12, 36), text)
            return doc.tobytes()

    original = document("Page | measured 24 seconds")
    changed = document("Page 1 measured 42 seconds")
    improved = document("Page 1 measured 24 seconds")

    class Pixels:
        def __init__(self, retry):
            self.results = iter([original, retry])

        def pdfocr_tobytes(self, **kw):
            return next(self.results)

        def gamma_with(self, gamma):
            pass

    tracker = JobExecutionTracker()
    assert _read_scan(Pixels(changed), "eng", "", tracker) == original
    assert _read_scan(Pixels(improved), "eng", "", tracker) == improved


@pytest.mark.parametrize(
    ("mode", "strict", "pages", "condition", "error"),
    [
        ("off", True, "1-3", "empty", None),
        ("auto", False, "1-3", "empty", None),
        ("auto", False, "2,3", "empty", "no_text_layer"),
        ("auto", False, "2,3", "last_recognized", None),
        ("auto", False, "1-3", "blank_first", "no_text_layer"),
        ("auto", True, "1-3", "empty", "no_text_layer"),
        ("on", False, "1-3", "empty", "no_text_layer"),
        ("auto", False, "1-3", "missing", "ocr_data_unavailable"),
        ("auto", False, "1-3", "failed", "ocr_failed"),
        ("auto", False, "1-3", "cancelled", "cancelled"),
    ],
)
def test_empty_ocr_is_a_page_warning_only_with_other_text(
    tmp_path, monkeypatch, mode, strict, pages, condition, error
):
    import pymupdf

    from pdftrans.config.models import JobOptions, ProviderProfile
    from pdftrans.engine.babeldoc.ocr import prepare_source
    from pdftrans.engine.models import AttemptPaths, Execution
    from pdftrans.translators.tracker import JobExecutionTracker
    from pdftrans.translators.types import Cancelled, TranslationError

    source = tmp_path / "figures.pdf"
    with pymupdf.open() as doc:
        pix = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 10, 10), False)
        pix.clear_with(250)
        body = doc.new_page(width=300, height=400)
        if condition != "blank_first":
            body.insert_text((20, 50), "The paper contains a photograph.")
        numbered = doc.new_page(width=300, height=400)
        numbered.insert_image(numbered.rect, pixmap=pix, keep_proportion=False)
        numbered.insert_text((20, 395), "2", fontsize=9)
        tiled = doc.new_page(width=300, height=400)
        for y in (0, 200):
            tiled.insert_image((0, y, 300, y + 200), pixmap=pix, keep_proportion=False)
        doc.save(source)
    calls = []

    def recognize(self, **kwargs):
        calls.append(kwargs)
        if condition == "cancelled":
            raise Cancelled()
        if condition == "failed":
            raise RuntimeError("recognition failed")
        with pymupdf.open() as recognized:
            page = recognized.new_page(width=300, height=400)
            if condition == "last_recognized" and len(calls) == 2:
                page.insert_text((20, 60), "A scanned page")
            return recognized.tobytes()

    monkeypatch.setattr(pymupdf, "get_tessdata", lambda: str(tmp_path))
    if condition != "missing":
        (tmp_path / "eng.traineddata").touch()
    monkeypatch.setattr(pymupdf.Pixmap, "pdfocr_tobytes", recognize)
    paths = AttemptPaths(tmp_path / "work", tmp_path / "captures", tmp_path / "staging")
    paths.create()
    profile = ProviderProfile(preset="ollama")
    opts = JobOptions(ocr=mode, pages=pages, strict=strict)
    job = Execution(source, None, paths, opts, profile, profile)
    warnings = []
    if error:
        with pytest.raises(TranslationError, match=error):
            prepare_source(job, JobExecutionTracker(), warnings)
        return
    result = prepare_source(job, JobExecutionTracker(), warnings)
    assert bool(calls) == (mode != "off")
    expected = [2] if condition == "last_recognized" else [2, 3]
    assert [(w.code, w.pages) for w in warnings] == [("untranslated_scans", expected)]
    with pymupdf.open(result) as pdf:
        assert pdf[1].get_text().strip() == "2" and pdf[1].get_images()
        if condition == "last_recognized":
            assert "A scanned page" in pdf[2].get_text()
