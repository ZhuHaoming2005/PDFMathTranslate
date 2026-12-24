"""Create the small, reproducible layout fixtures from original text and vector art."""

from pathlib import Path

import pymupdf as pdf

ROOT = Path(__file__).parent


def create_styles():
    doc = pdf.open()
    p = doc.new_page(width=600, height=740)
    p.insert_text((45, 60), "1    Measuring energy", fontsize=22, fontname="hebo")
    for i, (face, color) in enumerate(
        [
            ("tibo", (0.76, 0.1, 0.1)),
            ("tiit", (0, 0.45, 0.8)),
            ("hebo", (0.52, 0, 0.8)),
            ("tiro", (0.88, 0, 0)),
            ("hebi", (0, 0, 0)),
        ]
    ):
        start = 42
        for j, text in enumerate(
            ("The change of ", "energy in this experiment", " is significant.")
        ):
            font = face if j == 1 else "tiro"
            p.insert_text(
                (start, 135 + i * 62),
                text,
                fontname=font,
                fontsize=15,
                color=(color if j == 1 else (0, 0, 0)),
            )
            start += pdf.get_text_length(text, fontname=font, fontsize=15)
    p.insert_text(
        (48, 500), "The relation between mass and energy is", fontname="tiro", fontsize=14
    )
    p.insert_text((290, 500), " E = mc", fontname="tiit", fontsize=14)
    p.insert_text((337, 495), "2", fontname="tiro", fontsize=9)
    p.insert_text((345, 500), ", in the proper reference frame.", fontname="tiro", fontsize=14)
    doc.save(ROOT / "styles.pdf", no_new_id=True)
    doc.close()


def create():
    create_styles()
    doc = pdf.open()
    toc = []
    for number, title in enumerate(["Fluid motion", "Wave energy", "Heat transfer"], 1):
        page = doc.new_page(width=480, height=640)
        page.insert_text((42, 54), f"{number}   {title}", fontname="hebo", fontsize=20)
        page.insert_text(
            (42, 98), f"Section {number} examines the following physical principle.", fontsize=12
        )
        page.insert_text((42, 132), "The value of", fontname="tiro", fontsize=13)
        page.insert_text((112, 132), "energy", fontname="tibi", fontsize=13)
        page.insert_text(
            (154, 132), "depends on the state of the system.", fontname="tiro", fontsize=13
        )
        page.insert_text((188, 183), "E = mc", fontname="tiit", fontsize=18)
        page.insert_text((241, 176), "2", fontname="tiro", fontsize=11)
        page.draw_line((44, 230), (436, 230), color=(0.1, 0.45, 0.55), width=1)
        page.insert_textbox(
            (42, 248, 438, 390),
            (
                "A uniform field provides a simple reference for the experiment. "
                "The measured energy varies with temperature and pressure. "
                "Our example combines mathematical notation and styled technical terms. "
                f"Record {number} contains the observed values for {title.lower()}."
            ),
            fontname="tiro",
            fontsize=13,
            lineheight=1.4,
        )
        page.insert_text((230, 601), str(number))
        toc.append([1, title, number])
    doc.set_toc(toc)
    doc.save(ROOT / "academic.pdf", deflate=True, no_new_id=True)
    pix = doc[0].get_pixmap(matrix=pdf.Matrix(1.3, 1.3))
    scan = pdf.open()
    scanned = scan.new_page(width=480, height=640)
    scanned.insert_image(scanned.rect, pixmap=pix)
    scan.save(ROOT / "scan.pdf", deflate=True, no_new_id=True)
    doc.insert_pdf(scan, start_at=1)
    doc.save(ROOT / "mixed.pdf", deflate=True, no_new_id=True)
    scan.close()
    doc.close()
    (ROOT / "terms.csv").write_text(
        "source,target,tgt_lng\nenergy,能量,zh-CN\nfield,场,zh-CN\n", encoding="utf-8"
    )


if __name__ == "__main__":
    create()
