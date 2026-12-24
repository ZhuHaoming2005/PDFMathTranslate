"""Measure actual message content on loopback, without sending documents to a model."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

import pymupdf
import tiktoken

from pdftrans import AppConfig, DirectRunner, ProviderProfile
from pdftrans.engine.babeldoc.assets import diagnostics
from pdftrans.runtime.process_tree import configure_pdf_helpers
from pdftrans.translators.types import TranslateRequest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.fixtures.rich_text import localize_styles, verify_localized  # noqa: E402
from tests.mock_server import Scenario, mock_service, translated  # noqa: E402

FIXTURES = ROOT / "tests/fixtures"
STYLES = FIXTURES / "styles.pdf"
TERMS = {"energy": "能量", "Fluid": "流体", "Wave": "波", "Heat": "热"}


def term_text(prompt):
    return prompt.partition("\nInput Text:\n```\n")[2].rpartition("\n```")[0]


class Meter(Scenario):
    def __init__(self, *, extract_terms=False):
        super().__init__()
        self.extract_terms = extract_terms
        # Use the vocabulary shipped with the verified offline bundle. Refuse
        # to let the tokenizer fetch a missing or damaged file over the network.
        directory = Path(diagnostics()["assets"]) / "tiktoken"
        vocab = directory / "fb374d419588a4632f3f557e76b4b70aebbca790"
        expected = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
        if not vocab.is_file() or hashlib.sha256(vocab.read_bytes()).hexdigest() != expected:
            raise ValueError("Restore the BabelDOC offline assets before benchmarking.")
        self.encoding = tiktoken.get_encoding("o200k_base")

    def count(self, text):
        return len(self.encoding.encode_ordinary(text))

    def respond(self, payload):
        status, reply = super().respond(payload)
        prompt = payload["messages"][0]["content"]
        message = reply["choices"][0]["message"]
        if self.extract_terms and "terminologist" in prompt:
            body = term_text(prompt)
            assert body
            matches = [{"src": src, "tgt": tgt} for src, tgt in TERMS.items() if src in body]
            message["content"] = json.dumps(matches, ensure_ascii=False)
        reply["usage"] = {
            "prompt_tokens": self.count(prompt),
            "completion_tokens": self.count(message["content"]),
        }
        return status, reply

    def report(self, result):
        stats = Counter()
        for prompt in self.prompts:
            stats["input"] += self.count(prompt)
            if self.extract_terms and "terminologist" in prompt:
                size = self.count(term_text(prompt))
                stats["source_text"] += size
                stats["template_and_context"] += self.count(prompt) - size
                stats["term_input"] += self.count(prompt)
                continue
            request = TranslateRequest(prompt, "en", "zh-CN", "llm")
            prefix, data = request.input_parts()
            assert prefix
            stats["template_and_context"] += self.count(prompt) - self.count(data)
            if request.is_batch:
                rows = json.loads(data)
                stats["batch_rows"] += len(rows)
                stats["batch_input"] += self.count(prompt)
                stats["source_text"] += sum(self.count(row["input"]) for row in rows)
            else:
                stats["source_text"] += self.count(data)
        usage = result.usage
        assert not usage.retry.calls and not usage.unknown_usage
        groups = (usage.main, usage.fallback, usage.term)
        assert sum(g.calls for g in groups) == len(self.prompts) == len(self.calls)
        assert usage.main.prompt_tokens == stats["batch_input"]
        assert usage.term.prompt_tokens == stats["term_input"]
        assert sum(g.prompt_tokens for g in groups) == stats["input"]
        report = {
            "requests": len(self.calls),
            "batch": usage.main.calls,
            "fallback": usage.fallback.calls,
            "cache_hits": usage.cache_hits,
            "input": stats["input"],
            "batch_input": stats["batch_input"],
            "fallback_input": usage.fallback.prompt_tokens,
            "template_and_context": stats["template_and_context"],
            "source_text": stats["source_text"],
            "batch_rows": stats["batch_rows"],
            "output": sum(g.completion_tokens for g in groups),
            "total": usage.total_tokens,
        }
        assert report["input"] + report["output"] == report["total"]
        if self.extract_terms:
            report.update(
                term=usage.term.calls,
                term_input=usage.term.prompt_tokens,
                term_output=usage.term.completion_tokens,
            )
        return report


def fingerprints(doc):
    """Compare pages independently, keeping each bitmap alive only while hashing it."""
    pages = []
    for page in doc:
        bitmap = page.get_pixmap(dpi=144)
        pages.append(
            (
                hashlib.sha256(page.get_text().encode()).hexdigest(),
                hashlib.sha256(bitmap.samples_mv).hexdigest(),
            )
        )
    return pages


def glossary_rows(result, work):
    artifact = next((a for a in result.manifest if a.kind == "glossary"), None)
    if not artifact:
        return []
    with (work / artifact.filename).open(encoding="utf-8-sig", newline="") as file:
        return sorted((row["source"], row["target"]) for row in csv.DictReader(file))


def measure(source, meter, runner, work, *, rich=False, pages_per_part=None):
    runner.resources.cache.clear()
    meter.translate = localize_styles if rich else translated
    stats = {}
    for mode in ("cold", "warm", "bypass", "compact"):
        meter.prompts.clear()
        meter.calls.clear()
        options = {
            "profile": "compact" if mode == "compact" else "normal",
            "output": "mono",
            "strict": True,
            "pages_per_part": pages_per_part,
            "extract_terms": meter.extract_terms,
            "no_cache": mode in ("bypass", "compact"),
        }
        result = runner.run(source, output_dir=work, options=options)
        assert result.status == "completed" and result.summary.verified, result
        assert not result.warnings and not result.summary.failed, result
        stats[mode] = meter.report(result)
        rows = glossary_rows(result, work)
        with pymupdf.open(work / result.manifest[0].filename) as doc:
            if rich:
                assert len(doc) == (1 if source == STYLES else 3)
                assert all(verify_localized(page) == 5 for page in doc)
            pages = fingerprints(doc)
        if mode == "cold":
            baseline = pages
            summary = result.summary
            glossary = rows
        else:
            assert pages == baseline and summary == result.summary, (source.name, mode)
            assert rows == glossary, (source.name, mode)
        print(source.name, mode, stats[mode], flush=True)
    if rich:
        callbacks = stats["cold"]["requests"] + stats["cold"]["cache_hits"]
        if meter.mode == "one_missing_tag":
            # The repaired row may be accepted directly on replay.
            assert stats["cold"]["fallback"] > 0
            assert 0 < stats["warm"]["cache_hits"] <= callbacks
        else:
            assert callbacks == stats["warm"]["cache_hits"] > 0
        if pages_per_part == 1 and meter.mode == "success" and not meter.extract_terms:
            assert stats["cold"]["cache_hits"] == 2 * stats["cold"]["requests"] > 0
        assert not stats["warm"]["total"] and not stats["warm"]["requests"]
    for field in ("requests", "batch_rows", "source_text", "output", "fallback_input"):
        assert stats["compact"][field] == stats["bypass"][field], field
    assert stats["compact"]["input"] <= stats["bypass"]["input"]
    job = {
        "file": source.name,
        "pages": len(baseline),
        "translated": summary.translated,
        "skipped": summary.skipped,
        "same_text_pixels_and_summary": True,
        "text_sha256": [text for text, _ in baseline],
        "pixels_144dpi_sha256": [pixels for _, pixels in baseline],
        "runs": stats,
    }
    if rich:
        job.update(
            styled_phrases=5 * len(baseline),
            pages_per_part=pages_per_part,
        )
    if meter.extract_terms:
        assert stats["cold"]["term"] and stats["bypass"]["term"]
        assert all(TERMS[src] == tgt for src, tgt in glossary)
        job.update(
            glossary_entries=len(glossary),
            glossary_rows_sha256=hashlib.sha256(json.dumps(glossary).encode()).hexdigest(),
        )
    return job


def repeat_styles(directory: Path) -> Path:
    source = directory / "repeated.pdf"
    with pymupdf.open(STYLES) as sample, pymupdf.open() as document:
        for _ in range(3):
            document.insert_pdf(sample)
        document.save(source)
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    fixtures = parser.add_mutually_exclusive_group()
    fixtures.add_argument("--directory", type=Path)
    fixtures.add_argument(
        "--repeated", action="store_true", help="repeat the styled page in one and three parts"
    )
    parser.add_argument(
        "--extract-terms",
        action="store_true",
        help="compare automatic extraction and glossary rows",
    )
    parser.add_argument(
        "--missing-tag",
        action="store_true",
        help="drop one style tag pair in a batch of styles.pdf",
    )
    args = parser.parse_args()
    if args.directory and args.missing_tag:
        parser.error("--missing-tag requires the styles fixture")
    sources = [STYLES, FIXTURES / "academic.pdf"]
    if args.directory:
        sources = sorted(args.directory.resolve().glob("*.pdf"))
    elif args.missing_tag:
        sources = [STYLES]
    assert sources
    configure_pdf_helpers()
    meter = Meter(extract_terms=args.extract_terms)
    if args.missing_tag:
        meter.mode = "one_missing_tag"
    report = {
        "encoding": meter.encoding.name,
        "scope": "loopback message content only, excluding chat wrappers",
        "scenario": meter.mode,
        "jobs": [],
    }
    with mock_service(meter) as url, tempfile.TemporaryDirectory() as tmp:
        if args.repeated:
            sources = [repeat_styles(Path(tmp))]
        profiles = {
            name: ProviderProfile(
                endpoint=url,
                model="test",
                qps=100,
                concurrency=3,
                retry_limit=0,
                options={"compact_json": name == "compact"},
            )
            for name in ("normal", "compact")
        }
        with DirectRunner(
            AppConfig(profiles=profiles), cache_file=Path(tmp) / "cache.db", release_memory=True
        ) as runner:
            for source in sources:
                for part_size in (None, 1) if args.repeated else (None,):
                    with tempfile.TemporaryDirectory(dir=tmp) as work:
                        job = measure(
                            source,
                            meter,
                            runner,
                            Path(work),
                            rich=args.repeated or source == STYLES,
                            pages_per_part=part_size,
                        )
                    report["jobs"].append(job)
                    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
