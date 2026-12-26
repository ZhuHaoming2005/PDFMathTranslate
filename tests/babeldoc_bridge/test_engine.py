import json
import re
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from tests.conftest import FIXTURES, PLAIN
from tests.fixtures.rich_text import localize_styles, repeated_lines, translate_samples

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.engine.babeldoc.assets import load_model, release_document_memory
from pdftrans.engine.babeldoc.runner import execute
from pdftrans.engine.models import AttemptPaths, Execution
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker

pytestmark = pytest.mark.engine


def _spans(page, clip=None):
    import pymupdf

    return [
        s
        for b in page.get_text(
            "dict", clip=clip, flags=pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_COLLECT_STYLES
        )["blocks"]
        for line in b.get("lines", [])
        for s in line["spans"]
    ]


@pytest.fixture(scope="module")
def model():
    return load_model()


@pytest.fixture(autouse=True)
def release_buffers():
    yield
    release_document_memory()


def run(
    tmp_path,
    backend,
    model,
    *,
    file=PLAIN,
    glossary=None,
    provider="openai_compatible",
    cache_file=None,
    context_tokens=None,
    **kw,
):
    scenario, url = backend
    profile = ProviderProfile(
        provider=provider,
        endpoint=url,
        model="test",
        qps=100,
        concurrency=4,
        retry_limit=0,
        options={"context_tokens": context_tokens},
    )
    paths = AttemptPaths(tmp_path / "work", tmp_path / "captures", tmp_path / "staging")
    job = Execution(file, glossary, paths, JobOptions(**kw), profile, profile)
    resources = Resources(cache_file or tmp_path / "cache.db")
    try:
        result = execute(job, model, resources, JobExecutionTracker(), lambda event: None)
        if provider == "openai_compatible":
            assert result.usage.total_tokens == len(scenario.calls) * 10
            if scenario.mode in {"invalid", "malformed", "short", "all_failed", "partial"}:
                # Every batch was rejected. Only successful individual retries
                # can have populated the translation cache.
                assert resources.cache.stats()["entries"] <= sum(
                    kind == "single" and code == 200 for kind, code in scenario.calls
                )
            if result.warnings or result.status != "completed":
                assert not any(
                    value.startswith("[")
                    for (value,) in resources.cache._db.execute("SELECT value FROM translations")
                )
        return result
    finally:
        resources.close()


@pytest.mark.parametrize(
    ("mode", "strict", "error", "warning"),
    [
        ("401", False, "401", None),
        ("invalid", True, None, None),
        ("malformed", True, None, None),
        ("short", True, None, None),
        ("partial", False, None, "partial_failure"),
        ("partial", True, "partial_failure", "partial_failure"),
        ("all_failed", False, "translation_failed", "partial_failure"),
        ("term_401", True, None, "term_extraction_failed"),
        ("term_invalid", True, None, "term_extraction_failed"),
        ("term_malformed", True, None, "term_extraction_failed"),
        ("term_empty", True, None, None),
        ("term_valid", True, None, None),
    ],
)
def test_outcome_matrix(tmp_path, backend, model, mode, strict, error, warning):
    scenario, _ = backend
    scenario.mode = mode
    result = run(tmp_path, backend, model, strict=strict, extract_terms=mode.startswith("term"))
    assert result.status == ("failed" if error else "completed")
    assert result.error == error
    assert bool(result.manifest) == (not error)
    if warning:
        assert warning in {w.code for w in result.warnings}
    else:
        assert not result.warnings
    if mode == "401":
        assert len(scenario.calls) == 1
    else:
        assert result.summary.verified
    if mode in {"invalid", "malformed", "short"}:
        assert result.usage.fallback.calls > 0
        assert result.summary.failed == 0
    if mode == "partial":
        assert result.summary.failed == len(result.summary.failed_ids) == 1
    if mode.startswith("term"):
        assert result.usage.term.calls and result.usage.main.calls
        assert any(a.kind == "glossary" for a in result.manifest) == (mode == "term_valid")


