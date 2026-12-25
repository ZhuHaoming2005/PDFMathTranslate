"""Compare native style runs before and after translation, then check the chosen faces.

In 0.8.2 a successful paragraph can still lose emphasis. In particular, the
script fallback for italic CJK text has neither an italic nor a bold face.
Keep only the runs that need checking, never the full document between stages.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from itertools import accumulate, groupby

from pdftrans.translators.validation import has_text

from ..compatibility.captures import stage_index, stage_pages
from ..compatibility.rendering import Glyph, PageEmphasis
from ..compatibility.subsets import TargetFonts
from ..compatibility.traits import Face, fill_color, page_faces, paragraph_face
from .hints import Range, StyleHints, source_runs

_PLAIN = Face()


def _face_counts(faces: Iterable[Face]) -> Counter[Face]:
    """Adjacent fragments can be one word split across different font subsets."""
    return Counter(face for face, _ in groupby(faces))


def _target_text(content: list, faces: dict[int, Face]) -> tuple[str, list[int | Face]]:
    # Retained words contribute to the offsets and style counts, but only
    # TranslatedText has a mutable style index and generates target glyphs.
    text = []
    styles: list[int | Face] = []
    for item in content:
        if "StyledSourceText" in item:
            value = item["StyledSourceText"]
            run = value["text"]
            styles.extend([faces[stage_index(value["style"])]] * len(run))
        elif "TranslatedText" in item:
            value = item["TranslatedText"]["value"]
            run = "".join(value["unicode"].split())
            styles.extend([stage_index(value["style"])] * len(run))
        else:
            continue
        text.append(run)
    return "".join(text), styles


def _apply_ranges(
    source: list[tuple[int, str]], styles: list[int | Face], ranges: list[Range]
) -> None:
    # Only keep one offset per source run. Retained source words already have
    # their own immutable Face, even when the marker also spans translated text.
    ends = list(accumulate(len(run) for _, run in source))
    for start, end, origin in ranges:
        style = source[bisect_right(ends, origin)][0]
        for pos in range(start, end):
            if isinstance(styles[pos], int):
                styles[pos] = style


def _rendered_glyphs(content: list) -> list[tuple[dict, dict]]:
    # The native writer emits source glyphs, formulas and gaps separately.
    glyphs = []
    for item in content:
        if "RenderedCharacter" in item:
            char = item["RenderedCharacter"]["value"]
            if glyph := char["payload"].get("RenderedGlyph"):
                glyphs.append((char, glyph))
    return glyphs


class StylePlan:
    def __init__(self, hints: StyleHints | None = None, *, rich_text: bool = True):
        self.hints = hints
        self.rich_text = rich_text
        self.text_pages: set[int] = set()
        self.pending: dict[tuple[int, int], list[tuple[str, Face]]] = {}
        self.pages: dict[int, PageEmphasis] = {}
        self.fonts = TargetFonts()
        self.lost: set[str] = set()

    def observe(self, document: dict, page: dict, number: int, part: int) -> None:
        # Forced OCR disables style repair. The resulting PDF must still contain
        # searchable text wherever the engine produced actual translated words.
        translated = [
            p for p in page["paragraphs"] if "Translated" in (p.get("translation_outcome") or {})
        ]
        if any(
            has_text(run["TranslatedText"]["value"]["unicode"])
            for paragraph in translated
            for run in paragraph.get("content", ())
            if "TranslatedText" in run
        ):
            self.text_pages.add(number)
        if not self.rich_text or not translated:
            return
        faces = page_faces(document, page, self.hints.descriptors if self.hints else {})
        for paragraph in translated:
            self._plan_paragraph(paragraph, faces, number, part)

    def _plan_paragraph(
        self, paragraph: dict, faces: dict[int, Face], number: int, part: int
    ) -> None:
        key = stage_index(paragraph["id"])
        source = source_runs(paragraph["source_content"])
        expected = _face_counts(faces[style] for style, _ in source)
        if not expected or expected.keys() == {_PLAIN}:
            return
        # Translation can move or combine connecting text. Require the
        # body face once and every distinct run that contrasts with it.
        body = paragraph_face(paragraph, faces)
        if body in expected:
            expected[body] = 1
        text, styles = _target_text(paragraph["content"], faces)
        if self.hints and self.hints.translated:
            plain = "".join(run for _, run in source)
            extra = self.hints.ranges_for(part, plain, text, paragraph.get("unicode"))
            if extra is None:
                self.lost.add(f"{part}:{number}:{key}")
            elif extra:
                _apply_ranges(source, styles, extra)
        retained = _face_counts(faces[i] if isinstance(i, int) else i for i in styles)
        if not expected <= retained:
            self.lost.add(f"{part}:{number}:{key}")
        wanted = [(c, faces[i]) for c, i in zip(text, styles, strict=True) if isinstance(i, int)]
        if wanted:
            self.pending[number, key] = wanted

    def layout(self, document: dict, part: int, part_size: int, check: Callable | None) -> None:
        """Match by part, page, paragraph and exact character order. Never guess by word."""
        for number, page in stage_pages(document, part, part_size).items():
            if check:
                check()
            paragraphs = {stage_index(p["id"]): p for p in page["paragraphs"]}
            if len(paragraphs) != len(page["paragraphs"]):
                raise ValueError("duplicate layout paragraph")
            for key, paragraph in paragraphs.items():
                runs = self.pending.pop((number, key), None)
                if not runs:
                    continue
                identifier = f"{part}:{number}:{key}"
                if not self._match(document, page, paragraph, runs, number, identifier):
                    self.lost.add(identifier)
        self.lost.update(f"{part}:{number}:{key}" for number, key in self.pending)
        self.pending.clear()

    def _match(self, document, page, paragraph, wanted, number, identifier) -> bool:
        glyphs = _rendered_glyphs(paragraph["content"])
        if [g["char_unicode"] for _, g in glyphs if not g["char_unicode"].isspace()] != [
            c for c, _ in wanted
        ]:
            return False
        faces = iter(face for _, face in wanted)
        groups: dict[str, list[Glyph]] = defaultdict(list)
        for char, glyph in glyphs:
            char_text = glyph["char_unicode"]
            space = char_text.isspace()
            face = _PLAIN if space else next(faces)
            style = page["styles"][stage_index(char["style"])]
            name = style["font_key"]
            replacement = None if space else self.fonts.choose(name, face, char_text)
            actual = replacement.name if replacement else name
            bold = face.bold and "Bold" not in actual
            slanted = "Italic" in actual or "Oblique" in actual
            italic = face.italic and not slanted
            if not space and (
                ("Bold" in actual and not face.bold) or (slanted and not face.italic)
            ):
                self.lost.add(identifier)
            fill = ""
            if not space and face.fill != fill_color(document, style["graphic_state"]):
                fill = face.fill or "0 g"
            if char["vertical"] or glyph["scope"] != "PageMainStream":
                if bold or italic or fill or replacement:
                    return False
                continue
            box = char["bounding_box"]
            groups[name].append(
                Glyph(
                    box["x"],
                    box["y"],
                    style["font_size"],
                    glyph["gid"],
                    italic,
                    (face.fill.upper() or "0 G") if bold else "",
                    fill,
                    replacement,
                )
            )
        for name, group in groups.items():
            if any(g.needs_emphasis for g in group):
                self.pages.setdefault(number, PageEmphasis()).add(name, group, identifier)
        return True
