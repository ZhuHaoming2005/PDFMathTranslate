"""Term reuse requires a real callback, native term evidence and a matching export."""

import csv
import hashlib
import json

import httpx
import pytest

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.engine.babeldoc.bridge import BabelDOCTranslatorBridge
from pdftrans.engine.babeldoc.compatibility.accepted import AcceptedBatches
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslationError

SOURCE = "An Essay on the phrase “force, motion” and the GPT project."
PROMPT = f"Extract terms. Example: NONSENSE\n\nInput Text:\n```\n{SOURCE}\n```\n"
ROWS = [
    {"src": "Essay", "tgt": "文章"},
    {"src": "force, motion", "tgt": "力，运动"},
    {"src": "GPT", "tgt": "GPT"},
]


def export(file, rows):
    with file.open("w", encoding="utf-8-sig", newline="") as f:
        if rows:
            writer = csv.writer(f)
            writer.writerow(("source", "target", "tgt_lng"))
            writer.writerows((row["src"], row["tgt"], "") for row in rows)


class Case:
    def __init__(self, path):
        self.path = path
        self.log = path / "term_extractor_tracking.json"
        self.freq = path / "term_extractor_freq.json"
        self.native = path / "auto_extractor_glossary.csv"
        self.glossary = path / "glossary.csv"
        self.rows = [r.copy() for r in ROWS]
        self.replies = []
        self.resources = Resources(path / "cache.db", transport=httpx.MockTransport(self.send))
        self.tracker = JobExecutionTracker()
        self.job = self.new_job()

    def new_job(self):
        return AcceptedBatches(self.resources, self.tracker, extract_terms=True)

    def send(self, request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(self.rows)}}],
                "usage": {"total_tokens": 37},
            },
        )

    def run(self, *, prompt=PROMPT, no_cache=False, glossary="", **profile):
        bridge = BabelDOCTranslatorBridge(
            ProviderProfile(endpoint="http://test", model="test", qps=1000, **profile),
            JobOptions(no_cache=no_cache, extract_terms=True),
            self.resources,
            self.tracker,
            term=True,
            glossary_digest=glossary,
            accepted=self.job,
        )
        reply = bridge.llm_translate(prompt)
        assert reply and json.loads(reply) == self.rows
        self.replies.append({"input": prompt, "output": reply, "pdf_unicodes": [SOURCE]})
        return bridge

    def evidence(self):
        self.log.write_text(json.dumps({"page": [{"paragraph": self.replies}]}))
        self.freq.write_text(json.dumps([[r["src"], r["tgt"]] for r in self.rows]))
        export(self.native, self.rows)
        export(self.glossary, self.rows)

    def finish(self):
        self.job.commit(self.path, self.glossary if self.rows else None)
        self.job = self.new_job()
        self.replies.clear()


@pytest.fixture
def terms(tmp_path):
    case = Case(tmp_path)
    try:
        yield case
    finally:
        case.resources.close()


@pytest.mark.parametrize("empty", [False, True])
def test_terms_replay_only_after_native_and_job_acceptance(terms, empty):
    if empty:
        terms.rows = []
    assert terms.run().token_count.value == 37
    terms.evidence()
    terms.job.finish_part(terms.path)
    terms.replies.clear()
    assert terms.resources.cache.stats()["entries"] == 0
    assert terms.run().token_count.value == 0
    terms.evidence()
    terms.finish()
    assert terms.run().token_count.value == 0
    usage = terms.tracker.snapshot()
    assert usage.cache_hits == 2 and usage.term.calls == 1
    assert usage.term.total_tokens == 37 and usage.main.calls == 0
    [(entry,)] = terms.resources.cache._db.execute("SELECT value FROM translations")
    assert not any(word in entry for word in ("Example", "Essay", "GPT", "force", "src"))
    assert empty or "文章" in entry


@pytest.mark.parametrize("copies", [1, 2])
def test_terms_preserve_independent_request_identity(terms, copies):
    for _ in range(copies):
        terms.run()
    terms.evidence()
    terms.finish()
    assert terms.run().token_count.value == 0
    for options in (
        {"options": {"reasoning_effort": "medium"}},
        {"prompt": PROMPT + " "},
        {"glossary": "new"},
        {"no_cache": True},
    ):
        assert terms.run(**options).token_count.value == 37
    assert terms.resources.cache.stats()["entries"] == 1
    assert terms.tracker.snapshot().term.calls == copies + 4


