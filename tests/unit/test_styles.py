import json

import pymupdf
import pytest

from pdftrans.engine.babeldoc.compatibility.captures import read_stage, source_text, zstd
from pdftrans.engine.babeldoc.compatibility.fonts import embed_emphasis
from pdftrans.engine.babeldoc.compatibility.rendering import Glyph, PageEmphasis
from pdftrans.engine.babeldoc.compatibility.subsets import _to_unicode
from pdftrans.engine.babeldoc.compatibility.traits import Face, descriptor_face, fill_color
from pdftrans.engine.babeldoc.rich_text.hints import StyleHints, _Hint, _index, _mark
from pdftrans.engine.babeldoc.rich_text.layout import SourceWords
from pdftrans.engine.babeldoc.rich_text.styles import StylePlan
from pdftrans.translators.types import TranslateRequest


@pytest.mark.parametrize(
    "encoding",
    [
        "/WinAnsiEncoding",
        "/StandardEncoding",
        "/MacRomanEncoding",
        "<</BaseEncoding/WinAnsiEncoding/Differences [65 /fi 66 /fl]>>",
    ],
)
def test_unembedded_face_keeps_original_text_metrics_and_pixels(encoding):
    with pymupdf.open() as pdf:
        # A second glyph after each byte exposes incorrect advances, including
        # the WinAnsi bullets at 0x7f and 0x81 and PDF-specific MacRoman gaps.
        pairs = "".join(
            f"1 0 0 1 {24 + 32 * (i % 16)} {500 - 30 * (i // 16)} Tm <{i:02X}41> Tj\n"
            for i in range(256)
        )
        refs = {}
        for family in ("ti", "he", "co"):
            for face in ("bo", "it", "bi"):
                page = pdf.new_page(width=550, height=590)
                page.insert_text((24, 40), "ABC", fontname=family + face, fontsize=14)
                xref, _, _, name, alias, *_ = page.get_fonts()[0]
                pdf.xref_set_key(xref, "Encoding", encoding)
                refs[xref] = name
                stream = page.get_contents()[0]
                extra = f"\nBT /{alias} 14 Tf\n{pairs}ET\n".encode()
                pdf.update_stream(stream, pdf.xref_stream(stream) + extra)
        original = pdf.tobytes()
        assert embed_emphasis(pdf, refs)
        for xref in refs:
            assert pdf.xref_get_key(xref, "FontDescriptor/FontFile3")[0] == "xref"
            assert len(pdf.xref_get_key(xref, "Widths")[1].strip("[]").split()) == 256
        with pymupdf.open(stream=original) as before, pymupdf.open(stream=pdf.tobytes()) as after:
            for left, right, name in zip(before, after, refs.values(), strict=True):
                assert left.get_text() == right.get_text(), name
                assert left.get_pixmap().samples == right.get_pixmap().samples, name
                if "Differences" in encoding:
                    assert "ﬁﬂC" in right.get_text()


def test_descriptor_and_last_fill_are_independent_of_stroke():
    with pymupdf.open() as doc:
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< /FontDescriptor << /Flags 64 /FontWeight 700 >> >>")
        assert descriptor_face(doc, xref) == Face(True, True)
        parent = doc.get_new_xref()
        doc.update_object(parent, f"<< /Subtype /Type0 /DescendantFonts [{xref} 0 R] >>")
        assert descriptor_face(doc, parent) == Face(True, True)
    ops = [
        {"op": {"FillGray": 0.3}, "parent": None},
        {"op": {"FillCmyk": dict(c=0.2, m=0.7, y=0.1, k=0.1)}, "parent": 0},
        {"op": {"StrokeGray": 0.7}, "parent": 1},
    ]
    doc = {"graphic_states": [{"Chain": {"tail": 2}}], "graphic_ops": ops}
    assert fill_color(doc, 0) == "0.200000 0.700000 0.100000 0.100000 k"
    ops[2]["parent"] = 2
    with pytest.raises(ValueError):
        fill_color(doc, 0)


