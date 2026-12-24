"""Narrow adapter for BabelDOC 0.8.2's generated horizontal CID text operators."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby

from .subsets import Replacement, register_font

# The native writer emits absolute text matrices, up to 1024 glyphs per Tj.
# Never change other operators or a text run without matching its complete glyph IDs.
_OPERATOR = re.compile(
    rb"/(?P<font>[\w.\-]+) (?P<size>\d+(?:\.\d+)?) Tf\b"
    rb"|(?<!\S)1 0 0 1 (?P<x>-?\d+(?:\.\d+)?) (?P<y>-?\d+(?:\.\d+)?) "
    rb"Tm <(?P<ids>(?:[0-9A-F]{4}){1,1024})> Tj\b"
)


@dataclass(frozen=True, slots=True, eq=False)
class Glyph:
    x: float
    y: float
    size: float
    gid: int
    italic: bool
    stroke: str
    fill: str = ""
    replacement: Replacement | None = None

    @property
    def needs_emphasis(self) -> bool:
        return self.italic or bool(self.stroke or self.fill or self.replacement)

    def matches(self, x: float, y: float, size: float) -> bool:
        return max(abs(self.x - x), abs(self.y - y), abs(self.size - size)) < 0.00001


def _paint(glyphs: list[Glyph], aliases: dict[str, str]) -> bytes:
    commands = []

    # A sibling font can have different advances. Keep each replaced glyph at
    # its original origin, grouping only untouched advances into one Tj.
    def style(g: Glyph):
        return g.italic, g.stroke, g.fill, g if g.replacement else None

    for (italic, stroke, fill, _), group in groupby(glyphs, style):
        run = list(group)
        start = run[0]
        font = ""
        if replacement := start.replacement:
            ids = f"{replacement.gid:04X}"
            font = f"/{aliases[replacement.name]} {start.size:.6f} Tf "
        else:
            ids = "".join(f"{g.gid:04X}" for g in run)
        shear = "0.18" if italic else "0"
        text = f"1 0 {shear} 1 {start.x:.6f} {start.y:.6f} Tm <{ids}> Tj"
        if stroke or fill or font:
            # Keep the text searchable once. Isolate line width, stroke colour and
            # render mode outside the text object, restoring the previous font too.
            pen = f"{stroke} {start.size * 0.035:.6f} w 1 j" if stroke else ""
            mode = "2 Tr " if stroke else ""
            text = f"ET q {fill} {pen} BT {font}{mode}{text} ET Q BT"
        commands.append(text)
    return "\n".join(commands).encode("ascii")


def _streams(page, side: str, names: set[str]) -> set[int]:
    # Side-by-side pages contain two independent nested fullpage form XObjects.
    # The same font and text may be present in the original half.
    if side == "full":
        return set(page.get_contents())
    forms = page.get_xobjects()
    center = page.rect.width / 2
    roots = {
        xref
        for xref, _, parent, box in forms
        if not parent and ((box[0] + box[2]) / 2 < center) == (side == "left")
    }
    targets = {xref for xref, _, parent, _ in forms if parent in roots}
    return {
        parent
        for _, _, _, _, name, _, parent in page.get_fonts(full=True)
        if parent in targets and name in names
    }


class PageEmphasis:
    def __init__(self):
        self._runs: dict[tuple[bytes, int], list[tuple[list[Glyph], int]]] = defaultdict(list)
        self._required: dict[Glyph, str] = {}
        self._names: set[str] = set()

    def add(self, name: str, group: list[Glyph], paragraph: str):
        self._names.add(name)
        for index, glyph in enumerate(group):
            self._runs[name.encode(), glyph.gid].append((group, index))
            if glyph.needs_emphasis:
                self._required[glyph] = paragraph

    @property
    def paragraphs(self) -> set[str]:
        return set(self._required.values())

    def apply(self, page, side: str, fonts: dict[str, int]) -> set[str]:
        remaining = self._required.copy()
        used = {g.replacement.name for g in remaining if g.replacement}
        for xref in _streams(page, side, self._names):
            owner = page.xref if side == "full" else xref
            aliases = {name: register_font(page.parent, owner, fonts[name]) for name in used}
            data = page.parent.xref_stream(xref)
            updated = self._rewrite(data, remaining, aliases)
            if updated != data:
                page.parent.update_stream(xref, updated)
        return set(remaining.values())

    def _rewrite(self, data: bytes, remaining: dict[Glyph, str], aliases: dict[str, str]) -> bytes:
        font, size = b"", 0.0

        def replace(match: re.Match[bytes]) -> bytes:
            nonlocal font, size
            if match["font"]:
                font, size = match["font"], float(match["size"])
                return match[0]
            ids = match["ids"]
            candidates = self._runs.get((font, int(ids[:4], 16)), ())
            for group, start in candidates:
                if not group[start].matches(float(match["x"]), float(match["y"]), size):
                    continue
                run = group[start : start + len(ids) // 4]
                if not any(g in remaining for g in run):
                    continue
                if "".join(f"{g.gid:04X}" for g in run).encode() != ids:
                    continue
                for glyph in run:
                    remaining.pop(glyph, None)
                return _paint(run, aliases)
            return match[0]

        return _OPERATOR.sub(replace, data)