@pytest.mark.parametrize(
    "fault",
    [
        "no_cache",
        "missing",
        "damaged",
        "other_prompt",
        "other_output",
        "example_only",
        "wrong_source",
        "not_counted",
        "not_selected",
        "not_exported",
        "malformed_native_csv",
        "malformed_final_csv",
        "conflict",
        "duplicate",
        "missing_copy",
        "late_clear",
        "size",
        "item_limit",
        "budget",
        "count",
        "additional_field",
    ],
)
def test_ambiguous_or_rejected_terms_never_replayed(terms, fault, monkeypatch):
    if fault == "example_only":
        terms.rows[0]["src"] = "NONSENSE"
    elif fault == "additional_field":
        terms.rows[0]["comment"] = "ignored by extractor"
    elif fault == "count":
        monkeypatch.setattr("pdftrans.engine.babeldoc.compatibility.terms._MAX_REQUESTS", 0)
    terms.run(no_cache=fault == "no_cache")
    _alter_replies(terms, fault)
    if fault != "missing":
        terms.evidence()
    _alter_evidence(terms, fault, monkeypatch)
    terms.finish()
    assert not terms.resources.cache.stats()["entries"]
    assert terms.run().token_count.value == 37 and not terms.tracker.snapshot().cache_hits


def _alter_replies(terms, fault):
    if fault == "other_prompt":
        terms.replies[0]["input"] += " new prompt"
    elif fault == "other_output":
        terms.replies[0]["output"] = "[]"
    elif fault == "wrong_source":
        terms.replies[0]["pdf_unicodes"] = ["a different paragraph"]
    elif fault == "duplicate":
        terms.replies *= 2
    elif fault == "missing_copy":
        terms.run()
        terms.replies.pop()
    elif fault == "conflict":
        terms.rows[0]["tgt"] = "随笔"
        terms.run()


def _alter_evidence(terms, fault, monkeypatch):
    if fault == "damaged":
        terms.log.write_text("broken")
    elif fault == "not_counted":
        terms.freq.write_text("[]")
    elif fault == "not_selected":
        export(terms.native, terms.rows[1:])
    elif fault == "not_exported":
        export(terms.glossary, terms.rows[1:])
    elif fault in {"malformed_native_csv", "malformed_final_csv"}:
        destination = terms.native if fault == "malformed_native_csv" else terms.glossary
        destination.write_text('source,target,tgt_lng\n"unterminated')
    elif fault == "late_clear":
        terms.resources.cache.clear()
    elif fault == "size":
        monkeypatch.setattr("pdftrans.engine.babeldoc.compatibility.tracking.MAX_FILE", 1)
    elif fault == "item_limit":
        monkeypatch.setattr(terms.resources.cache, "item_limit", 1)
    elif fault == "budget":
        monkeypatch.setattr("pdftrans.engine.babeldoc.compatibility.terms._MAX_PENDING", 1)


def test_expired_term_proof_never_supplies_later_part(terms):
    terms.run()
    terms.evidence()
    terms.job.finish_part(terms.path)
    terms.resources.cache.clear()
    terms.replies.clear()
    assert terms.run().token_count.value == 37
    terms.evidence()
    terms.finish()
    assert not terms.resources.cache.stats()["entries"]


def test_malformed_extraction_is_not_an_empty_list(terms):
    terms.rows = [{"src": "Essay", "tgt": ""}]
    with pytest.raises(TranslationError, match="invalid_json_response"):
        terms.run()
    assert terms.tracker.term_error == "invalid_json_response"
    assert not terms.resources.cache.stats()["entries"]


def test_duplicate_tracking_fields_never_authorize_term_replay(terms):
    terms.run()
    terms.evidence()
    data = terms.log.read_text()
    terms.log.write_text('{"page": [], ' + data[1:])
    terms.finish()
    assert not terms.resources.cache.stats()["entries"]


def test_term_replay_uses_the_same_text_rules_as_a_live_response(terms, monkeypatch):
    at = PROMPT.rindex("Essay")
    target = "文\x00章"
    reply = json.dumps([{"src": "Essay", "tgt": target}], ensure_ascii=False)
    checksum = hashlib.sha256(reply.encode()).hexdigest()
    packed = json.dumps([checksum, [[at, at + 5, target]]])
    monkeypatch.setattr(terms.resources.cache, "lookup", lambda _: (0, packed))
    assert terms.run().token_count.value == 37
    assert not terms.tracker.snapshot().cache_hits


@pytest.mark.parametrize("bad", ["broken", "[]", '[null,[[false,1,"x"]]]', '["",[[1,2,"y"]]]'])
def test_damaged_term_cache_is_a_miss(terms, bad, monkeypatch):
    monkeypatch.setattr(terms.resources.cache, "lookup", lambda _: (0, bad))
    assert terms.run().token_count.value == 37
    assert not terms.tracker.snapshot().cache_hits