def test_only_missing_ranges_are_supplied_and_source_gaps_have_evidence():
    index = {"ofenergyandmass": _Hint(frozenset({2, 8, 11}), ((2, 8), (11, 15)))}
    marked, metadata = _mark("of<style id='3'>energy</style>and mass {v2}", index)
    assert marked == "of <style id='3'>energy</style> and <style id='4'>mass</style> {v2}"
    assert metadata == ("ofenergyandmass", {"4": 11})
    assert _mark("ofenergyandmass", {}) == ("ofenergyandmass", None)
    glyph = {"SourceGlyph": {"decode": {"Decoded": {"text": "ﬁﬂ µ"}}}}
    assert source_text({"characters": [{"payload": glyph}]}) == "fiflμ"


def test_identical_text_merges_only_confirmed_gaps_and_keeps_each_style_boundary():
    first = _Hint(frozenset({1, 3}), ((0, 4), (4, 5)))
    second = _Hint(frozenset({2, 3}), ((2, 4), (6, 7)))
    expected = _Hint(frozenset({3}), ((0, 2), (2, 4), (4, 5), (6, 7)))
    assert first.merge(second) == second.merge(first) == expected
    assert expected.merge(first) == expected


def test_missing_space_in_a_single_run_requires_consistent_source_evidence():
    value = {"style": 0, "text": "naturallanguage"}
    paragraph = {"style": 0, "unicode": value["text"], "content": [{"StyledSourceText": value}]}
    page = {
        "page_number": 0,
        "fonts": [],
        "styles": [{"font_key": "F1", "graphic_state": 0}],
        "paragraphs": [paragraph],
    }
    data = {"pages": [page], "graphic_states": [None]}
    words = SourceWords([(0, 0, 30, 10, "natural", 0, 0), (32, 0, 72, 10, "language", 0, 0)])
    index = _index(data, {}, {0: words})
    assert _mark("naturallanguage", index) == ("natural language", None)
    assert _mark("natural<style id='8'>language</style>", index) == (
        "natural <style id='8'>language</style>",
        None,
    )
    for text in ("natural language", "natural{v1}language"):
        assert _mark(text, index) == (text, None)
    data["pages"].append({**page, "page_number": 1})
    joined = SourceWords([(0, 0, 70, 10, "naturallanguage", 0, 0)])
    assert not _index(data, {}, {0: words, 1: joined})

    # The same sentence can occur in a styled text layer and a plain OCR
    # layer. A space already present on the latter corroborates the former.
    plain = {**paragraph, "unicode": "natural language"}
    styled = {
        **plain,
        "content": [{"StyledSourceText": {**value, "text": s}} for s in ("natural", "language")],
    }
    data["pages"][0]["paragraphs"] = [styled]
    data["pages"][1]["paragraphs"] = [plain]
    for _ in range(2):
        index = _index(data, {}, {0: words, 1: words})
        assert _mark("natural<style id='1'>language</style>", index) == (
            "natural <style id='1'>language</style>",
            None,
        )
        data["pages"].reverse()
    data["pages"][0]["paragraphs"] = [plain]
    assert not _index(data, {}, {0: words, 1: words})


def test_capture_projection_preserves_source_runs_and_rejects_unknown_variants(tmp_path):
    glyph = {"SourceGlyph": {"decode": {"Decoded": {"text": "word"}}}}
    content = [{"StyledSourceText": {"value": {"style": 1, "characters": [{"payload": glyph}]}}}]
    doc = {"pages": [{"paragraphs": [{"id": 1, "content": content}], "curves": [1, 2, 3]}]}
    file = tmp_path / "styles.json.zst"
    file.write_bytes(zstd.compress(json.dumps(doc).encode()))
    page = read_stage(file)["pages"][0]
    assert "curves" not in page
    assert page["paragraphs"][0]["content"] == [{"StyledSourceText": {"style": 1, "text": "word"}}]
    content.append({"UnknownText": {}})
    file.write_bytes(zstd.compress(json.dumps(doc).encode()))
    with pytest.raises(ValueError):
        read_stage(file)


