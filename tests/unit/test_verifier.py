import json

import pytest

from pdftrans.config.models import JobOptions
from pdftrans.engine.babeldoc.compatibility.captures import zstd
from pdftrans.engine.babeldoc.verifier import adjudicate, page_mapping, summarize


def test_changed_quantities_locate_paragraphs_and_block_only_strict_output(tmp_path):
    def source_run(text):
        glyph = {"payload": {"SourceGlyph": {"decode": {"Decoded": {"text": text}}}}}
        return {"StyledSourceText": {"value": {"style": 0, "characters": [glyph]}}}

    paragraphs = [
        {
            "id": i,
            "translation_outcome": {"Translated": {}},
            "source_content": [source_run(source)],
            "content": [{"TranslatedText": {"value": {"unicode": target}}}],
        }
        for i, source, target in [(3, "128 samples", "182 个样本"), (8, "24 seconds", "42 秒")]
    ]
    file = tmp_path / "doc/part-0000/translation.json.zst"
    file.parent.mkdir(parents=True)
    data = {"pages": [{"page_number": 0, "paragraphs": paragraphs}]}
    file.write_bytes(zstd.compress(json.dumps(data).encode()))
    summary = summarize(tmp_path)
    assert summary.number_issues == ["0:1:3", "0:1:8"]
    for strict, expected in [(True, "number_changed"), (False, None)]:
        warnings, error = adjudicate(summary, strict, None)
        assert error == expected
        assert [(w.code, w.paragraphs) for w in warnings] == [
            ("number_changed", summary.number_issues)
        ]


@pytest.mark.parametrize(
    ("kind", "layout", "first", "selected", "sources", "pages", "side"),
    [
        ("mono", "alternating", True, False, [1, 2, 3, 4, 5], [1, 2, 3, 4, 5], "full"),
        ("mono", "side_by_side", False, True, [1, 4], [1, 2], "full"),
        ("dual", "side_by_side", False, False, [1, 2, 3, 4, 5], [1, 2, 3, 4, 5], "right"),
        ("dual", "side_by_side", True, True, [1, 4], [1, 2], "left"),
        ("dual", "alternating", False, True, [1, 4], [2, 4], "full"),
        ("dual", "alternating", True, False, [1, 2, 3, 4, 5], [1, 3, 5, 7, 9], "full"),
    ],
)
def test_mapping(kind, layout, first, selected, sources, pages, side):
    options = JobOptions(
        pages="1,4", only_selected=selected, dual_layout=layout, translation_first=first
    )
    result = page_mapping(options, 5, kind)
    assert [m.source_page for m in result] == sources
    assert [m.artifact_page for m in result] == pages
    assert {m.side for m in result} == {side}


def test_proof_required_even_when_received_finish(tmp_path):
    for value in (
        None,
        b"bad",
        zstd.compress(b'{"pages":[]}'),
        zstd.compress(b'{"not":"expected"}'),
    ):
        path = tmp_path / "doc/part-0000/translation.json.zst"
        if value:
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(value)
        summary = summarize(tmp_path)
        assert not summary.verified and summary.failed is None
        assert adjudicate(summary, True, None)[1] == "verification_unavailable"
        assert adjudicate(summary, False, None)[0][0].code == "verification_incomplete"


def test_split_captures_skip_only_known_skips(tmp_path):
    for i in range(2):
        path = tmp_path / f"doc/part-{i:04d}/translation.json.zst"
        path.parent.mkdir(parents=True)
        data = {
            "pages": [
                {
                    "page_number": 0,
                    "paragraphs": [
                        {"id": 1, "translation_outcome": {"Translated": {}}},
                        {
                            "id": 2,
                            "translation_outcome": {"Passthrough": {"reason": {"Skipped": {}}}},
                        },
                        {
                            "id": 3,
                            "translation_outcome": {"Passthrough": {"reason": {"Failed": {}}}},
                        },
                    ],
                }
            ]
        }
        path.write_bytes(zstd.compress(json.dumps(data).encode()))
    summary = summarize(tmp_path, {0, 1}, {1, 2}, 1)
    assert summary.verified and summary.translated == summary.skipped == summary.failed == 2
    assert summary.failed_ids == ["0:1:3", "1:2:3"]
    assert not summarize(tmp_path, {0, 1, 2}).verified
    data["pages"][0]["paragraphs"].append({"id": 4, "translation_outcome": {"NewSchema": {}}})
    path.write_bytes(zstd.compress(json.dumps(data).encode()))
    assert summarize(tmp_path).unknown == 1
    assert summarize(tmp_path).failed is None


