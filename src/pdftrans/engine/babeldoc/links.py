"""Restore page-local GoTo annotations after splitting or reordering a PDF."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

from pdftrans.engine.models import PageMapping

from .compatibility.annotations import LINK_ERRORS, Destination, Link, read_links, reconcile_links


def _display(page):
    """Map raw PDF coordinates to the displayed, cropped page."""
    import pymupdf

    if not page.rotation:
        return page.transformation_matrix
    # With /Rotate, Page.transformation_matrix omits the crop offset.
    crop = page.cropbox
    transform = pymupdf.Matrix(1, 0, 0, -1, -crop.x0, page.mediabox.y1 - crop.y0)
    return transform * page.rotation_matrix


def _point(matrix, x: float | None, y: float | None):
    """Transform optional axes independently, including quarter-turn rotations."""
    import pymupdf

    projected = pymupdf.Point(x or 0, y or 0) * matrix
    missing_x = (x is None and matrix.a) or (y is None and matrix.c)
    missing_y = (x is None and matrix.b) or (y is None and matrix.d)
    return None if missing_x else projected.x, None if missing_y else projected.y


class _Placement:
    def __init__(self, source, output, side: str):
        import pymupdf

        self.source = _display(source)
        self.paired = side != "full"
        shift = output.rect.width / 2 if side == "right" else 0
        self.output = pymupdf.Matrix(1, 0, 0, 1, shift, 0) * ~_display(output)
        self.matrix = self.source * self.output

    def rect(self, coords) -> tuple[float, ...]:
        import pymupdf

        rect = pymupdf.Rect(coords).normalize() * self.matrix
        if rect.is_empty or rect.is_infinite:
            raise ValueError("invalid link rectangle")
        return tuple(rect)

    def destination(self, dest: Destination, page: int) -> Destination:
        mode, args = dest.mode, dest.args
        if mode == "XYZ":
            x, y, zoom = args
            if self.paired:
                # An unspecified displayed x must still stay on the clicked half.
                x, y = _point(self.source, x, y)
                x, y = _point(self.output, x if x is not None else 0, y)
            else:
                x, y = _point(self.matrix, x, y)
            return Destination(page, mode, (x, y, zoom))
        if mode == "FitR":
            return Destination(page, mode, self.rect(args))
        if args:
            # FitH/FitBH use top. FitV/FitBV use left. The axes swap when
            # the source rotation has been flattened by a quarter turn.
            horizontal = mode.endswith("H")
            x, y = _point(
                self.matrix, None if horizontal else args[0], args[0] if horizontal else None
            )
            if not self.matrix.a:
                horizontal = not horizontal
                mode = mode[:-1] + ("H" if horizontal else "V")
            if self.paired and not horizontal and x is None:
                # FitV and FitBV can omit their left coordinate just like XYZ.
                x = self.output.e
            args = (y if horizontal else x,)
        return Destination(page, mode, args)


def _origins(mapping: list[PageMapping]) -> list[tuple[dict[int, int], str]]:
    # Both copies follow their own navigation chain regardless of translation_first.
    targets = {m.source_page - 1: m.artifact_page - 1 for m in mapping}
    if mapping[0].artifact_kind == "mono":
        return [(targets, "full")]
    if mapping[0].side != "full":
        return [(targets, "left"), (targets, "right")]
    return [
        ({src: page // 2 * 2 + copy for src, page in targets.items()}, "full") for copy in range(2)
    ]


def _plan_links(
    origin: int,
    links: dict[int, Link],
    chains: list[tuple[dict[int, int], str]],
    placement: Callable[[int, int, str], _Placement],
    uncertain: set[int],
    check: Callable[[], None],
) -> tuple[dict[int, list[Link]], bool]:
    desired: dict[int, list[Link]] = {}
    incomplete = False
    for pages, side in chains:
        output = pages[origin]
        entries = desired.setdefault(output, [])
        start = placement(origin, output, side)
        for i, link in enumerate(links.values()):
            if i % 32 == 0:
                check()
            target = link.target
            if isinstance(target, Destination):
                if target.page + 1 in uncertain:
                    incomplete = True
                    continue
                if target.page not in pages:
                    continue  # only_selected intentionally omitted that page.
                page = pages[target.page]
                target = placement(target.page, page, side).destination(target, page)
            entries.append(Link(start.rect(link.rect), target))
    return desired, incomplete


def restore_links(
    source,
    pdf,
    mapping: list[PageMapping],
    uncertain: set[int],
    check: Callable[[], None],
) -> list[int]:
    """Plan the complete set for each physical page before replacing any links."""
    from pymupdf import mupdf

    chains = _origins(mapping)

    @lru_cache(maxsize=512)
    def placement(origin: int, output: int, side: str):
        return _Placement(source[origin], pdf[output], side)

    skipped = set()
    for origin in chains[0][0]:
        check()
        if origin + 1 in uncertain:
            continue
        try:
            links, incomplete = read_links(source, origin, check)
            if incomplete:
                skipped.add(origin + 1)
            if not links:
                continue
            desired, missing = _plan_links(origin, links, chains, placement, uncertain, check)
            if missing:
                skipped.add(origin + 1)
            local = any(isinstance(link.target, Destination) for link in links.values())
            for index, entries in desired.items():
                if reconcile_links(pdf, index, entries, local and origin + 1 not in skipped, check):
                    skipped.add(origin + 1)
        except (*LINK_ERRORS, mupdf.FzErrorBase):
            # A malformed optional annotation must not discard a usable PDF.
            skipped.add(origin + 1)
    return sorted(skipped)
