import json
from itertools import product

import pytest

from pdftrans.config.models import JobOptions
from pdftrans.engine.babeldoc.compatibility.captures import zstd
from pdftrans.engine.babeldoc.verifier import adjudicate, page_mapping, summarize


@pytest.mark.parametrize(
    ("layout", "selected", "first", "kind"),
    list(product(["side_by_side", "alternating"], [True, False], [True, False], ["mono", "dual"])),
)
def test_mapping(layout, selected, first, kind):
    options = JobOptions(
        pages="2,4", only_selected=selected, dual_layout=layout, translation_first=first
    )
    result = page_mapping(options, 5, kind)
    assert [m.source_page for m in result] == ([2, 4] if selected else [1, 2, 3, 4, 5])
    for index, entry in enumerate(result, 1):
        assert entry.artifact_page == (
            index * 2 - int(first) if layout == "alternating" and kind == "dual" else index
        )
        assert entry.side == (
            "full" if kind == "mono" or layout == "alternating" else "left" if first else "right"
        )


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
    ("kind", "layout", "first"),
    [("mono", "side_by_side", False)]
    + [
        ("dual", layout, first)
        for layout, first in product(["side_by_side", "alternating"], [True, False])
    ],
)
def test_original_text_or_a_drawing_cannot_hide_a_blank_translation(tmp_path, kind, layout, first):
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
    with pymupdf.open() as pdf:
        pdf.new_page(width=240, height=120).insert_text((10, 30), "Original")
        pdf.save(source)
    output = paths.staging / "result.pdf"
    with pymupdf.open() as pdf:
        for i in range(2 if kind == "dual" and layout == "alternating" else 1):
            width = 480 if kind == "dual" and layout == "side_by_side" else 240
            page = pdf.new_page(width=width, height=120)
            page.draw_line((5, 5), (width - 5, 5))
            if width == 480 or (kind == "dual" and i == int(first)):
                page.insert_text((250 if first and width == 480 else 10, 30), "Original")
        pdf.save(output)
    plan = StylePlan()
    page = {
        "fonts": [],
        "styles": [{"font_key": "F", "graphic_state": 0}],
        "paragraphs": [
            {
                "id": 0,
                "translation_outcome": {"Translated": {}},
                "source_content": [{"StyledSourceText": {"style": 0, "text": "Original"}}],
                "content": [{"TranslatedText": {"value": {"style": 0, "unicode": "Translated"}}}],
            }
        ],
    }
    plan.observe({"graphic_states": [None]}, page, 1, 0)
    options = JobOptions(output=kind, dual_layout=layout, translation_first=first)
    profile = ProviderProfile(preset="ollama")
    job = Execution(source, None, paths, options, profile, profile)
    result = SimpleNamespace(
        mono_pdf_path=output, dual_pdf_path=output, auto_extracted_glossary_path=None
    )
    with pytest.raises(TranslationError, match="blank_artifact_page"):
        verify_artifacts(job, result, [], PageSelection.plan(options, 1), lambda: None, plan)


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
