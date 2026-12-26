"""Handle gaps in native split translation without submitting excluded pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pdftrans.config.models import JobOptions
from pdftrans.translators.types import TranslationError


@dataclass(frozen=True)
class PageSelection:
    pages: set[int]
    parts: set[int]
    part_size: int
    restore: bool

    @classmethod
    def plan(cls, options: JobOptions, count: int) -> PageSelection:
        size = options.pages_per_part or count
        pages = set(options.selected_pages(count))
        parts = {(page - 1) // size for page in pages}
        # 0.8.2 raises "total_pages > 0" for a part containing no pages to
        # translate, unless it has been told to omit all unselected pages.
        has_empty_part = len(parts) < (count + size - 1) // size
        return cls(pages, parts, size, has_empty_part and not options.only_selected)


def restore_pages(
    original,
    output,
    selection: PageSelection,
    kind: Literal["mono", "dual"],
    options: JobOptions,
    check: Callable[[], None],
) -> None:
    """Insert untouched original pages at the same logical positions as a non-split run."""
    import pymupdf

    alternating = kind == "dual" and options.dual_layout == "alternating"
    copies = 2 if alternating else 1
    if output.page_count != len(selection.pages) * copies:
        raise TranslationError("page_count_mismatch")
    remaining = (original.page_count - len(selection.pages)) * copies
    for index in range(original.page_count):
        if index + 1 in selection.pages:
            continue
        check()
        if kind == "mono" or alternating:
            for _ in range(copies):
                # Keep MuPDF's resource map across insertions. A shared font
                # or image should be copied once even across disjoint ranges.
                remaining -= 1
                output.insert_pdf(
                    original,
                    from_page=index,
                    to_page=index,
                    start_at=index * copies,
                    final=not remaining,
                )
            continue
        source = original[index]
        width, height = source.rect.width, source.rect.height
        page = output.new_page(pno=index, width=2 * width, height=height)
        if source.get_contents():
            # A Form XObject does not inherit the source page's /Rotate.
            # Read its unrotated crop box and place the rotation on the form.
            rotation = source.rotation
            if rotation:
                source.set_rotation(0)
            try:
                for x in (0, width):
                    page.show_pdf_page(
                        pymupdf.Rect(x, 0, x + width, height), original, index, rotate=-rotation
                    )
            finally:
                if rotation:
                    source.set_rotation(rotation)
    output.saveIncr()
