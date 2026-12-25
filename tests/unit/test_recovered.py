"""A rejected batch may contribute accepted rows, never its rejected output."""

import hashlib
import json
from contextlib import closing
from copy import deepcopy

import httpx
import pytest

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.engine.babeldoc.bridge import BabelDOCTranslatorBridge
from pdftrans.engine.babeldoc.compatibility.accepted import AcceptedBatches
from pdftrans.storage.cache import TwoTierCache
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import BATCH_INPUT, SINGLE_INPUT

SOURCES = ("A formula {v2}", "A <style id='1'>word</style>")
GOOD = ("公式 {v2}", "一个<style id='1'>词</style>")
WRONG = "Rejected <style id='1'>answer</style>"


def track(prompt, reply, *, failed=False):
    return {
        "input": prompt,
        "output": reply,
        "has_error": failed,
        "fallback_to_translate": failed,
        "placeholder_full_match": True,
    }


class Case:
    def __init__(self, folder):
        self.folder = folder
        self.file = folder / "translate_tracking.json"
        self.requests = []
        self.resources = Resources(folder / "cache.db", transport=httpx.MockTransport(self.serve))
        self.cache = self.resources.cache
        self.tracker = JobExecutionTracker()
        self.profile = ProviderProfile(endpoint="http://fixture", model="test", qps=1000)
        self.memory = AcceptedBatches(self.resources, self.tracker)
        self.bridge = self.new_bridge()
        self.prompt = (
            "Title A\n"
            + BATCH_INPUT
            + "\n"
            + json.dumps([{"id": i, "input": text} for i, text in enumerate(SOURCES)])
        )
        self.targets = [GOOD[0], WRONG]

    def new_bridge(self):
        return BabelDOCTranslatorBridge(
            self.profile, JobOptions(), self.resources, self.tracker, accepted=self.memory
        )

    def serve(self, request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        self.requests.append(prompt)
        if BATCH_INPUT in prompt:
            text = json.dumps(
                [{"id": i, "output": s} for i, s in enumerate(self.targets)], ensure_ascii=False
            )
        else:
            text = GOOD[0] if prompt.endswith(SOURCES[0]) else GOOD[1]
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    def batch(self):
        return self.bridge.llm_translate(self.prompt, {"request_json_mode": True})

    def run(self, *, both=False, fault=""):
        response = self.batch()
        self.paragraphs = []
        for i, text in enumerate(SOURCES):
            retry = both or i == 1
            calls = [track(self.prompt, response, failed=retry)]
            if retry:
                if fault == "epoch":
                    self.cache.clear()
                if fault == "source":
                    text += " changed"
                if fault == "whitespace":
                    text = " " + text
                prompt = "Title A\n" + SINGLE_INPUT + "\n\n" + text
                bridge = self.new_bridge() if fault == "different_pipeline" else self.bridge
                if fault != "unobserved":
                    assert bridge.llm_translate(prompt) == GOOD[i]
                calls.append(track(prompt, GOOD[i]))
            self.paragraphs.append(
                {
                    "input": SOURCES[i],
                    "output": GOOD[i],
                    "multi_paragraph_id": 0,
                    "multi_paragraph_index": i,
                    "llm_translate_trackers": calls,
                    "removed_hallucinated_placeholders": {},
                }
            )

    def save(self):
        self.write_evidence()
        self.memory.commit(self.folder)

    def write_evidence(self):
        self.file.write_text(
            json.dumps(
                {
                    "page": [{"paragraph": self.paragraphs}],
                    "cross_page": [],
                    "cross_column": [],
                }
            )
        )

    def values(self):
        return dict(self.cache._db.execute("SELECT key, value FROM translations"))


@pytest.fixture
def case(tmp_path):
    data = Case(tmp_path)
    try:
        yield data
    finally:
        data.resources.close()


@pytest.mark.parametrize("kind", ["mixed", "missing_tag", "all_confirmed", "single_hit"])
def test_replay_uses_only_accepted_targets_and_live_references(case, kind):
    if kind == "missing_tag":
        case.targets[1] = "lost the style"
    if kind == "all_confirmed":
        case.targets[:] = GOOD
    if kind == "single_hit":
        case.bridge.llm_translate("Title A\n" + SINGLE_INPUT + "\n\n" + SOURCES[1])
    case.run(both=kind == "all_confirmed")
    case.save()
    stored = case.values()
    assert len(stored) == 2 + int(kind == "all_confirmed")
    assert not any(WRONG in s or "lost the style" in s or "Title A" in s for s in stored.values())
    [entry] = [json.loads(s) for s in stored.values() if s.startswith("[")]
    for i, item in enumerate(entry):
        if not i and kind != "all_confirmed":
            assert item == GOOD[i]
        else:
            key, digest = item
            assert stored[bytes.fromhex(key)] == GOOD[i]
            assert digest == hashlib.sha256(GOOD[i].encode()).hexdigest()
    case.requests.clear()
    assert [r["output"] for r in json.loads(case.batch())] == list(GOOD)
    assert not case.requests
    assert case.tracker.snapshot().cache_hits == 1 + int(kind == "single_hit")


@pytest.mark.parametrize("retry_again", [False, True])
def test_later_part_revalidates_the_single_without_copying_its_text(case, retry_again):
    case.run()
    case.write_evidence()
    case.memory.finish_part(case.folder)
    assert list(case.values().values()) == [GOOD[1]]
    case.requests.clear()
    if retry_again:
        case.run()
    else:
        reply = case.batch()
        for paragraph in case.paragraphs:
            paragraph["llm_translate_trackers"] = [track(case.prompt, reply)]
    case.save()
    assert not case.requests
    stored = case.values()
    assert len(stored) == 2
    [entry] = [json.loads(s) for s in stored.values() if s.startswith("[")]
    assert stored[bytes.fromhex(entry[1][0])] == GOOD[1]
    assert [row["output"] for row in json.loads(case.batch())] == list(GOOD)
    assert not case.requests


@pytest.mark.parametrize(
    "fault",
    [
        "unobserved",
        "source",
        "whitespace",
        "different_pipeline",
        "epoch",
        "not_stored",
        "no_error",
        "not_fallback",
        "failed_retry",
        "placeholder",
        "changed_prompt",
        "changed_output",
        "changed_final",
        "extra_call",
        "duplicate",
        "all_rejected",
    ],
)
def test_missing_or_ambiguous_single_proof_prevents_replay(case, fault, monkeypatch):
    if fault == "not_stored":
        monkeypatch.setattr(case.cache, "put", lambda *_: False)
    if fault == "all_rejected":
        case.targets[0] = "Rejected {v2}"
    case.run(both=fault == "all_rejected", fault=fault)
    paragraph = case.paragraphs[1]
    calls = paragraph["llm_translate_trackers"]
    first, last = calls
    flags = {
        "no_error": (first, "has_error", False),
        "not_fallback": (first, "fallback_to_translate", False),
        "failed_retry": (last, "has_error", True),
        "placeholder": (last, "placeholder_full_match", False),
    }
    if fault in flags:
        record, field, value = flags[fault]
        record[field] = value
    elif fault == "changed_prompt":
        last["input"] = last["input"].replace("Title A", "Title B")
    elif fault == "changed_output":
        last["output"] = paragraph["output"] = WRONG
    elif fault == "changed_final":
        paragraph["output"] = WRONG
    elif fault == "extra_call":
        calls.append(last)
    elif fault == "duplicate":
        # Two original batch callbacks but evidence of only one independent retry.
        case.batch()
        repeated = deepcopy(case.paragraphs)
        for p in repeated:
            p["multi_paragraph_id"] = 1
        case.paragraphs.extend(repeated)
    case.save()
    assert not any(s.startswith("[") for s in case.values().values())
    case.requests.clear()
    case.batch()
    assert case.requests == [case.prompt]


@pytest.mark.parametrize(
    "fault", ["clear", "evicted", "replaced", "external_replace", "bad_reference", "invalid_tags"]
)
def test_replay_abandoned_if_referenced_translation_is_no_longer_usable(case, fault):
    case.run()
    case.save()
    values = case.values()
    single = next(k for k, v in values.items() if v == GOOD[1])
    batch = next(k for k, v in values.items() if v.startswith("["))
    epoch, _ = case.cache.lookup(batch)
    if fault == "clear":
        case.cache.clear()
    elif fault == "evicted":
        case.cache._lru.pop(single, None)
        case.cache._db.execute("DELETE FROM translations WHERE key=?", (single,))
    elif fault == "replaced":
        assert case.cache.put(single, WRONG, epoch)
    elif fault == "external_replace":
        with closing(TwoTierCache(case.cache.path)) as writer:
            assert writer.put(single, WRONG, epoch)
    else:
        rows = json.loads(values[batch])
        if fault == "bad_reference":
            rows[1] = ["invalid"]
        else:
            assert case.cache.put(single, "unmarked", epoch)
            rows[1][1] = hashlib.sha256(b"unmarked").hexdigest()
        assert case.cache.put(batch, json.dumps(rows), epoch)
    case.requests.clear()
    case.batch()
    assert case.requests == [case.prompt]
