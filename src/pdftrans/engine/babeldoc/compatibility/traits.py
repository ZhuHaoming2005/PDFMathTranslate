"""Read source font traits and graphic states from the native stage schema."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .captures import stage_index


@dataclass(frozen=True, slots=True)
class Face:
    bold: bool = False
    italic: bool = False
    fill: str = ""


def paragraph_face(paragraph: dict, faces: dict[int, Face]) -> Face:
    """The paragraph default can be null even when its individual runs are styled."""
    index = paragraph.get("style")
    return Face() if index is None else faces[stage_index(index)]


def descriptor_face(doc, xref: int) -> Face:
    """Read the PDF's ForceBold and Italic flags when internal font metadata was stripped."""
    from pymupdf import mupdf

    font = mupdf.pdf_new_indirect(mupdf.PdfDocument(doc.this), xref, 0)
    descendants = mupdf.pdf_dict_gets(font, "DescendantFonts")
    if mupdf.pdf_is_array(descendants) and mupdf.pdf_array_len(descendants):
        # Type 0 composite fonts store the descriptor on the CID descendant.
        font = mupdf.pdf_array_get(descendants, 0)
    descriptor = mupdf.pdf_dict_gets(font, "FontDescriptor")

    def number(field: str) -> float:
        return mupdf.pdf_to_real(mupdf.pdf_dict_gets(descriptor, field))

    flags = int(number("Flags"))
    return Face(
        bool(flags & (1 << 18)) or number("FontWeight") >= 600,
        bool(flags & (1 << 6)) or number("ItalicAngle") != 0,
    )


def page_faces(document: dict, page: dict, descriptors: dict[str, Face]) -> dict[int, Face]:
    flags = {}
    for index in page["fonts"]:
        font = document["fonts"][stage_index(index)]
        traits = font["style_flags"] or {}
        name = font["name"] or ""
        stated = descriptors.get(name, Face())
        # TeX-produced CFF subsets often lose their internal style bits. The old
        # Nimbus Roman No9 L PostScript name for the Times-Bold face is Medi.
        ps = name.split("+")[-1]
        flags[font["source_key"]] = Face(
            stated.bold
            or bool(traits.get("bold"))
            or bool(re.search(r"Bold|NimbusRomNo9L-Medi|^CMBX\d", ps, re.I)),
            stated.italic
            or bool(traits.get("italic"))
            or bool(re.search(r"Italic|Oblique|(?:Regu|Medi|Bold)Ital$|^CMTI\d", ps, re.I)),
        )
    return {
        i: replace(
            flags.get(style["font_key"], Face()), fill=fill_color(document, style["graphic_state"])
        )
        for i, style in enumerate(page["styles"])
    }


def fill_color(document: dict, state: int) -> str:
    """Read the last effective fill, independently of the PDF's stroke colour."""
    value = document["graphic_states"][stage_index(state)]
    if not isinstance(value, dict):
        return ""
    index = value.get("Chain", {}).get("tail")
    while index is not None:
        node = document["graphic_ops"][stage_index(index)]
        op = node["op"]
        if "FillGray" in op:
            return f"{op['FillGray']:.6f} g" if op["FillGray"] else ""
        for name, channels, operator in (("FillRgb", "rgb", "rg"), ("FillCmyk", "cmyk", "k")):
            if name in op:
                if name == "FillRgb" and not any(op[name].values()):
                    return ""
                return " ".join(f"{op[name][key]:.6f}" for key in channels) + " " + operator
        if node["parent"] is not None and node["parent"] >= index:
            raise ValueError("invalid graphics state chain")
        index = node["parent"]
    return ""
