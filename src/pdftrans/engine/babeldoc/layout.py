"""Check word boundaries against the PDF text layer before and after layout detection."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from contextlib import closing
from itertools import groupby, pairwise
from operator import itemgetter


class SourceWords:
    """Keep evidence of actual word spaces, without retaining the PDF or its glyphs."""

    def __init__(self, words):
        self.breaks: list[int] = []
        pieces: list[str] = []
        length = 0
        previous = None
        for word in words:
            value = "".join(unicodedata.normalize("NFKC", word[4]).split())
            if previous and previous[5:7] == word[5:7]:
                height = previous[3] - previous[1]
                gap = word[0] - previous[2]
                # Only ordinary spaces between alphabetic words on the same line.
                # Do not infer spaces from tracking, isolated letters or table gaps.
                if 0 < 0.15 * height <= gap <= 0.8 * height and re.fullmatch(
                    "[a-zA-Z]{4}", pieces[-1][-2:] + value[:2]
                ):
                    self.breaks.append(length)
            pieces.append(value)
            length += len(value)
            previous = word
        self.text = "".join(pieces)

    def gaps(self, paragraph: str) -> frozenset[int]:
        """Require the entire normalized paragraph to match exactly once on its page."""
        if not self.breaks:
            return frozenset()
        start = self.text.find(paragraph)
        if start < 0 or self.text.find(paragraph, start + 1) >= 0:
            return frozenset()
        lo = bisect_right(self.breaks, start + 1)
        hi = bisect_left(self.breaks, start + len(paragraph) - 1)
        return frozenset(i - start for i in self.breaks[lo:hi])


def _align_lines(words, layout, width: float) -> None:
    # MuPDF supplies bounding boxes followed by text, block, line and word number.
    # Use the PDF's own grouping. Never join separate lines based on proximity.
    boxes = [(box, tuple(map(float, box.xyxy))) for box in layout.boxes]
    for _, rows in groupby(words, itemgetter(5, 6)):
        line = list(rows)
        if len(line) < 3:
            continue
        left, top, _, bottom = line[0][:4]
        right = line[-1][2]
        height = bottom - top
        center = (top + bottom) / 2
        if height <= 0 or any(
            b[0] <= a[0]
            # A run-in label such as “Keywords:” can have a wider separating space.
            or b[0] - a[2] > height * (1.0 if a[4].endswith(":") else 0.6)
            or not b[1] < center < b[3]
            for a, b in pairwise(line)
        ):
            continue

        # A second detection could be a column, figure or formula. Leave it alone.
        hits = [
            (box, rect)
            for box, rect in boxes
            if rect[1] < bottom and top < rect[3] and rect[0] < right and left < rect[2]
        ]
        if len(hits) != 1:
            continue
        box, (x, y, end, limit) = hits[0]
        if layout.names[box.cls] != "plain text" or not y < center < limit:
            continue
        # Only extend a box that already covers most of this single line.
        overlap = min(end, right) - max(x, left)
        if (
            limit - y > 1.5 * height
            or overlap < 0.8 * (right - left)
            or max(x - left, right - end) > 3 * height
        ):
            continue
        if any(
            a + 1 < edge < b - 1
            for a, _, b, _, text, *_ in line
            if len(text) > 1
            for edge in (x, end)
        ):
            box.xyxy[0] = min(x, max(0, left - 1))
            box.xyxy[2] = max(end, min(width, right + 1))


class AlignedLayout:
    """Adapt the 0.8.2 ONNX callback without replacing or mutating the shared model."""

    def __init__(self, model, originals: dict[int, SourceWords] | None = None):
        self._model = model
        self._originals = originals

    def handle_document(self, pages, pdf, config, save_debug_image):
        if self._originals is not None:
            self._originals.clear()
        source = self._model.handle_document(pages, pdf, config, save_debug_image)
        with closing(source):
            for page, layout in source:
                with self._model.lock:
                    original = pdf[page.page_number]
                    if not original.rotation and original.cropbox == original.mediabox:
                        words = original.get_text("words")
                        _align_lines(words, layout, original.rect.width)
                        if self._originals is not None:
                            self._originals[page.page_number] = SourceWords(words)
                yield page, layout
