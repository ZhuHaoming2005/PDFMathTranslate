"""Common checks for real PDF translation by installed applications."""

from tests.mock_server import Scenario, translated


def localize_styles(text: str) -> str:
    # Replace the run itself so the native unchanged-text shortcut cannot hide
    # a lost target-language face. Normalize quotes as some providers do.
    return (
        text.replace("Measuring energy", "测量能量")
        .replace("The change of ", "测量结果显示，")
        .replace("energy in this experiment", "本次实验中的能量")
        .replace(" is significant.", "变化显著。")
        .replace("The relation between mass and energy is", "质量与能量的关系为")
        .replace("in the proper reference frame.", "在相应的参考系中成立。")
        .replace("'", '"')
    )


def _translate(text: str) -> str:
    phrases = ("Measuring energy", "energy in this experiment", "The relation between mass")
    return localize_styles(text) if any(phrase in text for phrase in phrases) else translated(text)


def fixture_scenario() -> Scenario:
    scenario = Scenario()
    scenario.translate = _translate
    return scenario


def verify_localized(page) -> int:
    import pymupdf

    phrase = "本次实验中的能量"
    matches = page.search_for(phrase)
    assert len(matches) == 5
    spans = [
        s
        for b in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_COLLECT_STYLES)[
            "blocks"
        ]
        for line in b.get("lines", [])
        for s in line["spans"]
        if phrase in s["text"]
    ]
    assert [s["color"] for s in spans] == [0xC21A1A, 0x0073CC, 0x8500CC, 0xE00000, 0]
    for i, span in enumerate(spans):
        bold = bool(span["flags"] & pymupdf.TEXT_FONT_BOLD or span["char_flags"] & 32)
        slope = pymupdf.Rect(span["bbox"]).width > len(phrase) * span["size"] * 1.01
        assert bold == (i in (0, 2, 4)) and slope == (i in (1, 4))
    return len(matches)


def repeated_lines(path):
    """The single-line detection can cut 'first' in two on the fourth row."""
    import pymupdf

    red, blue = (0.78, 0.08, 0.13), (0, 0.35, 0.88)
    black = (0, 0, 0)
    normal, bold, italic = ("tiro", black), ("tibo", black), ("tiit", black)
    rows = [
        (normal, ("tibo", red), ("tiit", blue)),
        (normal, ("tiit", blue), ("tibo", red)),
        (normal, ("tibi", black), italic),
        (normal, ("tiro", (0.48,)), ("hebo", (0.89, 0, 0.73, 0.2))),
        (normal, normal, ("hebi", blue)),
        (normal, ("hebo", red), normal),
        (normal, normal, normal),
        (bold, normal, ("tiit", red)),
        (italic, bold, normal),
    ]
    words = ("The ", "first sample", " and ", "second sample", " show similar characteristics.")
    with pymupdf.open() as doc:
        for group in (rows, rows[::-1]):
            page = doc.new_page(width=680, height=810)
            page.insert_text((42, 54), "Exploring different colors", fontname="hebo", fontsize=19)
            for i, (body, first, second) in enumerate(group):
                x = 42.0
                styles = (body, first, body, second, body)
                for text, (font, color) in zip(words, styles, strict=True):
                    page.insert_text(
                        (x, 118 + i * 72), text, fontname=font, fontsize=16, color=color
                    )
                    x += pymupdf.get_text_length(text, fontname=font, fontsize=16)
        doc.save(path, no_new_id=True)


def translate_samples(text: str) -> str:
    return (
        text.replace("Exploring different colors", "考察不同颜色")
        .replace("The ", "本次实验的")
        .replace("first sample", "第一份样品")
        .replace(" and ", "和")
        .replace("second sample", "第二份样品")
        .replace(" show similar characteristics.", "呈现相似的特征。")
    )
