from types import SimpleNamespace

import pymupdf
import pytest

from pdftrans.engine.babeldoc.rich_text.layout import SourceWords, _align_lines


def _layout(rect, label="plain text"):
    box = SimpleNamespace(xyxy=list(rect), cls=0)
    return SimpleNamespace(boxes=[box], names={0: label})


def _words():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((42, 90), "The first sample and second sample differ.", fontsize=14)
        return page.get_text("words")


@pytest.mark.parametrize("edge", ["left", "right"])
def test_model_cut_through_a_word_preserves_its_whole_line(edge):
    words = _words()
    left, top, right, bottom = words[0][0], words[0][1], words[-1][2], words[0][3]
    x = words[1][0] + 3 if edge == "left" else left - 2
    end = words[-1][2] - 4 if edge == "right" else right + 2
    result = _layout((x, top, end, bottom))
    _align_lines(words, result, 500)
    x, y, end, limit = result.boxes[0].xyxy
    assert x < left and end > right
    assert (y, limit) == (top, bottom)


@pytest.mark.parametrize("case", ["table", "wrapped", "formula", "gap", "column", "separate"])
def test_ambiguous_or_uncut_layout_keeps_native_bounds(case):
    words = _words()
    top, bottom = words[0][1], words[0][3]
    x = words[1][0] + 3
    if case == "gap":
        x = (words[0][2] + words[1][0]) / 2
    if case == "column":
        words[0] = (0, top, 20, bottom, *words[0][4:])
    if case == "separate":
        words[0] = (*words[0][:6], 1, 0)
        words[1] = (*words[1][:6], 1, 1)
    end = bottom + 30 if case == "wrapped" else bottom
    rect = [x, top, words[-1][2] + 2, end]
    result = _layout(rect, "table" if case == "table" else "plain text")
    if case == "formula":
        result.names[1] = "isolate_formula"
        result.boxes.append(SimpleNamespace(xyxy=[42, top, x, bottom], cls=1))
    _align_lines(words, result, 500)
    assert result.boxes[0].xyxy == rect


def test_run_in_label_can_have_a_wider_space_without_joining_columns():
    # A label that starts outside the box was being translated as “Ke” + “ywords:”.
    rect = [126, 367, 498, 380]
    for label, gap, adjust in (
        ("Keywords:", 6.2, True),
        ("Keywords", 6.2, False),
        ("A:", 12, False),
    ):
        words = [
            (110, 368, 156, 378, label, 6, 0, 0),
            (156 + gap, 368, 193, 378, "Python,", 6, 0, 1),
            (195, 368, 499, 378, "data", 6, 0, 2),
        ]
        result = _layout(rect)
        _align_lines(words, result, 612)
        assert result.boxes[0].xyxy == ([109, 367, 500, 380] if adjust else rect)


def test_text_layer_spaces_require_unique_identical_words_on_one_line():
    words = [
        (90, 20, 131, 30, "University", 0, 0, 0),
        (134, 20, 142, 30, "of", 0, 0, 1),
        (145, 20, 181, 30, "Antwerp", 0, 0, 2),
    ]
    key = "UniversityofAntwerp"
    assert SourceWords(words).gaps(key) == {10, 12}
    assert not SourceWords(words * 2).gaps(key)
    assert not SourceWords(words).gaps(key + "Belgium")
    for start, line, text in ((132, 0, "of"), (147, 0, "of"), (134, 1, "of"), (134, 0, "中文")):
        next_word = (start, 20, start + 8, 30, text, 0, line, 1)
        assert not SourceWords([words[0], next_word]).gaps("University" + text)