def test_long_unicode_filename_leaves_space_for_engine_suffixes(tmp_path, backend, model):
    source = tmp_path / ("文" * 83 + ".pdf")
    original = PLAIN.read_bytes()
    source.write_bytes(original)
    result = run(tmp_path / "job", backend, model, file=source, strict=True, output="mono")
    assert result.status == "completed" and result.summary.verified
    assert result.manifest[0].filename == "mono.pdf"
    assert source.read_bytes() == original


@pytest.mark.parametrize("mode", ["term_valid", "term_empty", "term_401", "term_malformed"])
def test_native_term_reuse_requires_successful_extraction(tmp_path, backend, model, mode):
    scenario, _ = backend
    scenario.mode = mode
    cache = tmp_path / "cache.db"
    for n in (1, 2):
        scenario.calls.clear()
        result = run(
            tmp_path / str(n),
            backend,
            model,
            strict=True,
            cache_file=cache,
            extract_terms=True,
        )
        assert result.status == "completed" and result.summary.verified
        if mode in {"term_401", "term_malformed"}:
            assert result.usage.term.calls == 1
            assert [warning.code for warning in result.warnings] == ["term_extraction_failed"]
        elif n == 1:
            assert result.usage.term.calls == 1 and not result.warnings
        else:
            assert not scenario.calls and result.usage.total_tokens == 0
            assert not result.warnings and result.usage.cache_hits >= 2
        output = tmp_path / str(n) / "staging" / "glossary.csv"
        assert output.is_file() == (mode == "term_valid")
        if output.exists():
            assert "Essay,文章" in output.read_text(encoding="utf-8-sig")
            if n == 2:
                assert (
                    output.read_bytes() == (tmp_path / "1" / "staging" / output.name).read_bytes()
                )


def test_manual_glossary_reuses_only_unchanged_llm_prompts(tmp_path, backend, model, monkeypatch):
    import pymupdf

    scenario, _ = backend
    respond = scenario.respond
    glossary = tmp_path / "terms.csv"
    initial = "source,target,tgt_lng\nenergy,能量,zh-CN\nHeat,热量,zh-CN\n"
    extended = initial + "asteroid,小行星,zh-CN\n"

    def localized(payload):
        status, reply = respond(payload)
        prompt = payload["messages"][-1]["content"]
        for target in ("热量", "热能"):
            if f"| Heat | {target} |" in prompt:
                message = reply["choices"][0]["message"]
                message["content"] = re.sub("heat", target, message["content"], flags=re.I)
        return status, reply

    monkeypatch.setattr(scenario, "respond", localized)

    def translate(expected, contents, *, bypass=False):
        glossary.write_text(contents, encoding="utf-8-sig")
        scenario.calls.clear()
        scenario.prompts.clear()
        with TemporaryDirectory(dir=tmp_path) as directory:
            work = Path(directory)
            result = run(
                work,
                backend,
                model,
                file=FIXTURES / "academic.pdf",
                glossary=glossary,
                strict=True,
                output="mono",
                extract_terms=True,
                no_cache=bypass,
                cache_file=tmp_path / "cache.db",
            )
            assert result.status == "completed" and result.summary.verified and not result.warnings
            with pymupdf.open(work / "staging" / "mono.pdf") as pdf:
                pages = [page.get_text() for page in pdf]
            assert expected in pages[-1]
            return Counter(scenario.prompts), pages, result.usage

    original, before, cold = translate("热量", initial)
    same, unchanged, hit = translate("热量", extended)
    assert cold.term.calls and cold.main.calls and cold.fallback.calls
    assert not same and hit.cache_hits == original.total() and unchanged == before

    changed = extended.replace("热量", "热能")
    sent, after, used = translate("热能", changed)
    full, fresh, bypass = translate("热能", changed, bypass=True)
    assert sent and sent == full - original
    # The native extractor sees the relevant manual terms too.
    assert 0 < used.term.calls < cold.term.calls
    assert all("热能" in prompt and "热量" not in prompt for prompt in sent)
    assert used.cache_hits and not bypass.cache_hits
    assert after == fresh and before[:2] == after[:2] and "热量" not in after[-1]


