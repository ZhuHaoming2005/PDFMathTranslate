import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.engine.babeldoc.bridge import BabelDOCTranslatorBridge
from pdftrans.engine.babeldoc.compatibility.accepted import AcceptedBatches
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import BATCH_INPUT


def test_old_batch_with_changed_numbers_is_a_miss(tmp_path):
    from pdftrans.engine.babeldoc.compatibility.accepted import _restore
    from pdftrans.translators.types import TranslateRequest

    source = [{"id": 0, "input": "128 samples <style id='2'>in 24 seconds</style>"}]
    request = TranslateRequest(BATCH_INPUT + "\n" + json.dumps(source), "en", "zh-CN", "llm")
    resources = Resources(tmp_path / "cache")
    try:
        packed = json.dumps(["182 个样本<style id='2'>用时 42 秒</style>"])
        assert _restore(request, packed, resources.cache, 0) is None
        good = json.dumps(["128 个样本<style id='2'>用时 24 秒</style>"])
        assert _restore(request, good, resources.cache, 0) is not None
        source[0]["input"] = "2 million participants"
        request = TranslateRequest(BATCH_INPUT + "\n" + json.dumps(source), "en", "zh-CN", "llm")
        assert _restore(request, json.dumps(["2万名参与者"]), resources.cache, 0) is None
        assert _restore(request, json.dumps(["200万名参与者"]), resources.cache, 0) is not None
    finally:
        resources.close()


@pytest.fixture
def batch(tmp_path):
    rows = ["A <style id='1'>word</style>", "A formula {v2}"]
    translated = ["一个<style id='1'>词</style>", "一个公式 {v2}"]
    inputs = [{"id": i, "input": value} for i, value in enumerate(rows)]
    prompt = "Title A\n" + BATCH_INPUT + "\n" + json.dumps(inputs)
    output = json.dumps(
        [{"id": i, "output": s, "extra": "discard"} for i, s in enumerate(translated)],
        ensure_ascii=False,
    )
    track = {
        "input": prompt,
        "output": output,
        "has_error": False,
        "fallback_to_translate": False,
        "placeholder_full_match": True,
    }
    paragraphs = [
        {
            "input": rows[i],
            "output": translated[i],
            "multi_paragraph_id": 1,
            "multi_paragraph_index": i,
            "llm_translate_trackers": [track.copy()],
            "removed_hallucinated_placeholders": {},
        }
        for i in range(2)
    ]

    def serve(_):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": output}}],
                "usage": {"total_tokens": 42},
            },
        )

    resources = Resources(tmp_path / "cache", transport=httpx.MockTransport(serve))
    tracker = JobExecutionTracker()
    profile = ProviderProfile(endpoint="http://fixture", model="test", qps=1000)
    replies = []

    def run(text=prompt, *, no_cache=False, glossary="", revision=None, memory=None):
        memory = memory or AcceptedBatches(resources, tracker)
        bridge = BabelDOCTranslatorBridge(
            profile.model_copy(update={"model_revision": revision}),
            JobOptions(no_cache=no_cache),
            resources,
            tracker,
            accepted=memory,
            glossary_digest=glossary,
        )
        response = bridge.llm_translate(text, {"request_json_mode": True})
        assert response and [r["output"] for r in json.loads(response)] == translated
        replies.append(response)
        return memory

    try:
        yield SimpleNamespace(
            run=run,
            cache=resources.cache,
            tracker=tracker,
            paragraphs=paragraphs,
            prompt=prompt,
            replies=replies,
            translated=translated,
            evidence=tmp_path / "translate_tracking.json",
            tracking={"page": [{"paragraph": paragraphs}], "cross_page": [], "cross_column": []},
        )
    finally:
        resources.close()


def test_duplicate_tracking_fields_never_authorize_a_batch_replay(batch, tmp_path):
    memory = batch.run()
    data = json.dumps(batch.tracking)
    batch.evidence.write_text(
        data.replace('"has_error": false', '"has_error": true, "has_error": false')
    )
    memory.commit(tmp_path)
    assert batch.cache.stats()["entries"] == 0


def test_changed_number_in_accepted_row_prevents_admission(batch, tmp_path):
    prompt = batch.prompt.replace("A formula", "128 examples")
    pending = batch.run(prompt)
    batch.paragraphs[1]["input"] = "128 examples {v2}"
    for paragraph in batch.paragraphs:
        paragraph["llm_translate_trackers"][0]["input"] = prompt
    batch.evidence.write_text(json.dumps(batch.tracking))
    pending.commit(tmp_path)
    assert batch.cache.stats()["entries"] == 0


def test_only_complete_verified_targets_hit_the_identical_request(batch, tmp_path):
    pending = batch.run()
    assert batch.cache.stats()["entries"] == 0
    batch.evidence.write_text(json.dumps(batch.tracking))
    pending.commit(tmp_path)
    assert batch.cache.stats()["entries"] == 1
    [value] = batch.cache._db.execute("SELECT value FROM translations").fetchone()
    assert json.loads(value) == batch.translated
    batch.run()
    assert batch.tracker.snapshot().total_tokens == 42
    assert batch.tracker.snapshot().cache_hits == 1
    batch.run(batch.prompt.replace("Title A", "Title B"))
    batch.run(glossary="new")
    batch.run(revision="next")
    batch.run(no_cache=True)
    assert batch.tracker.snapshot().cache_hits == 1
    assert batch.tracker.snapshot().total_tokens == 5 * 42
    batch.cache.clear()
    batch.run()
    assert batch.tracker.snapshot().main.calls == 6


