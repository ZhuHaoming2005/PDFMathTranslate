"""Use a matching offline typeface for a run the native writer merged into its neighbours."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import batched
from typing import Any

from .traits import Face

# Only siblings of the target families shipped by the pinned engine are eligible.
_FAMILY = re.compile(
    r"(SourceHan(?:Sans|Serif)(?:CN|TW|HK|JP|KR)|NotoSans|NotoSerif|GoNotoKurrent)"
    r"-(Regular|Bold|Italic|BoldItalic)\.ttf"
)


@dataclass(frozen=True, slots=True)
class Replacement:
    name: str
    gid: int


def _to_unicode(chars: dict[int, str]) -> bytes:
    # Multiple Unicode characters may have the same outline (e.g. 量 and
    # U+F97E). A reverse lookup in the font can silently change copied text.
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin begincmap",
        "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    for block in batched(sorted(chars.items()), 100):
        lines.append(f"{len(block)} beginbfchar")
        lines.extend(f"<{gid:04X}> <{char.encode('utf-16-be').hex()}>" for gid, char in block)
        lines.append("endbfchar")
    lines.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    return "\n".join(lines).encode("ascii")


class TargetFonts:
    def __init__(self):
        self._fonts: dict[str, Any] = {}
        self._chars: dict[str, dict[int, str]] = defaultdict(dict)

    def choose(self, name: str, face: Face, char: str) -> Replacement | None:
        match = _FAMILY.fullmatch(name)
        if not match or len(char) != 1:
            return None
        family = match[1]
        italic = face.italic and family in {"NotoSans", "NotoSerif"}
        weight = ("Bold" if face.bold else "") + ("Italic" if italic else "")
        filename = f"{family}-{weight or 'Regular'}.ttf"
        if filename == name:
            return None
        if filename not in self._fonts:
            import pymupdf
            from babeldoc.const import CACHE_FOLDER

            path = CACHE_FOLDER / "fonts" / filename
            self._fonts[filename] = pymupdf.Font(fontfile=str(path)) if path.is_file() else None
        font = self._fonts[filename]
        if (
            font
            and (gid := font.has_glyph(ord(char)))
            and self._chars[filename].setdefault(gid, char) == char
        ):
            return Replacement(filename, gid)
        return None

    def embed(self, pdf) -> dict[str, int]:
        """Subset in isolation. Never re-subset source or engine fonts in the output."""
        import pymupdf
        from pymupdf import mupdf

        if not self._chars:
            return {}
        target = mupdf.PdfDocument(pdf.this)
        refs = {}
        with pymupdf.open() as scratch:
            page = scratch.new_page()
            for i, (name, chars) in enumerate(self._chars.items()):
                refs[name] = page.insert_font(fontname=f"F{i}", fontbuffer=self._fonts[name].buffer)
                # MuPDF retains the original glyph IDs when subsetting.
                page.insert_text((10, 20), "".join(chars.values()), fontname=f"F{i}", fontsize=1)
            scratch.subset_fonts()
            for name, xref in refs.items():
                _, stream = scratch.xref_get_key(xref, "ToUnicode")
                scratch.update_stream(int(stream.split()[0]), _to_unicode(self._chars[name]))
            source = mupdf.PdfDocument(scratch.this)
            return {
                name: mupdf.pdf_to_num(
                    mupdf.pdf_graft_object(target, mupdf.pdf_new_indirect(source, xref, 0))
                )
                for name, xref in refs.items()
            }


def register_font(pdf, owner: int, xref: int) -> str:
    """Page and Form resources may each be direct or indirect dictionaries."""
    path = ""
    for key in ("Resources", "Font"):
        kind, value = pdf.xref_get_key(owner, path + key)
        if kind == "xref":
            owner, path = int(value.split()[0]), ""
        else:
            path += key + "/"
    alias = f"PdfTrans{xref}"
    ref = f"{xref} 0 R"
    while True:
        kind, value = pdf.xref_get_key(owner, path + alias)
        if kind == "null":
            pdf.xref_set_key(owner, path + alias, ref)
            return alias
        if value == ref:
            return alias
        alias += "X"