def test_plain_mt_still_isolates_manual_glossaries(tmp_path, backend, model):
    scenario, _ = backend
    terms = tmp_path / "terms.csv"
    for target in ("文章", "论文"):
        terms.write_text(f"source,target,tgt_lng\nEssay,{target},zh-CN\n", encoding="utf-8-sig")
        scenario.calls.clear()
        result = run(
            tmp_path / target,
            backend,
            model,
            provider="deepl",
            glossary=terms,
            cache_file=tmp_path / "cache.db",
            strict=True,
        )
        assert result.status == "completed" and scenario.calls


@pytest.mark.parametrize("file", sorted(FIXTURES.glob("translate.*.pdf")), ids=lambda p: p.stem)
def test_historical_samples(tmp_path, backend, model, file):
    import pymupdf

    result = run(tmp_path, backend, model, file=file, strict=True)
    assert result.status == "completed"
    assert result.summary.translated > 0
    if "figure" in file.name:
        assert result.summary.skipped > 0
    for kind in ("mono", "dual"):
        with pymupdf.open(tmp_path / "staging" / f"{kind}.pdf") as doc:
            assert doc.page_count == 1
            assert "译文" in "".join(doc[0].get_text(sort=True).split())


def test_context_guard_uses_final_messages_for_terms_and_fallbacks(tmp_path, backend, model):
    from pdftrans.translators.context import offline_encoding

    encoding = offline_encoding()
    assert encoding is not None
    result = run(
        tmp_path,
        backend,
        model,
        file=FIXTURES / "academic.pdf",
        strict=True,
        extract_terms=True,
        no_cache=True,
        output="mono",
        context_tokens=512,
    )
    assert result.status == "completed"
    assert result.usage.fallback.calls and backend[0].prompts
    assert max(len(encoding.encode_ordinary(text)) for text in backend[0].prompts) <= 512 - 8


def test_deepl_real_engine(tmp_path, backend, model):
    result = run(tmp_path, backend, model, strict=True, provider="deepl")
    assert result.status == "completed" and result.usage.main.characters > 0


@pytest.mark.parametrize("file", ["academic.pdf", "scan.pdf", "mixed.pdf"])
@pytest.mark.parametrize("ocr", ["off", "auto", "on"])
def test_ocr_modes(tmp_path, backend, model, file, ocr):
    import pymupdf

    result = run(
        tmp_path,
        backend,
        model,
        file=FIXTURES / file,
        ocr=ocr,
        strict=True,
        glossary=FIXTURES / "terms.csv",
        output="mono",
    )
    if file == "scan.pdf" and ocr == "off":
        assert result.error == "no_text_layer" and not result.manifest
        return
    assert result.status == "completed"
    with (
        pymupdf.open(FIXTURES / file) as source,
        pymupdf.open(tmp_path / "staging" / "mono.pdf") as output,
    ):
        assert len(source) == len(output)
        assert output[0].get_pixmap().width == source[0].get_pixmap().width
        if file in {"scan.pdf", "mixed.pdf"} and ocr != "off":
            scan = output[0 if file == "scan.pdf" else 1]
            assert "译文" in "".join(scan.get_text(sort=True).split())
        if file != "scan.pdf":
            assert result.summary.translated > 0
            assert output.get_toc() == source.get_toc()
            if ocr != "on":
                assert not result.summary.style_issues
                for index in range(len(source)):
                    if file == "mixed.pdf" and index == 1:
                        continue
                    page = output[index]
                    spans = _spans(page)
                    assert spans[0]["flags"] & pymupdf.TEXT_FONT_BOLD
                    word = next(s for s in spans if s["text"].strip() == "energy")
                    assert word["flags"] & pymupdf.TEXT_FONT_BOLD
                    assert word["flags"] & pymupdf.TEXT_FONT_ITALIC
                    assert not word["color"]
                    assert "of energy depends" in page.get_text()
                    assert any(
                        "measured energy" in s["text"] and not (s["flags"] & 18) for s in spans
                    )
        if file == "academic.pdf":
            assert any("能量" in p for p in backend[0].prompts)
            assert not result.summary.formula_issues
            if ocr != "on":
                # Inspect both the extracted equation with superscript and the painted area.
                region = pymupdf.Rect(175, 154, 260, 200)
                equation = output[0].get_text(clip=region)
                assert "E=mc2" in "".join(equation.split())
                original, translated = [
                    page.get_pixmap(clip=region, colorspace=pymupdf.csGRAY).samples
                    for page in (source[0], output[0])
                ]
                assert sum(x < 180 for x in translated) == pytest.approx(
                    sum(x < 180 for x in original), rel=0.12
                )


