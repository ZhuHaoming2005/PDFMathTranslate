import pytest

from pdftrans.config.models import JobOptions
from pdftrans.engine.babeldoc.links import restore_links
from pdftrans.engine.babeldoc.selection import PageSelection, restore_pages
from pdftrans.engine.babeldoc.verifier import page_mapping


def _destinations(pdf, doc, specs):
    doc.new_page(width=400, height=600)
    doc.new_page(width=540, height=780)
    page = doc[0]
    for i in range(len(specs)):
        page.insert_link(
            {
                "kind": pdf.LINK_GOTO,
                "from": pdf.Rect(10, 10 + i * 20, 90, 25 + i * 20),
                "page": 1,
                "to": pdf.Point(45, 80),
            }
        )
    page.insert_link(
        {
            "kind": pdf.LINK_URI,
            "from": pdf.Rect(10, 450, 90, 468),
            "uri": "https://example.org/a(b)",
        }
    )
    for link, spec in zip(doc.reload_page(page).get_links(), specs, strict=False):
        doc.xref_set_key(link["xref"], "A/D", f"[{doc.page_xref(1)} 0 R {spec}]")
    return doc.tobytes()


@pytest.mark.parametrize("layout", ["mono", "side_by_side", "alternating"])
def test_preserve_destination_modes_null_axes_zoom_and_uri(layout):
    import pymupdf as pdf

    specs = [
        "/XYZ null 600 0",
        "/XYZ 75 null 0",
        "/XYZ 80 700 1.25",
        "/FitR 23 22 400 500",
        "/Fit",
        "/FitH 590",
        "/FitV 50",
        "/FitB",
        "/FitBH null",
        "/FitBV 10",
        "/XYZ null null null",
        "/FitV null",
        "/FitBV null",
    ]
    with pdf.open() as doc:
        data = _destinations(pdf, doc, specs)
    paired = layout == "side_by_side"
    alternate = layout == "alternating"
    kind = "mono" if layout == "mono" else "dual"
    opts = JobOptions(output=kind, dual_layout="alternating" if alternate else "side_by_side")
    mapping = page_mapping(opts, 2, kind)
    with pdf.open("pdf", data) as source, pdf.open() as output:
        for p in source:
            for _ in range(2 if alternate else 1):
                output.new_page(width=p.rect.width * (2 if paired else 1), height=p.rect.height)
        output[0].add_text_annot((200, 200), "Keep this note")
        assert restore_links(source, output, mapping, set(), lambda: None) == []
        raw = output.tobytes()
    with pdf.open("pdf", raw) as result:
        assert result[0].first_annot is not None
        for copy in range(1 if layout == "mono" else 2):
            page = result[copy if alternate else 0]
            items = [
                link
                for link in page.get_links()
                if not paired or int(link["from"].x0 >= 400) == copy
            ]
            assert [link["uri"] for link in items if link["kind"] == pdf.LINK_URI] == [
                "https://example.org/a(b)"
            ]
            target = result.page_xref(2 + copy if alternate else 1)
            offset = copy * 540 if paired else 0
            actual = [
                result.xref_get_key(link["xref"], "A/D")[1]
                for link in items
                if link["kind"] == pdf.LINK_GOTO
            ]
            expected = specs.copy()
            if paired:
                expected[0] = f"/XYZ {offset} 600 0"
                expected[1] = f"/XYZ {offset + 75} null 0"
                expected[2] = f"/XYZ {offset + 80} 700 1.25"
                expected[3] = f"/FitR {offset + 23} 22 {offset + 400} 500"
                expected[6] = f"/FitV {offset + 50}"
                expected[9] = f"/FitBV {offset + 10}"
                expected[10] = f"/XYZ {offset} null null"
                expected[11] = f"/FitV {offset}"
                expected[12] = f"/FitBV {offset}"
            assert actual == [f"[{target} 0 R{spec}]" for spec in expected]


def test_same_layout_preserves_correct_indirect_annotations_without_writes():
    import pymupdf as pdf

    with pdf.open() as doc:
        data = _destinations(pdf, doc, ["/XYZ 45 null 2", "/FitR 3 4 50 70"])
    with pdf.open("pdf", data) as src, pdf.open("pdf", data) as out:
        initial = out.xref_length()
        assert not restore_links(
            src, out, page_mapping(JobOptions(), 2, "mono"), set(), lambda: None
        )
        assert not out.is_dirty and out.xref_length() == initial


