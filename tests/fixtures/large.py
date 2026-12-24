"""Generate a repeatable, uncompressed 40-page PDF. Never store the large file in Git."""

import random
from pathlib import Path

import pymupdf

PAGES = 40


def generate(file: Path) -> None:
    randomizer = random.Random(20261223)
    font = pymupdf.Font("helv").buffer
    with pymupdf.open() as pdf:
        for number in range(1, PAGES + 1):
            page = pdf.new_page(width=595, height=842)
            page.insert_font(fontname="Embedded", fontbuffer=font)
            page.insert_text(
                (42, 72),
                f"Laboratory field observations   /   {number:02}",
                fontsize=21,
                fontname="Embedded",
            )
            page.insert_textbox(
                (42, 100, 552, 205),
                "This is a fixed reference page for testing image and font loading. "
                "Each plate contains a different sample of the same experimental noise source.",
                fontsize=13,
                fontname="Embedded",
            )
            pixels = pymupdf.Pixmap(
                pymupdf.csRGB, 768, 640, randomizer.randbytes(768 * 640 * 3), False
            )
            page.insert_image(pymupdf.Rect(42, 210, 552, 635), pixmap=pixels)
        pdf.save(file, no_new_id=True)