@pytest.mark.parametrize(
    ("only_selected", "layout", "first", "output", "part_size"),
    [
        (selected, layout, first, output, (None, 1, 2)[index % 3])
        for index, (selected, layout, first, output) in enumerate(
            product([False, True], ["side_by_side", "alternating"], [False, True], ["both", "dual"])
        )
    ]
    + [(True, "side_by_side", False, "mono", 2), (False, "side_by_side", False, "mono", None)],
)
def test_page_selection(tmp_path, backend, model, only_selected, layout, first, output, part_size):
    import pymupdf

    result = run(
        tmp_path,
        backend,
        model,
        file=FIXTURES / "academic.pdf",
        pages="1,3",
        only_selected=only_selected,
        dual_layout=layout,
        translation_first=first,
        output=output,
        pages_per_part=part_size,
        strict=True,
    )
    assert result.status == "completed"
    assert len(result.page_map) == len(result.manifest) * (2 if only_selected else 3)
    for artifact in result.manifest:
        with pymupdf.open(tmp_path / "staging" / artifact.filename) as pdf:
            mappings = [m for m in result.page_map if m.artifact_kind == artifact.kind]
            assert [row[2] for row in pdf.get_toc()] == [m.artifact_page for m in mappings]
            dual = artifact.kind == "dual"
            assert len(pdf) == len(mappings) * (2 if dual and layout == "alternating" else 1)
            for m in mappings:
                page = pdf[m.artifact_page - 1]
                clip = page.rect
                if m.side == "left":
                    clip.x1 /= 2
                elif m.side == "right":
                    clip.x0 = clip.x1 / 2
                text = page.get_text(clip=clip)
                assert f"Section {m.source_page}" in text
                assert ("译" in text) == (m.source_page != 2)
                if dual:
                    if layout == "alternating":
                        other = pdf[m.artifact_page - 1 + (1 if first else -1)].get_text()
                    else:
                        original = page.rect
                        if first:
                            original.x0 = original.x1 / 2
                        else:
                            original.x1 /= 2
                        other = page.get_text(clip=original)
                    assert f"Section {m.source_page}" in other and "译" not in other


@pytest.mark.parametrize("selected", [True, False])
def test_page_selection_skips_whole_first_part(tmp_path, backend, model, selected):
    result = run(
        tmp_path,
        backend,
        model,
        file=FIXTURES / "academic.pdf",
        pages="2-",
        only_selected=selected,
        dual_layout="alternating",
        output="dual",
        pages_per_part=1,
        strict=True,
    )
    assert result.status == "completed" and result.summary.verified
    assert [item.source_page for item in result.page_map] == ([2, 3] if selected else [1, 2, 3])