def test_broken_destination_keeps_usable_result_links_and_reports_origin():
    import pymupdf as pdf

    with pdf.open() as doc:
        data = _destinations(pdf, doc, ["/XYZ 40 600 1"])
    with pdf.open("pdf", data) as src, pdf.open("pdf", data) as out:
        ref = src[0].get_links()[0]["xref"]
        src.xref_set_key(ref, "A/D", f"[{src.page_xref(1)} 0 R /FitR null 10 22 66]")
        assert restore_links(
            src, out, page_mapping(JobOptions(), 2, "mono"), set(), lambda: None
        ) == [1]
        assert not out.is_dirty


@pytest.mark.parametrize("broken", ["zero_area", "bad_name", "bad_fit"])
def test_malformed_link_does_not_discard_valid_neighbours(broken):
    import pymupdf as pdf

    with pdf.open() as doc:
        data = _destinations(pdf, doc, ["/XYZ 40 600 1", "/FitR 0 5 70 80"])
    with pdf.open("pdf", data) as src, pdf.open() as out:
        ref, other, _ = src[0].get_links()
        src.xref_set_key(
            src.pdf_catalog(),
            "Names",
            f"<< /Dests << /Names [(Named) << /D [{src.page_xref(1)} 0 R /FitR 0 5 70 80] >>] >> >>",
        )
        src.xref_set_key(other["xref"], "A/D", "(Named)")
        if broken == "zero_area":
            src.xref_set_key(ref["xref"], "Rect", "[10 20 10 40]")
        elif broken == "bad_name":
            src.xref_set_key(ref["xref"], "A/D", "(Missing)")
        else:
            src.xref_set_key(ref["xref"], "A/D", f"[{src.page_xref(1)} 0 R /FitR 10 10 10 10]")
        out.new_page(width=400, height=600)
        out.new_page(width=540, height=780)
        assert restore_links(
            src, out, page_mapping(JobOptions(), 2, "mono"), set(), lambda: None
        ) == [1]
        with pdf.open("pdf", out.tobytes()) as saved:
            first, second = saved[0].get_links()
            assert saved.xref_get_key(first["xref"], "A/D")[1].endswith("/FitR 0 5 70 80]")
            assert second["uri"] == "https://example.org/a(b)"


def test_cancellation_is_checked_inside_a_single_dense_page():
    import pymupdf as pdf

    from pdftrans.translators.types import Cancelled

    with pdf.open() as source:
        data = _destinations(pdf, source, ["/XYZ 15 60 0"] * 128)
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise Cancelled()

    with pdf.open("pdf", data) as src, pdf.open("pdf", data) as out, pytest.raises(Cancelled):
        restore_links(src, out, page_mapping(JobOptions(), 2, "mono"), set(), check)


def _source(doc, rotation):
    import pymupdf as pdf

    for i in range(4):
        page = doc.new_page(width=220 + i * 30, height=350)
        page.set_cropbox(pdf.Rect(12, 22, 212 + i * 30, 322))
    box = pdf.Rect(24, 36, 59, 46)
    doc[0].insert_link({"kind": pdf.LINK_GOTO, "from": box, "page": 2, "to": pdf.Point(41, 53)})
    doc[0].insert_link({"kind": pdf.LINK_GOTO, "from": box, "page": 1, "to": pdf.Point(10, 20)})
    doc.xref_set_key(
        doc.pdf_catalog(),
        "Names",
        f"<< /Dests << /Names [(Sec) [{doc.page_xref(0)} 0 R /XYZ 36 292 0]] >> >>",
    )
    doc[2].insert_link({"kind": pdf.LINK_GOTO, "from": box, "page": -1, "to": "Sec"})
    for page in doc:
        page.set_rotation(rotation)