def test_extra_styles_are_local_to_split_part_and_offsets_keep_punctuation(tmp_path, monkeypatch):
    from pdftrans.engine.babeldoc.rich_text import hints

    reads = []

    def index(doc, _, _words):
        part, pos = doc["fonts"]
        reads.append(part)
        return {"ab": _Hint(frozenset(), ((pos, pos + 1),))}

    monkeypatch.setattr(hints, "_index", index)
    state = StyleHints(tmp_path, {1, 3})
    for pos, part in enumerate((1, 3)):
        path = tmp_path / f"doc/part-{part:04d}/styles.json.zst"
        path.parent.mkdir(parents=True)
        path.write_bytes(zstd.compress(json.dumps({"fonts": [part, pos]}).encode()))
        req = TranslateRequest("ab", "en", "zh-CN")
        for _ in range(2):
            assert (
                state.translate(req, lambda r: r.text.replace("a", "字，").replace("b", "词"))
                == "字，词"
            )
    assert reads == [1, 3]
    assert state.translated == {
        (1, "ab", "字，词"): [(0, 2, 0)],
        (3, "ab", "字，词"): [(2, 3, 1)],
    }
    state.release_index()
    assert not state._hints


def test_paint_requires_the_whole_run_and_does_not_duplicate_searchable_glyphs():
    regular = Glyph(10, 20, 12, 1, False, "")
    emphasized = Glyph(22, 20, 12, 2, True, "0 G")
    page = PageEmphasis()
    page.add("Target.ttf", [regular, emphasized], "0:1:7")
    stream = b"BT /Target.ttf 12 Tf 1 0 0 1 10 20 Tm <00010002> Tj ET"
    needed = {emphasized: "0:1:7"}
    for bad in (
        stream.replace(b"12 Tf", b"15 Tf"),
        stream.replace(b"Target", b"Other"),
        stream.replace(b"10 20", b"11 20"),
        stream.replace(b"0002", b"0003"),
    ):
        assert page._rewrite(bad, needed, {}) == bad and needed
    result = page._rewrite(stream, needed, {})
    assert not needed
    assert result.count(b"<0001> Tj") == result.count(b"<0002> Tj") == 1
    assert b"2 Tr 1 0 0.18 1 22.000000" in result


def test_regular_word_in_bold_paragraph_requires_an_actual_plain_run(tmp_path):
    document = {
        "fonts": [
            {"source_key": key, "name": key, "style_flags": {}} for key in ("Bold", "Regular")
        ],
        "graphic_states": [{}],
    }
    paragraph = {
        "id": 12,
        "translation_outcome": {"Translated": {}},
        "source_content": [
            {"StyledSourceText": {"style": 0, "text": "first"}},
            {"StyledSourceText": {"style": 1, "text": "second"}},
        ],
        "content": [
            {"TranslatedText": {"value": {"style": 0, "unicode": "甲乙"}}},
            {"TranslatedText": {"value": {"style": 1, "unicode": " "}}},
        ],
    }
    page = {
        "fonts": [0, 1],
        "styles": [{"font_key": key, "graphic_state": 0} for key in ("Bold", "Regular")],
        "paragraphs": [paragraph],
    }
    lost = StylePlan()
    lost.observe(document, page, 7, 1)
    assert lost.lost == {"1:7:12"}

    hints = StyleHints(tmp_path, {1})
    hints.translated[1, "firstsecond", "甲乙"] = [(1, 2, 5)]
    restored = StylePlan(hints)
    restored.observe(document, page, 7, 1)
    assert not restored.lost
    assert restored.pending[7, 12] == [("甲", Face(bold=True)), ("乙", Face())]


def _repeated_emphasis():
    document = {
        "fonts": [
            {"source_key": key, "name": key, "style_flags": {}} for key in ("Regular", "Bold")
        ],
        "graphic_states": [{}],
    }
    paragraph = {
        "id": 3,
        "style": 0,
        "translation_outcome": {"Translated": {}},
        "source_content": [
            {"StyledSourceText": {"style": style, "text": word}}
            for style, word in [(1, "first"), (0, "and"), (1, "sec"), (1, "ond")]
        ],
        "content": [
            {"StyledSourceText": {"style": 1, "text": "first"}},
            {"TranslatedText": {"value": {"style": 0, "unicode": "和"}}},
            {"TranslatedText": {"value": {"style": 1, "unicode": "第二"}}},
        ],
    }
    page = {
        "fonts": [0, 1],
        "styles": [{"font_key": key, "graphic_state": 0} for key in ("Regular", "Bold")],
        "paragraphs": [paragraph],
    }
    return document, page, paragraph