def test_colored_styles_and_inline_formulas(tmp_path, backend, model):
    import pymupdf

    file = FIXTURES / "styles.pdf"
    result = run(tmp_path, backend, model, file=file, ocr="off", strict=True)
    assert result.status == "completed" and not result.summary.formula_issues
    actual_inputs = [
        p.rsplit("## Here is the input:", 1)[1]
        for p in backend[0].prompts
        if "## Here is the input:" in p
    ]
    assert any("<style id=" in text and "</style>" in text for text in actual_inputs)
    assert any(
        len(set(re.findall(r"\{v\d+\}", row["input"]))) == 2
        for text in actual_inputs
        for row in json.loads(text)
    )

    def styles(page):
        return [
            (span["font"], span["color"])
            for span in _spans(page)
            if "energy in this experiment" in span["text"]
        ]

    with pymupdf.open(file) as original, pymupdf.open(tmp_path / "staging" / "mono.pdf") as mono:
        assert len(styles(original[0])) == 5
        assert styles(original[0]) == styles(mono[0])
        text = mono[0].get_text()
        assert "译文" in text and "<style" not in text and "{v" not in text
        assert "E=mc2" in "".join(text.split())


@pytest.mark.parametrize(
    ("provider", "mode", "layout", "first", "output"),
    [
        ("openai_compatible", "success", "side_by_side", False, "both"),
        ("openai_compatible", "missing_tag", "side_by_side", True, "dual"),
        ("openai_compatible", "one_missing_tag", "side_by_side", False, "both"),
        ("deepl", "success", "alternating", True, "both"),
    ],
)
def test_localized_styles(tmp_path, backend, model, provider, mode, layout, first, output):
    import pymupdf

    scenario, _ = backend
    scenario.mode = mode
    scenario.translate = localize_styles
    source = FIXTURES / "styles.pdf"
    original_bytes = source.read_bytes()
    result = run(
        tmp_path,
        backend,
        model,
        file=source,
        strict=True,
        provider=provider,
        dual_layout=layout,
        translation_first=first,
        output=output,
    )
    assert result.status == "completed" and not result.warnings
    assert source.read_bytes() == original_bytes
    if mode == "missing_tag":
        assert result.usage.fallback.calls
    if mode == "one_missing_tag":
        assert result.usage.main.calls == 2
        assert result.usage.fallback.calls == 1
        assert result.summary.translated == 7
    with pymupdf.open(source) as src:
        colors = [s["color"] for s in _spans(src[0]) if "energy in this experiment" in s["text"]]
        for mapping in result.page_map:
            with pymupdf.open(tmp_path / "staging" / f"{mapping.artifact_kind}.pdf") as pdf:
                page = pdf[mapping.artifact_page - 1]
                clip = page.rect
                if mapping.side == "left":
                    clip.x1 /= 2
                elif mapping.side == "right":
                    clip.x0 = clip.x1 / 2
                spans = _spans(page, clip)
                assert spans[0]["flags"] & pymupdf.TEXT_FONT_BOLD
                phrases = [s for s in spans if "本次实验中的能量" in s["text"]]
                assert [s["color"] for s in phrases] == colors
                # MT can reuse the bold sibling from the offline font set.
                for i in (0, 2):
                    assert phrases[i]["flags"] & pymupdf.TEXT_FONT_BOLD
                assert not phrases[3]["flags"] & pymupdf.TEXT_FONT_BOLD
                assert not phrases[3]["char_flags"] & 32
                # The two CJK script runs have the same unweighted source font.
                # Only the fifth needs both fill and stroke. Check the painted
                # pixels too, as a synthetic slope is not a font-name flag.
                assert phrases[4]["char_flags"] & 32 or phrases[4]["flags"] & pymupdf.TEXT_FONT_BOLD
                assert not phrases[1]["char_flags"] & 32
                assert not phrases[1]["flags"] & pymupdf.TEXT_FONT_BOLD
                for i in (1, 4):
                    span = phrases[i]
                    assert (
                        pymupdf.Rect(span["bbox"]).width > len(span["text"]) * span["size"] * 1.01
                    )
                    assert min(page.get_pixmap(clip=span["bbox"]).samples) < 125
                text = page.get_text(clip=clip)
                assert text.count("本次实验中的能量") == 5
                assert "<style" not in text and "{v" not in text
                if mapping.artifact_kind == "dual":
                    _check_original_pixels(src, pdf, page, first, layout)