@pytest.mark.parametrize(
    ("kind", "layout", "first", "rotation"),
    [
        ("mono", "side_by_side", False, 0),
        ("mono", "side_by_side", False, 90),
        ("dual", "side_by_side", False, 0),
        ("dual", "side_by_side", True, 90),
        ("dual", "side_by_side", False, 180),
        ("dual", "side_by_side", True, 270),
        ("dual", "alternating", False, 180),
        ("dual", "alternating", True, 270),
    ],
)
def test_restore_same_pane_and_coordinates(kind, layout, first, rotation):
    import pymupdf as pdf

    options = JobOptions(
        output=kind,
        dual_layout=layout,
        translation_first=first,
        pages="1,3",
        only_selected=True,
    )
    mapping = page_mapping(options, 4, kind)
    alternating = layout == "alternating"
    paired = kind == "dual" and not alternating
    copies = 2 if alternating else 1
    with pdf.open() as doc:
        _source(doc, rotation)
        data = doc.tobytes()
    with pdf.open("pdf", data) as source, pdf.open() as result:
        for index in (0, 2):
            if paired:
                rect = source[index].rect
                result.new_page(width=2 * rect.width, height=rect.height)
            else:
                for _ in range(copies):
                    result.insert_pdf(source, from_page=index, to_page=index, links=False)
        page = result[0]
        box = pdf.Rect(20, 20, 50, 40)
        page.insert_link({"kind": pdf.LINK_GOTO, "from": box, "page": 0})
        page.insert_link({"kind": pdf.LINK_URI, "from": box, "uri": "https://example.org/"})
        with pdf.open("pdf", result.tobytes()) as output:
            assert restore_links(source, output, mapping, set(), lambda: None) == []
            saved = output.tobytes()
    with pdf.open("pdf", saved) as result, pdf.open("pdf", data) as source:
        assert sum(link["kind"] == pdf.LINK_URI for link in result[0].get_links()) == 1
        for i, page in enumerate(result):
            links = [link for link in page.get_links() if link["kind"] == pdf.LINK_GOTO]
            assert len(links) == (2 if paired else 1)
            src = source[0 if i < copies else 2]
            dest = source[2 if i < copies else 0]
            for side, link in enumerate(sorted(links, key=lambda link: link["from"].x0)):
                assert link["page"] == (i + copies) % len(result)
                rect = pdf.Rect(24, 36, 59, 46) * src.rotation_matrix
                point = pdf.Point(41, 53) if i < copies else pdf.Point(24, 36)
                point *= dest.rotation_matrix
                rect.x0 += src.rect.width * side
                rect.x1 += src.rect.width * side
                point.x += dest.rect.width * side
                assert tuple(link["from"]) == pytest.approx(tuple(rect))
                assert tuple(link["to"]) == pytest.approx(tuple(point))


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_cropped_pages_match_the_displayed_source(tmp_path, rotation):
    import pymupdf as pdf

    options = JobOptions(pages="2", pages_per_part=1, output="dual", dual_layout="side_by_side")
    path = tmp_path / "paired.pdf"
    with pdf.open() as source, pdf.open() as output:
        page = source.new_page(width=260, height=320)
        page.set_cropbox(pdf.Rect(22, 20, 254, 315))
        page.insert_text((37, 65), "Original 12345")
        page.draw_rect((16, 25, 217, 270), fill=(0.2, 0.6, 0.7), overlay=False)
        page.set_rotation(rotation)
        expected = page.get_pixmap().digest
        rect = page.rect
        source.new_page()
        output.new_page()
        output.save(path)
        with pdf.open(path) as partial:
            restore_pages(
                source, partial, PageSelection.plan(options, 2), "dual", options, lambda: None
            )
        assert source[0].rotation == rotation
    with pdf.open(path) as result:
        for x in (0, rect.width):
            clip = pdf.Rect(x, 0, x + rect.width, rect.height)
            assert result[0].get_pixmap(clip=clip).digest == expected


@pytest.mark.parametrize("layout", ["mono", "alternating", "side_by_side"])
def test_restored_pages_share_resources(tmp_path, layout):
    import pymupdf as pdf

    kind = "mono" if layout == "mono" else "dual"
    options = JobOptions(
        pages="2,5",
        pages_per_part=1,
        output=kind,
        dual_layout=layout if kind == "dual" else "side_by_side",
    )
    selection = PageSelection.plan(options, 6)
    copies = 2 if layout == "alternating" else 1
    path = tmp_path / "output.pdf"
    with pdf.open() as source, pdf.open() as output:
        pix = pdf.Pixmap(pdf.csRGB, (0, 0, 30, 50), False)
        pix.clear_with(120)
        for _ in range(6):
            source.new_page().insert_image(pdf.Rect(10, 10, 40, 60), pixmap=pix)
        for _ in range(2 * copies):
            output.new_page()
        output.save(path)
        with pdf.open(path) as partial:
            restore_pages(source, partial, selection, kind, options, lambda: None)
    with pdf.open(path) as result:
        assert len(result) == 6 * copies
        restored = [page for i, page in enumerate(result) if 1 + i // copies not in selection.pages]
        assert all(page.get_images() for page in restored)
        assert len({img[0] for page in restored for img in page.get_images()}) == 1
