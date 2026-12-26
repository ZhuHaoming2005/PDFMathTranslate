"""Lossless PDF destination arrays for the pinned MuPDF bridge.

Page.get_links flattens Fit modes into points, drops zoom, and maps null
coordinates to NaN. Keep those distinctions until the final placement.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Destination:
    page: int
    mode: str
    args: tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class Link:
    rect: tuple[float, ...]
    target: Destination | str


_ARITY = {"XYZ": 3, "Fit": 0, "FitB": 0, "FitH": 1, "FitV": 1, "FitBH": 1, "FitBV": 1, "FitR": 4}
LINK_ERRORS = (KeyError, IndexError, RuntimeError, TypeError, ValueError, OverflowError)


def _coordinates(array, start: int, count: int, nullable: bool) -> tuple[float | None, ...]:
    from pymupdf import mupdf as m

    if m.pdf_array_len(array) != start + count:
        raise ValueError("invalid coordinate count")
    values = []
    for i in range(start, start + count):
        arg = m.pdf_array_get(array, i)
        if nullable and m.pdf_is_null(arg):
            values.append(None)
        elif m.pdf_is_number(arg) and math.isfinite(value := m.pdf_to_real(arg)):
            values.append(value)
        else:
            raise ValueError("invalid link coordinate")
    # Invalid source rectangles are a per-annotation problem. Detect them
    # here so they never abort placement of the other links on this page.
    if count == 4 and (values[0] == values[2] or values[1] == values[3]):
        raise ValueError("empty link rectangle")
    return tuple(values)


def _destination(doc, dest) -> Destination:
    from pymupdf import mupdf as m

    if m.pdf_is_name(dest) or m.pdf_is_string(dest):
        dest = m.pdf_lookup_dest(doc, dest)
    if m.pdf_is_dict(dest):
        dest = m.pdf_dict_gets(dest, "D")
    if not m.pdf_is_array(dest):
        raise ValueError("unresolved destination")
    page = m.pdf_lookup_page_number(doc, m.pdf_array_get(dest, 0))
    mode = m.pdf_to_name(m.pdf_array_get(dest, 1))
    args = _coordinates(dest, 2, _ARITY[mode], mode != "FitR")
    if page < 0:
        raise ValueError("invalid target page")
    return Destination(page, mode, args)


def _read(doc, item) -> Link | None:
    from pymupdf import mupdf as m

    if m.pdf_to_name(m.pdf_dict_gets(item, "Subtype")) != "Link":
        return None
    action = m.pdf_dict_gets(item, "A")
    kind = m.pdf_to_name(m.pdf_dict_gets(action, "S"))
    target: Destination | str
    if kind == "URI":
        uri = m.pdf_to_text_string(m.pdf_dict_gets(action, "URI"))
        if not isinstance(uri, str) or not uri.lower().startswith(
            ("https://", "http://", "mailto:")
        ):
            return None
        target = uri
    elif kind == "GoTo":
        target = _destination(doc, m.pdf_dict_gets(action, "D"))
    elif not m.pdf_is_null(dest := m.pdf_dict_gets(item, "Dest")):
        target = _destination(doc, dest)
    else:
        return None
    rect = _coordinates(m.pdf_dict_gets(item, "Rect"), 0, 4, False)
    return Link(tuple(v for v in rect if v is not None), target)


def _items(annots, check: Callable[[], None]) -> Iterator[tuple[int, object]]:
    from pymupdf import mupdf as m

    for i in range(m.pdf_array_len(annots)):
        if i % 32 == 0:
            check()
        yield i, m.pdf_array_get(annots, i)


def read_links(pdf, index: int, check: Callable[[], None]) -> tuple[dict[int, Link], bool]:
    from pymupdf import mupdf as m

    doc = m.PdfDocument(pdf.this)
    annots = m.pdf_dict_gets(m.pdf_lookup_page_obj(doc, index), "Annots")
    links = {}
    incomplete = False
    for i, item in _items(annots, check):
        try:
            if link := _read(doc, item):
                links[i] = link
        except (*LINK_ERRORS, m.FzErrorBase):
            incomplete = True
    return links, incomplete


def _array(doc, values, *, dest: Destination | None = None):
    from pymupdf import mupdf as m

    array = m.pdf_new_array(doc, len(values) + (2 if dest else 0))
    if dest:
        m.pdf_array_push(array, m.pdf_lookup_page_obj(doc, dest.page))
        m.pdf_array_push_name(array, dest.mode)
    for number in values:
        if number is None:
            m.pdf_array_push(array, m.PDF_NULL)
        elif math.isfinite(number):
            m.pdf_array_push_real(array, number)
        else:
            raise ValueError("nonfinite link coordinate")
    return array


def _new_link(doc, link: Link):
    from pymupdf import mupdf as m

    action = m.pdf_new_dict(doc, 2)
    if isinstance(link.target, str):
        m.pdf_dict_puts(action, "S", m.pdf_new_name("URI"))
        m.pdf_dict_puts(action, "URI", m.pdf_new_text_string(link.target))
    else:
        m.pdf_dict_puts(action, "S", m.pdf_new_name("GoTo"))
        m.pdf_dict_puts(action, "D", _array(doc, link.target.args, dest=link.target))
    item = m.pdf_new_dict(doc, 5)
    m.pdf_dict_puts(item, "Type", m.pdf_new_name("Annot"))
    m.pdf_dict_puts(item, "Subtype", m.pdf_new_name("Link"))
    m.pdf_dict_puts(item, "A", action)
    m.pdf_dict_puts(item, "Rect", _array(doc, link.rect))
    m.pdf_dict_puts(item, "Border", _array(doc, (0, 0, 0)))
    return m.pdf_add_object(doc, item)


def reconcile_links(
    pdf, index: int, desired: list[Link], replace_local: bool, check: Callable[[], None]
) -> bool:
    """Swap the page array once. Keep matching objects, URIs and non-link annotations."""
    from pymupdf import mupdf as m

    existing, incomplete = read_links(pdf, index, check)
    needed = Counter(desired)
    remove = set()
    for n, (i, link) in enumerate(existing.items()):
        if n % 32 == 0:
            check()
        if needed[link]:
            needed[link] -= 1
        elif replace_local and not incomplete and isinstance(link.target, Destination):
            remove.add(i)
    if not remove and not needed.total():
        return incomplete
    doc = m.PdfDocument(pdf.this)
    page = m.pdf_lookup_page_obj(doc, index)
    annots = m.pdf_dict_gets(page, "Annots")
    result = m.pdf_new_array(doc, m.pdf_array_len(annots) + needed.total())
    for i, item in _items(annots, check):
        if i not in remove:
            m.pdf_array_push(result, item)
    for i, link in enumerate(needed.elements()):
        if i % 32 == 0:
            check()
        m.pdf_array_push(result, _new_link(doc, link))
    check()
    m.pdf_dict_puts(page, "Annots", result)
    return incomplete