def _check_original_pixels(src, pdf, page, first, layout):
    original = pdf[1 if first else 0] if layout == "alternating" else page
    area = original.rect
    if layout != "alternating":
        if first:
            area.x0 = area.x1 / 2
        else:
            area.x1 /= 2
    assert original.get_pixmap(clip=area).samples == src[0].get_pixmap().samples


@pytest.mark.parametrize("mode", ["success", "one_missing_tag"])
def test_confirmed_batches_reproduce_the_pdf_without_any_new_calls(tmp_path, backend, model, mode):
    import pymupdf
    from tests.fixtures.rich_text import verify_localized

    scenario, _ = backend
    scenario.mode = mode
    scenario.translate = localize_styles
    rendered = []
    for phase in ("cold", "warm", "bypass"):
        scenario.calls.clear()
        with TemporaryDirectory(dir=tmp_path, prefix=phase) as work:
            folder = Path(work)
            result = run(
                folder,
                backend,
                model,
                file=FIXTURES / "styles.pdf",
                cache_file=tmp_path / "shared.db",
                # Both original batches exceed this local sending limit. A verified
                # reply must still be usable, including any recovered styled row.
                context_tokens=96 if phase == "warm" else None,
                strict=True,
                no_cache=phase == "bypass",
            )
            assert result.status == "completed" and result.summary.translated == 7
            assert result.summary.verified and not result.warnings
            if phase == "cold":
                calls = len(scenario.calls)
                assert result.usage.fallback.calls == int(mode == "one_missing_tag")
                assert calls == result.usage.main.calls + result.usage.fallback.calls > 0
                batches = result.usage.main.calls
            elif phase == "warm":
                assert not scenario.calls and not result.usage.total_tokens
                assert batches <= result.usage.cache_hits <= calls
            else:
                assert len(scenario.calls) == calls and not result.usage.cache_hits
            for name in ("mono", "dual"):
                with pymupdf.open(folder / "staging" / f"{name}.pdf") as doc:
                    assert verify_localized(doc[0]) == 5
                    rendered.append((doc[0].get_text(), doc[0].get_pixmap().digest))
    assert rendered[:2] == rendered[2:4] == rendered[4:]


@pytest.mark.parametrize("part_size", [None, 1])
def test_repeated_batches_are_verified_for_every_page_before_reuse(
    tmp_path, backend, model, part_size
):
    import pymupdf
    from tests.fixtures.rich_text import verify_localized

    source = tmp_path / "repeated.pdf"
    with pymupdf.open(FIXTURES / "styles.pdf") as sample, pymupdf.open() as repeated:
        for _ in range(3):
            repeated.insert_pdf(sample)
        repeated.save(source)
    scenario, _ = backend
    scenario.translate = localize_styles
    for phase in ("cold", "warm"):
        with TemporaryDirectory(dir=tmp_path, prefix=phase) as work:
            folder = Path(work)
            scenario.calls.clear()
            scenario.prompts.clear()
            result = run(
                folder,
                backend,
                model,
                file=source,
                cache_file=tmp_path / "shared.db",
                pages_per_part=part_size,
                output="mono",
                strict=True,
            )
            assert result.status == "completed" and result.summary.translated == 21
            assert result.summary.verified and not result.warnings
            with pymupdf.open(folder / "staging" / "mono.pdf") as doc:
                assert [verify_localized(page) for page in doc] == [5, 5, 5]
                pages = [(page.get_text(), page.get_pixmap().digest) for page in doc]
            if phase == "cold":
                requests = len(scenario.prompts) + result.usage.cache_hits
                if part_size:
                    assert result.usage.cache_hits == 2 * len(scenario.prompts) > 0
                    assert not list((folder / "work").rglob("part_[0-9]"))
                else:
                    assert requests > len(set(scenario.prompts))
                original = pages
            else:
                assert not scenario.calls and not result.usage.total_tokens
                assert result.usage.cache_hits == requests
                assert pages == original