@pytest.mark.parametrize("later", ["ok", "missing", "fallback", "corrupt"])
def test_part_reuse_requires_fresh_proof_before_persistence(batch, tmp_path, later):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    job = batch.run()
    (first / batch.evidence.name).write_text(json.dumps(batch.tracking))
    job.finish_part(first)
    assert batch.cache.stats()["entries"] == 0
    batch.run(memory=job)
    assert len(batch.replies) == 2
    # Restoring the targets drops extraneous provider fields.
    assert "extra" in batch.replies[0] and "extra" not in batch.replies[1]
    assert batch.tracker.snapshot().cache_hits == batch.tracker.snapshot().main.calls == 1
    for paragraph in batch.paragraphs:
        paragraph["llm_translate_trackers"][0]["output"] = batch.replies[1]
    if later == "fallback":
        batch.paragraphs[-1]["llm_translate_trackers"][0]["fallback_to_translate"] = True
    if later != "missing":
        (second / batch.evidence.name).write_text(
            "{" if later == "corrupt" else json.dumps(batch.tracking)
        )
    job.finish_part(second)
    assert batch.cache.stats()["entries"] == 0
    job.commit(tmp_path)
    assert batch.cache.stats()["entries"] == int(later == "ok")


@pytest.mark.parametrize(
    "case", ["epoch", "glossary", "no_cache", "missing", "rejected", "oversized"]
)
def test_part_cannot_share_an_unproven_or_stale_result(batch, tmp_path, monkeypatch, case):
    job = batch.run()
    if case == "rejected":
        batch.paragraphs[0]["llm_translate_trackers"][0]["has_error"] = True
    if case == "oversized":
        monkeypatch.setattr("pdftrans.engine.babeldoc.compatibility.tracking.MAX_FILE", 1)
    if case != "missing":
        batch.evidence.write_text(json.dumps(batch.tracking))
    job.finish_part(tmp_path)
    if case == "epoch":
        batch.cache.clear()
    batch.run(memory=job, no_cache=case == "no_cache", glossary="new" if case == "glossary" else "")
    assert batch.tracker.snapshot().main.calls == 2
    assert not batch.tracker.snapshot().cache_hits
    assert not batch.cache.stats()["entries"]


@pytest.mark.parametrize(
    "case",
    [
        "same_part",
        "separate_parts",
        "unaccounted",
        "duplicate_id",
        "incomplete",
        "failed_copy",
        "context_changed",
        "mismatched_source",
    ],
)
def test_matching_batches_require_complete_and_independent_evidence(batch, tmp_path, case):
    pending = batch.run()
    batch.run(memory=pending, glossary="other" if case == "context_changed" else "")
    assert not batch.tracker.snapshot().cache_hits
    assert batch.cache.stats()["entries"] == 0
    if case == "separate_parts":
        other = tmp_path / "part2"
        other.mkdir()
        (other / batch.evidence.name).write_text(json.dumps(batch.tracking))
    elif case != "unaccounted":
        extra = deepcopy(batch.paragraphs)
        for paragraph in extra:
            paragraph["multi_paragraph_id"] = 1 if case == "duplicate_id" else 2
        if case == "incomplete":
            extra.pop()
        elif case == "failed_copy":
            extra[0]["llm_translate_trackers"][0]["has_error"] = True
        elif case == "mismatched_source":
            extra[0]["input"] = "A different paragraph"
        batch.paragraphs.extend(reversed(extra))
    batch.evidence.write_text(json.dumps(batch.tracking))
    pending.commit(tmp_path)
    admitted = case in {"same_part", "separate_parts"}
    assert batch.cache.stats()["entries"] == int(admitted)
    batch.run()
    assert batch.tracker.snapshot().cache_hits == int(admitted)


def test_skip_batch_exceeding_remaining_evidence_budget(batch, tmp_path, monkeypatch):
    monkeypatch.setattr("pdftrans.engine.babeldoc.compatibility.accepted._MAX_PENDING", 1)
    pending = batch.run()
    batch.evidence.write_text(json.dumps(batch.tracking))
    pending.commit(tmp_path)
    assert not pending._size and not batch.cache.stats()["entries"]


@pytest.mark.parametrize(
    "case",
    [
        "failed",
        "fallback",
        "two_attempts",
        "placeholder",
        "missing_row",
        "duplicate_row",
        "wrong_reply",
        "wrong_prompt",
        "mixed_groups",
        "bool_id",
        "missing",
        "damaged",
        "epoch",
    ],
)
def test_no_cache_admission_with_incomplete_or_rejected_evidence(batch, tmp_path, case):
    pending = batch.run()
    paragraph = batch.paragraphs[0]
    record = paragraph["llm_translate_trackers"][0]
    flags = {
        "failed": ("has_error", True),
        "fallback": ("fallback_to_translate", True),
        "placeholder": ("placeholder_full_match", False),
    }
    if case in flags:
        field, value = flags[case]
        record[field] = value
    elif case == "two_attempts":
        paragraph["llm_translate_trackers"].append(record)
    elif case == "missing_row":
        batch.paragraphs.pop()
    elif case == "duplicate_row":
        batch.paragraphs.append(paragraph)
    elif case in {"wrong_reply", "wrong_prompt"}:
        record["output" if case == "wrong_reply" else "input"] += " "
    elif case in {"mixed_groups", "bool_id"}:
        paragraph["multi_paragraph_id"] = 2 if case == "mixed_groups" else True
    elif case == "epoch":
        batch.cache.clear()
    if case != "missing":
        batch.evidence.write_text("{" if case == "damaged" else json.dumps(batch.tracking))
    pending.commit(tmp_path)
    assert batch.cache.stats()["entries"] == 0
    batch.run()
    assert batch.tracker.snapshot().main.calls == 2
