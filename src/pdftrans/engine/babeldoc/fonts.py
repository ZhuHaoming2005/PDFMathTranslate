"""Preserve built-in PDF font traits when creating the native engine's working copy."""

from __future__ import annotations


def _widths(doc, xref: int) -> str | None:
    """Reuse the actual advances for all 256 codes in this simple Type 1 font.

    PDF WinAnsi and MacRoman have different glyphs and missing-code widths
    from the Python codecs. MuPDF also resolves Encoding/Differences here.
    """
    from pymupdf import mupdf

    document = mupdf.PdfDocument(doc.this)
    ref = mupdf.pdf_new_indirect(document, xref, 0)
    try:
        # The low-level binding returns an owned reference with no Python finalizer.
        font = mupdf.ll_pdf_load_font(document.m_internal, None, ref.m_internal)
        if not font:
            return None
        try:
            widths = [str(mupdf.ll_pdf_lookup_hmtx(font, i).w) for i in range(256)]
        finally:
            mupdf.ll_pdf_drop_font(font)
    except mupdf.FzErrorBase:
        return None
    return "[" + " ".join(widths) + "]"


def _descriptor(doc, name: str, font) -> int:
    # Embed the same Type 1 CFF program MuPDF uses for the unembedded Base 14 face.
    program = doc.get_new_xref()
    doc.update_object(program, "<< /Subtype /Type1C >>")
    doc.update_stream(program, font.buffer)
    descriptor = doc.get_new_xref()
    flags = (
        32 | int(font.is_monospaced) | (2 if font.is_serif else 0) | (64 if font.is_italic else 0)
    )
    box = font.bbox
    bounds = " ".join(str(round(x * 1000)) for x in (box.x0, box.y0, box.x1, box.y1))
    doc.update_object(
        descriptor,
        f"<< /Type /FontDescriptor /FontName /{name} /Flags {flags} /FontBBox [{bounds}] "
        f"/Ascent {round(font.ascender * 1000)} /Descent {round(font.descender * 1000)} "
        f"/CapHeight {round(font.glyph_bbox(72).y1 * 1000)} /StemV {120 if font.is_bold else 80} "
        f"/ItalicAngle {-12 if font.is_italic else 0} /FontFile3 {program} 0 R >>",
    )
    return descriptor


def embed_emphasis(doc, refs: dict[int, str]) -> bool:
    """0.8.2 otherwise marks all unembedded fonts as regular before comparing styles."""
    import pymupdf

    descriptors: dict[str, int] = {}
    for xref, name in refs.items():
        if not xref or name not in pymupdf.Base14_fontnames:
            continue
        font = pymupdf.Font(fontname=name)
        if not (font.is_bold or font.is_italic) or not (font.flags or {}).get("embed"):
            continue
        if doc.xref_get_key(xref, "Widths")[0] == "null":
            widths = _widths(doc, xref)
            if not widths:
                continue
            doc.xref_set_key(xref, "FirstChar", "0")
            doc.xref_set_key(xref, "LastChar", "255")
            doc.xref_set_key(xref, "Widths", widths)
        if name not in descriptors:
            descriptors[name] = _descriptor(doc, name, font)
        doc.xref_set_key(xref, "FontDescriptor", f"{descriptors[name]} 0 R")
    return bool(descriptors)