@pytest.mark.parametrize("provider", ["deepl", "openai_compatible"])
def test_contrasting_words_across_parts(tmp_path, backend, model, provider):
    import pymupdf

    source = tmp_path / "repeated.pdf"
    repeated_lines(source)
    backend[0].translate = translate_samples
    result = run(
        tmp_path,
        backend,
        model,
        file=source,
        strict=True,
        provider=provider,
        no_cache=provider != "deepl",
        pages_per_part=1,
        output="mono",
    )
    assert result.status == "completed" and not result.warnings
    if provider == "deepl":
        # The second page reuses the translations but reverses every row's styling.
        assert result.usage.cache_hits > 0 and result.usage.main.calls > 0

    def collect(page, translated):
        # A sheared CJK run may share a span with the upright text around it.
        # Compare individual glyphs against the source, including grayscale and CMYK.
        flags = pymupdf.TEXTFLAGS_RAWDICT | pymupdf.TEXT_COLLECT_STYLES
        characters = []
        traits = []
        for block in page.get_text("rawdict", flags=flags)["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    for char in span["chars"]:
                        characters.append(char["c"])
                        bold = span["flags"] & pymupdf.TEXT_FONT_BOLD or span["char_flags"] & 32
                        italic = (
                            pymupdf.Rect(char["bbox"]).width > span["size"] * 1.01
                            if translated
                            else span["flags"] & pymupdf.TEXT_FONT_ITALIC
                        )
                        traits.append((span["color"], bool(bold), bool(italic)))
        pattern = "第一份样品|第二份样品" if translated else "first sample|second sample"
        matches = list(re.finditer(pattern, "".join(characters)))
        assert len(matches) == 18
        return [set(traits[m.start() : m.end()]) for m in matches]

    with pymupdf.open(source) as original, pymupdf.open(tmp_path / "staging/mono.pdf") as mono:
        assert len(mono) == 2
        for i, page in enumerate(mono):
            text = "".join(page.get_text(sort=True).split())
            assert text.count("本次实验的第一份样品和第二份样品呈现相似的特征。") == 9
            assert collect(page, True) == collect(original[i], False)


def test_dense_styles_repeated_text_and_opposite_colors(tmp_path, backend, model):
    import pymupdf

    # Native rich text is disabled above 40 placeholders. Two otherwise
    # identical paragraphs still need independent style lookup on each page.
    source = tmp_path / "dense.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=1000, height=480)
        page.insert_text(
            (38, 64), "Results from the last two experiments", fontname="hebo", fontsize=18
        )
        for line in range(2):
            x = 38
            for i in range(48):
                word, font = ("fall ", "tiit") if i % 2 else ("rise ", "tibo")
                color = (0.9, 0, 0) if i % 2 == line else (0, 0, 0.8)
                page.insert_text(
                    (x, 125 + 72 * line), word, fontname=font, fontsize=10, color=color
                )
                x += pymupdf.get_text_length(word, fontname=font, fontsize=10)
        doc.save(source, deflate=True, garbage=4)

    backend[0].translate = lambda s: s.replace("rise", "升").replace("fall", "降")
    result = run(tmp_path, backend, model, file=source, strict=True)
    assert result.status == "completed" and not result.warnings
    assert result.summary.translated == 2 and result.summary.skipped == 1
    assert result.summary.unchanged_ids == ["0:1:1"]
    with pymupdf.open(source) as doc:
        colors = [s["color"] for s in _spans(doc[0])][1:]
        original = doc[0].get_pixmap().samples
    assert len(colors) == 96
    for kind in ("mono", "dual"):
        with pymupdf.open(tmp_path / "staging" / f"{kind}.pdf") as output:
            page = output[0]
            spans = [s for s in _spans(page) if s["text"].strip() in ("升", "降")]
            assert [s["color"] for s in spans] == colors
            for i, span in enumerate(spans):
                assert bool(span["flags"] & pymupdf.TEXT_FONT_BOLD) == (i % 2 == 0)
                assert (pymupdf.Rect(span["bbox"]).width > span["size"] * 1.1) == bool(i % 2)
            if kind == "dual":
                left = page.rect
                left.x1 /= 2
                assert page.get_pixmap(clip=left).samples == original


@pytest.mark.parametrize("strict", [False, True])
def test_unmatched_glyphs_cannot_silently_lose_styles(
    tmp_path, backend, model, monkeypatch, strict
):
    from pdftrans.engine.babeldoc.compatibility.rendering import PageEmphasis

    monkeypatch.setattr(PageEmphasis, "_rewrite", lambda self, data, *args: data)
    backend[0].translate = localize_styles
    result = run(tmp_path, backend, model, file=FIXTURES / "styles.pdf", strict=strict)
    assert result.status == ("failed" if strict else "completed")
    assert result.error == ("style_lost" if strict else None)
    assert bool(result.manifest) != strict
    assert result.summary.style_issues and result.warnings[0].code == "style_lost"
    assert result.warnings[0].paragraphs == result.summary.style_issues


@pytest.mark.parametrize("strict", [False, True])
def test_unrecoverable_style_loss_is_visible(tmp_path, backend, model, strict):
    backend[0].mode = "strip_styles"
    result = run(tmp_path, backend, model, file=FIXTURES / "styles.pdf", strict=strict)
    assert result.status == ("failed" if strict else "completed")
    assert bool(result.manifest) != strict
    assert result.summary.failed_ids
    assert result.warnings[0].code == "partial_failure"
    assert result.warnings[0].paragraphs == result.summary.failed_ids


def test_offline_import_rejects_empty_zip_even_with_warm_cache(tmp_path):
    import zipfile

    from pdftrans.engine.babeldoc.assets import import_assets

    with pytest.raises(ValueError, match=r"Expected offline_assets_") as problem:
        import_assets(tmp_path)
    file = tmp_path / str(problem.value).split(" ")[1]
    with zipfile.ZipFile(file, "w"):
        pass
    with pytest.raises(ValueError, match="incomplete"):
        import_assets(tmp_path)


def test_sdk_stream_early_close_with_real_engine(tmp_path, backend):
    import asyncio
    from contextlib import aclosing

    from pdftrans import AppConfig, translate_stream

    scenario, endpoint = backend
    scenario.delay = 0.15
    config = AppConfig(profiles={"demo": ProviderProfile(endpoint=endpoint, model="test")})

    async def cancel():
        stream = translate_stream(
            PLAIN, output_dir=tmp_path, options={"profile": "demo", "no_cache": True}, config=config
        )
        async with aclosing(stream):
            async for event in stream:
                assert event.type != "result"
                if event.stage == "Translate Paragraphs":
                    return
        pytest.fail("Did not reach paragraph translation")

    asyncio.run(asyncio.wait_for(cancel(), timeout=75))
    assert not list(tmp_path.iterdir())


def test_reordered_siblings_keep_their_own_colors(tmp_path, backend, model):
    import pymupdf

    source = tmp_path / "reordered.pdf"
    repeated_lines(source)

    def translate(text):
        return re.sub(
            r"(<style [^>]+>第一份样品</style>)(<style [^>]+>和</style>)(<style [^>]+>第二份样品</style>)",
            r"\3\2\1",
            translate_samples(text),
        )

    backend[0].translate = translate
    result = run(
        tmp_path,
        backend,
        model,
        file=source,
        strict=True,
        pages="1",
        only_selected=True,
        output="mono",
    )
    assert result.status == "completed" and not result.warnings
    with pymupdf.open(source) as original, pymupdf.open(tmp_path / "staging/mono.pdf") as mono:
        region = pymupdf.Rect(0, 80, 680, 150)
        before = _spans(original[0], region)
        after = _spans(mono[0], region)
        assert "第二份样品和第一份样品" in "".join(s["text"] for s in after)
        for word, target in (("first sample", "第一份样品"), ("second sample", "第二份样品")):
            color = next(s["color"] for s in before if word in s["text"])
            assert color == next(s["color"] for s in after if target in s["text"])