def test_repeated_emphasis_requires_each_separated_run_even_with_a_retained_word():
    document, page, paragraph = _repeated_emphasis()
    intact = StylePlan()
    intact.observe(document, page, 1, 0)
    assert not intact.lost
    assert intact.pending[1, 3] == [
        ("和", Face()),
        ("第", Face(bold=True)),
        ("二", Face(bold=True)),
    ]
    paragraph["content"][-1]["TranslatedText"]["value"]["style"] = 0
    damaged = StylePlan()
    damaged.observe(document, page, 1, 0)
    assert damaged.lost == {"0:1:3"}


@pytest.mark.parametrize("bad", [-1, False, 0.0])
def test_invalid_font_style_and_graphics_references_never_alias_valid_entries(bad):
    document, page, paragraph = _repeated_emphasis()
    with pytest.raises(ValueError):
        fill_color(document, bad)
    with pytest.raises(ValueError):
        StylePlan().observe(document, {**page, "fonts": [0, 1, bad]}, 1, 0)
    paragraph["content"][1]["TranslatedText"]["value"]["style"] = bad
    with pytest.raises(ValueError):
        StylePlan().observe(document, page, 1, 0)


def test_missing_paragraph_default_does_not_hide_run_styles():
    document, page, paragraph = _repeated_emphasis()
    paragraph["style"] = None
    plan = StylePlan()
    plan.observe(document, page, 1, 0)
    assert not plan.lost
    paragraph["content"] = paragraph["source_content"]
    assert _index({**document, "pages": [page]}, {})["firstandsecond"].ranges == (
        (0, 5),
        (8, 11),
        (11, 14),
    )


@pytest.mark.parametrize(
    ("offset", "ids"), [(False, [3]), (-1, [3]), (2, [3]), (0, [3.0]), (0, [3, 3])]
)
def test_ambiguous_layout_never_matches_a_pending_paragraph(offset, ids):
    plan = StylePlan()
    plan.pending[1, 3] = [("A", Face(bold=True))]
    page = {"page_number": offset, "paragraphs": [{"id": key, "content": []} for key in ids]}
    with pytest.raises(ValueError):
        plan.layout({"pages": [page]}, 0, 2, None)


def test_duplicate_typeset_pages_are_not_proof_of_style_alignment():
    page = {"page_number": 0, "paragraphs": []}
    with pytest.raises(ValueError):
        StylePlan().layout({"pages": [page, page]}, 0, 0, None)


def test_matching_text_with_different_native_tags_never_shares_extra_ranges(tmp_path):
    document, page, paragraph = _repeated_emphasis()
    hints = StyleHints(tmp_path, {0})
    paragraph["content"][-1]["TranslatedText"]["value"]["style"] = 0
    original = "firstandsecond"
    marked = "<style id='1'>first</style>和<style id='2'>第二</style>"
    paragraph["unicode"] = hints._unmark(0, (original, {"2": 8}), marked)
    assert paragraph["unicode"] == "<style id='1'>first</style>和第二"
    assert hints._unmark(0, (original, {"1": 0}), marked) == "first和<style id='2'>第二</style>"
    restored = StylePlan(hints)
    restored.observe(document, page, 1, 0)
    assert not restored.lost
    assert restored.pending[1, 3][-1] == ("二", Face(bold=True))


def test_conflicting_supplemental_boundaries_are_reported_instead_of_guessed(tmp_path):
    document, page, paragraph = _repeated_emphasis()
    hints = StyleHints(tmp_path, {0})
    for reply in ("first和<style id='1'>第二</style>", "first<style id='1'>和第二</style>"):
        paragraph["unicode"] = hints._unmark(0, ("firstandsecond", {"1": 8}), reply)
    plan = StylePlan(hints)
    plan.observe(document, page, 1, 0)
    assert plan.lost == {"0:1:3"}


def test_copy_mapping_keeps_compatibility_characters_and_surrogate_pairs():
    chars = {i: chr(i + 65) for i in range(101)}
    chars.update({201: "量", 202: "量", 203: "𠀀"})
    cmap = _to_unicode(chars)
    assert cmap.count(b"beginbfchar") == 2
    for gid, char in chars.items():
        assert f"<{gid:04X}> <{char.encode('utf-16-be').hex()}>".encode() in cmap