def test_unit_passthrough_reasons_and_when_every_translation_is_unchanged(tmp_path):
    file = tmp_path / "doc/part-0000/translation.json.zst"
    file.parent.mkdir(parents=True)
    paras = [
        {"id": i, "translation_outcome": {"Passthrough": {"reason": reason}}}
        for i, reason in enumerate(("InvisibleMetadata", "NoTranslatedText", "ReturnedUnchanged"))
    ]
    data = {"pages": [{"page_number": 0, "paragraphs": paras}]}
    file.write_bytes(zstd.compress(json.dumps(data).encode()))
    summary = summarize(tmp_path)
    assert summary.verified and summary.skipped == 3 and summary.failed == 0
    assert summary.unchanged_ids == ["0:1:2"]
    assert adjudicate(summary, True, None)[1] == "translation_unchanged"
    assert adjudicate(summary, False, None)[0][0].code == "translation_unchanged"
    summary.translated = 2
    assert adjudicate(summary, True, None) == ([], None)
    paras.append({"id": 4, "translation_outcome": {"Passthrough": {"reason": "NewReason"}}})
    file.write_bytes(zstd.compress(json.dumps(data).encode()))
    assert not summarize(tmp_path).verified


@pytest.mark.parametrize(
    ("formulas", "expected"),
    [
        ([[0, {"Retained": {"occurrences": 1}}]], None),
        ([[1, {"Lost": {}}], [2, {"Lost": {}}]], "formula_lost"),
        ([[0, {"Unknown": {}}]], "verification_unavailable"),
        ([[0, {"Retained": {"occurrences": True}}]], "verification_unavailable"),
        ([[0, {"Lost": {}}], [0, {"Lost": {}}]], "verification_unavailable"),
        ({}, "verification_unavailable"),
    ],
)
def test_formula_evidence(tmp_path, formulas, expected):
    file = tmp_path / "doc/part-0000/translation.json.zst"
    file.parent.mkdir(parents=True)
    item = {"id": 8, "translation_outcome": {"Translated": {"formulas": formulas}}}
    data = {"pages": [{"page_number": 0, "paragraphs": [item]}]}
    file.write_bytes(zstd.compress(json.dumps(data).encode()))
    summary = summarize(tmp_path)
    assert adjudicate(summary, True, None)[1] == expected
    if expected == "formula_lost":
        assert summary.formula_issues == ["0:1:8"]
        assert adjudicate(summary, False, None)[0][0].code == "formula_lost"


def test_selected_bookmarks_never_reparent_to_an_unrelated_chapter():
    import pymupdf

    from pdftrans.engine.babeldoc.verifier import _restore_bookmarks

    with pymupdf.open() as source, pymupdf.open() as output:
        for _ in range(4):
            source.new_page()
        for _ in range(2):
            output.new_page()
        source.set_toc([[1, "A", 1], [1, "B", 2], [2, "B1", 3], [3, "B11", 3]])
        opts = JobOptions(pages="1,3", only_selected=True)
        _restore_bookmarks(source, output, page_mapping(opts, 4, "mono"))
        assert output.get_toc() == [[1, "A", 1], [1, "B1", 2], [2, "B11", 2]]
        _restore_bookmarks(
            source, output, page_mapping(JobOptions(pages="4", only_selected=True), 4, "mono")
        )
        assert not output.get_toc()


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate_page",
        "extra_page",
        "non_integer_page",
        "outside_part",
        "duplicate_paragraph",
        "missing_paragraph_id",
        "conflicting_outcome",
        "conflicting_reason",
    ],
)
def test_ambiguous_translation_evidence_never_certifies_success(tmp_path, fault):
    path = tmp_path / "doc/part-0000/translation.json.zst"
    path.parent.mkdir(parents=True)
    paragraph = {"id": 1, "translation_outcome": {"Translated": {"formulas": []}}}
    page = {"page_number": 0, "paragraphs": [paragraph]}
    pages = [page]
    selected = {1}
    match fault:
        case "duplicate_page":
            pages.append(page)
        case "extra_page":
            pages.append({**page, "page_number": 1})
        case "non_integer_page":
            page["page_number"] = False
        case "outside_part":
            # A plausible global page number from the wrong part must be rejected.
            page["page_number"] = 2
            selected = {3}
        case "duplicate_paragraph":
            page["paragraphs"].append(paragraph)
        case "missing_paragraph_id":
            del paragraph["id"]
        case "conflicting_outcome":
            paragraph["translation_outcome"]["Passthrough"] = {"reason": {"Failed": {}}}
        case "conflicting_reason":
            paragraph["translation_outcome"] = {
                "Passthrough": {"reason": {"Failed": {}, "Skipped": {}}}
            }
    path.write_bytes(zstd.compress(json.dumps({"pages": pages}).encode()))
    summary = summarize(tmp_path, {0}, selected, 2)
    assert not summary.verified and summary.failed is None
    assert adjudicate(summary, True, None)[1] == "verification_unavailable"
    assert adjudicate(summary, False, None)[0][0].code == "verification_incomplete"


def test_verification_honors_cancellation_during_capture_and_pdf_checks(tmp_path):
    import pymupdf
    from tests.conftest import FIXTURES

    from pdftrans.engine.babeldoc.verifier import _verify_pages
    from pdftrans.translators.types import Cancelled

    checks = 0

    def cancel_at_second_check():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise Cancelled()

    path = tmp_path / "doc/part-0000/translation.json.zst"
    path.parent.mkdir(parents=True)
    path.write_bytes(zstd.compress(b'{"pages":[{"page_number":0,"paragraphs":[]}]}'))
    with pytest.raises(Cancelled):
        summarize(tmp_path, check=cancel_at_second_check)
    checks = 0
    options = JobOptions()
    with pymupdf.open(FIXTURES / "academic.pdf") as doc, pytest.raises(Cancelled):
        _verify_pages(
            doc, doc, page_mapping(options, len(doc), "mono"), options, cancel_at_second_check
        )


@pytest.mark.parametrize(
    ("rotation", "left", "right"), [(90, "Bottom", "Top"), (270, "Top", "Bottom")]
)
def test_rotated_pages_are_verified_in_display_coordinates(rotation, left, right):
    import pymupdf

    from pdftrans.engine.babeldoc.verifier import _pane_text

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=220)
        page.insert_text((305, 40), "Top")
        page.insert_text((305, 170), "Bottom")
        page.set_rotation(rotation)
        assert _pane_text(page, "left").strip() == left
        assert _pane_text(page, "right").strip() == right
        assert _pane_text(page, "full").split() == ["Top", "Bottom"]


@pytest.mark.parametrize(
    "variant", ["line", "folio", "invisible", "transparent", "white", "covered", "inverse"]
)
def test_target_contrast_ignores_the_visible_source_pane(variant):
    import pymupdf

    from pdftrans.engine.babeldoc.visibility import verify_target
    from pdftrans.translators.types import TranslationError

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=480, height=120)
        page.insert_text((10, 30), "Original")
        page.draw_line((245, 5), (475, 5))
        box = (248, 10, 340, 45)
        if variant == "folio":
            page.insert_text((250, 112), "1")
        elif variant != "line":
            if variant == "inverse":
                page.draw_rect(box, fill=(0, 0, 0))
            page.insert_text(
                (250, 30),
                "Translated",
                color=(1, 1, 1) if variant in {"white", "inverse"} else (0, 0, 0),
                render_mode=3 if variant == "invisible" else 0,
                fill_opacity=0 if variant == "transparent" else 1,
            )
            if variant == "covered":
                page.draw_rect(box, color=None, fill=(1, 1, 1))
        if variant == "inverse":
            assert verify_target(page, "right", ("translat",))
        else:
            with pytest.raises(TranslationError, match="blank_artifact_page"):
                verify_target(page, "right", ("translat",))


@pytest.mark.parametrize("strict", [False, True])
def test_visible_but_unrelated_text_is_not_verified(tmp_path, strict):
    import pymupdf

    from pdftrans.engine.babeldoc.rich_text.styles import StylePlan
    from pdftrans.engine.babeldoc.selection import PageSelection
    from pdftrans.engine.babeldoc.verifier import _verify_pdf
    from pdftrans.translators.types import TranslationError

    styles = StylePlan(rich_text=False)
    paragraph = {
        "translation_outcome": {"Translated": {}},
        "source_content": [{"StyledSourceText": {"text": "Source"}}],
        "content": [{"TranslatedText": {"value": {"unicode": "Translated words"}}}],
    }
    styles.observe({}, {"paragraphs": [paragraph]}, 1, 0)
    opts = JobOptions(strict=strict, output="mono")
    path = tmp_path / "result.pdf"
    with pymupdf.open() as source, pymupdf.open() as out:
        source.new_page().insert_text((40, 60), "Source")
        out.new_page().insert_text((40, 60), "Source" if strict else "Only a running header")
        out.save(path)
        warnings = []
        args = (
            source,
            path,
            "mono",
            opts,
            PageSelection.plan(opts, 1),
            warnings,
            lambda: None,
            styles,
        )
        if strict:
            with pytest.raises(TranslationError, match="verification_unavailable"):
                _verify_pdf(*args)
        else:
            _verify_pdf(*args)
        assert [(w.code, w.pages) for w in warnings] == [("artifact_unverified", [1])]


def test_target_text_can_be_painted_in_interleaved_rows():
    import pymupdf

    from pdftrans.engine.babeldoc.visibility import verify_target

    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=160)
        for col, (top, bottom) in enumerate(zip("Translated", "Second row", strict=True)):
            page.insert_text((20 + 13 * col, 35), top)
            page.insert_text((20 + 13 * col, 85), bottom)
        assert verify_target(page, "full", ("translat",))


@pytest.mark.parametrize("masked", ["first", "last", None])
def test_visible_sample_must_cover_all_its_font_runs(masked):
    import pymupdf

    from pdftrans.engine.babeldoc.visibility import verify_target

    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=160)
        for name, x, text in (("first", 10, "Tran"), ("last", 50, "slated")):
            page.insert_text((x, 30), text, color=(1, 1, 1) if name == masked else (0, 0, 0))
        assert verify_target(page, "full", ("translat",)) is (masked is None)


def test_unchecked_duplicates_are_uncertain_instead_of_blank():
    import pymupdf

    from pdftrans.engine.babeldoc.visibility import verify_target

    with pymupdf.open() as doc:
        page = doc.new_page()
        for i in range(4):
            page.insert_text((10, 32 + 20 * i), "Translated", color=(1, 1, 1))
        page.insert_text((10, 130), "Translated")
        assert not verify_target(page, "full", ("translat",))


def test_visible_second_match_after_masked_text_is_valid():
    import pymupdf

    from pdftrans.engine.babeldoc.visibility import verify_target

    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=160)
        page.insert_text((10, 32), "Translated", color=(1, 1, 1))
        page.insert_text((10, 84), "Translated")
        assert verify_target(page, "full", ("translat",))
        page.set_rotation(90)
        assert verify_target(page, "right", ("translat",))


@pytest.mark.parametrize(
    ("kind", "layout"),
    [("mono", "side_by_side"), ("dual", "side_by_side"), ("dual", "alternating")],
)
def test_reinsert_unselected_leading_and_trailing_pages(tmp_path, kind, layout):
    import pymupdf
    from tests.conftest import FIXTURES

    from pdftrans.engine.babeldoc.selection import PageSelection, restore_pages

    options = JobOptions(pages="2", pages_per_part=1, output=kind, dual_layout=layout)
    plan = PageSelection.plan(options, 3)
    assert plan.restore and plan.parts == {1} and plan.pages == {2}
    assert not PageSelection.plan(options.model_copy(update={"only_selected": True}), 3).restore
    path = tmp_path / "split.pdf"
    with pymupdf.open(FIXTURES / "academic.pdf") as original:
        with pymupdf.open() as partial:
            copies = 2 if layout == "alternating" else 1
            for _ in range(copies):
                partial.insert_pdf(original, from_page=1, to_page=1)
            partial.save(path)
        with pymupdf.open(path) as partial:
            restore_pages(original, partial, plan, kind, options, lambda: None)
    with pymupdf.open(path) as output:
        assert len(output) == 3 * copies
        for index, page in enumerate(output):
            number = 1 + index // copies
            expected = 2 if number != 2 and kind == "dual" and copies == 1 else 1
            assert page.get_text().count(f"Section {number}") == expected


def test_unknown_native_version_rejected_before_using_private_hooks(monkeypatch):
    from pdftrans.engine.babeldoc.compatibility import native
    from pdftrans.translators.types import TranslationError

    monkeypatch.setattr(native, "version", lambda package: "0.9.0")
    with pytest.raises(TranslationError, match="unsupported_engine_version"):
        native.supports_captures()


@pytest.mark.parametrize(
    ("kind", "layout", "first", "wide_page"),
    [
        ("mono", "side_by_side", False, 1),
        ("dual", "side_by_side", False, 1),
        ("dual", "side_by_side", True, 2),
        ("dual", "alternating", True, 2),
        ("dual", "alternating", False, 1),
    ],
)
def test_bad_geometry_does_not_mask_missing_text(tmp_path, kind, layout, first, wide_page):
    from types import SimpleNamespace

    import pymupdf

    from pdftrans.config.models import ProviderProfile
    from pdftrans.engine.babeldoc.rich_text.styles import StylePlan
    from pdftrans.engine.babeldoc.selection import PageSelection
    from pdftrans.engine.babeldoc.verifier import verify_artifacts
    from pdftrans.engine.models import AttemptPaths, Execution
    from pdftrans.translators.types import TranslationError

    source = tmp_path / "input.pdf"
    paths = AttemptPaths(tmp_path / "work", tmp_path / "captures", tmp_path / "staging")
    paths.create()
    output = paths.staging / "result.pdf"
    options = JobOptions(strict=True, output=kind, dual_layout=layout, translation_first=first)
    side_by_side = kind == "dual" and layout == "side_by_side"
    with pymupdf.open() as doc, pymupdf.open() as saved:
        for number in (1, 2):
            original = f"Original {number}"
            translated = "Translated" if number == 1 else ""
            doc.new_page(width=240, height=120).insert_text((12, 30), original)
            texts = [translated]
            if kind == "dual":
                texts.insert(int(first), original)
            width = (480 if side_by_side else 240) + 4 * (number == wide_page)
            for index, text in enumerate(texts):
                if not index or not side_by_side:
                    page = saved.new_page(width=width, height=120)
                    page.draw_line((5, 5), (width - 5, 5))
                if text:
                    page.insert_text((12 + (240 * index if side_by_side else 0), 30), text)
        doc.save(source)
        saved.save(output)
    profile = ProviderProfile(preset="ollama")
    job = Execution(source, None, paths, options, profile, profile)
    result = SimpleNamespace(
        mono_pdf_path=output, dual_pdf_path=output, auto_extracted_glossary_path=None
    )
    styles = StylePlan()
    styles.samples = {1: ("translat",), 2: ("translat",)}
    with pytest.raises(
        TranslationError, match="blank_artifact_page|verification_unavailable"
    ) as raised:
        verify_artifacts(job, result, [], PageSelection.plan(options, 2), lambda: None, styles)
    if not side_by_side or wide_page == 1:
        assert raised.value.code == "blank_artifact_page"
    else:
        assert raised.value.code == "verification_unavailable"


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("needs_text", [True, False])
def test_uncertain_target_pane_reports_only_expected_text_pages(tmp_path, strict, needs_text):
    import pymupdf

    from pdftrans.engine.babeldoc.rich_text.styles import StylePlan
    from pdftrans.engine.babeldoc.selection import PageSelection
    from pdftrans.engine.babeldoc.verifier import _verify_pdf
    from pdftrans.translators.types import TranslationError

    path = tmp_path / "dual.pdf"
    options = JobOptions(strict=strict, output="dual", translation_first=False)
    with pymupdf.open() as source, pymupdf.open() as output:
        source.new_page(width=200, height=150).insert_text((20, 55), "Source")
        page = output.new_page(width=410, height=150)
        page.insert_text((20, 55), "Source")
        page.insert_text((230, 55), "Target")
        output.save(path)
        styles = StylePlan()
        if needs_text:
            styles.samples[1] = ("target",)
        warnings = []
        args = (
            source,
            path,
            "dual",
            options,
            PageSelection.plan(options, 1),
            warnings,
            lambda: None,
            styles,
        )
        if strict and needs_text:
            with pytest.raises(TranslationError, match="verification_unavailable"):
                _verify_pdf(*args)
        else:
            artifact, mapping = _verify_pdf(*args)
            assert artifact.pages == 1 and not mapping
        issues = [(w.code, w.detail) for w in warnings]
        expected = [("mapping_unavailable", "dual")]
        if needs_text:
            expected.append(("artifact_unverified", "dual: 1"))
        assert issues == expected
