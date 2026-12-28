import concurrent.futures as futures
import json
import pickle
import threading
import time

import httpx
import pytest

from pdftrans.config.models import ProviderProfile
from pdftrans.storage.cache import cache_key
from pdftrans.translators.pipeline import Resources, TranslationPipeline
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import BATCH_INPUT, Cancelled, TranslateRequest, TranslationError


def profile(**params):
    return ProviderProfile(endpoint="http://fixture/v1", model="test", **params)


def response(text, *, stop="stop", status=200):
    return httpx.Response(
        status,
        json={
            "choices": [{"message": {"content": text}, "finish_reason": stop}],
            "usage": {"total_tokens": 17, "prompt_tokens": 15, "completion_tokens": 2},
        },
    )


@pytest.mark.parametrize("provider", ["anthropic", "openai_compatible", "qwen_mt"])
@pytest.mark.parametrize("cap", [None, 128, 4096])
def test_context_reserves_the_actual_payload_cap(tmp_path, provider, cap):
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        if provider == "anthropic":
            return httpx.Response(200, json={"content": [{"type": "text", "text": "Hallo"}]})
        return response("Hallo")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(answer))
    try:
        settings = profile(provider=provider, options={"context_tokens": 512, "max_tokens": cap})
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(settings, resources, tracker, no_cache=True)
        req = TranslateRequest("Hello world.", "en", "de")
        body = pipe.adapter.prepare(settings, req).body
        if body.get("max_tokens", 0) > 512:
            with pytest.raises(TranslationError, match="context_length"):
                pipe.translate(req)
            assert not sent
        else:
            assert pipe.translate(req) == "Hallo"
            assert sent == [body]
        assert tracker.snapshot().main.calls == len(sent)
    finally:
        resources.close()


@pytest.mark.parametrize(
    ("source", "wrong", "correct"),
    [
        ("128 samples", "共 182 个样本", "共 128 个样本"),
        ("2 million volunteers", "共 2万名志愿者", "共 200万名志愿者"),
    ],
)
def test_changed_numbers_are_neither_cached_nor_reused(tmp_path, source, wrong, correct):
    replies = iter((wrong, correct))
    transport = httpx.MockTransport(lambda _: response(next(replies)))
    resources = Resources(tmp_path / "cache", transport=transport)
    try:
        provider = profile(qps=100)
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(provider, resources, tracker)
        req = TranslateRequest(source, "en", "zh-CN")
        assert pipe.translate(req) == wrong
        assert resources.cache.stats()["entries"] == 0
        # Even an old entry from before number validation must be replaced.
        key = cache_key(provider, req, pipe.adapter.prepare(provider, req))
        assert resources.cache.put(key, wrong, 0)
        assert pipe.translate(req) == pipe.translate(req) == correct
        assert tracker.snapshot().main.calls == 2
        assert tracker.snapshot().cache_hits == 1
    finally:
        resources.close()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "stop"),
        ("truncated", "length"),
        ("lost placeholder", "stop"),
        ("<think>unfinished", "stop"),
        ("not translated {v2}", "stop"),
    ],
)
def test_invalid_result_billed_not_cached(tmp_path, text, reason):
    resources = Resources(
        tmp_path / "c", transport=httpx.MockTransport(lambda _: response(text, stop=reason))
    )
    tracker = JobExecutionTracker()
    try:
        pipe = TranslationPipeline(profile(), resources, tracker)
        with pytest.raises(TranslationError):
            pipe.translate(TranslateRequest("source {v1}", "en", "de"))
        assert tracker.snapshot().total_tokens == 17
        assert resources.cache.stats()["entries"] == 0
    finally:
        resources.close()


def test_only_single_validated_is_cached(tmp_path):
    resources = Resources(
        tmp_path / "c",
        transport=httpx.MockTransport(lambda _: response("<think>discard</think>译文 {v1}")),
    )
    try:
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(profile(qps=100), resources, tracker)
        request = TranslateRequest("source {v1}", "en", "de")
        for _ in range(3):
            assert pipe.translate(request) == "译文 {v1}"
        assert tracker.snapshot().cache_hits == 2 and tracker.snapshot().main.calls == 1
        assert resources.cache.stats()["entries"] == 1
    finally:
        resources.close()


def test_invalid_old_entry_is_replaced_and_no_longer_reused(tmp_path):
    resources = Resources(
        tmp_path / "c", transport=httpx.MockTransport(lambda _: response("译文 {v1}"))
    )
    try:
        pipe = TranslationPipeline(profile(), resources, JobExecutionTracker())
        req = TranslateRequest("source {v1}", "en", "zh-CN")
        key = cache_key(pipe.profile, req, pipe.adapter.prepare(pipe.profile, req))
        assert resources.cache.put(key, "\u2060 {v1}", 0)
        for _ in range(2):
            assert pipe.translate(req) == "译文 {v1}"
        usage = pipe.tracker.snapshot()
        assert (usage.main.calls, usage.cache_hits, usage.total_tokens) == (1, 1, 17)
        assert resources.cache.stats()["hits"] == 1
    finally:
        resources.close()


def test_concurrent_cold_misses_share_one_validated_translation(tmp_path, monkeypatch):
    first = threading.Event()
    release = threading.Event()
    waiting = threading.Barrier(8)

    def handle(_):
        first.set()
        assert release.wait(10)
        return response("<style id='2'>能量</style> {v1}")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    tracker = JobExecutionTracker()
    pipe = TranslationPipeline(profile(qps=100, concurrency=8), resources, tracker)
    req = TranslateRequest(
        "Now translate the following text: <style id='2'>energy</style> {v1}",
        "en",
        "zh-CN",
        "llm",
        "fallback",
    )
    original = resources.cache.reserve

    def reserve(key, wait, **kwargs):
        def arrive(event):
            waiting.wait(10)
            wait(event)

        return original(key, arrive, **kwargs)

    monkeypatch.setattr(resources.cache, "reserve", reserve)
    try:
        with futures.ThreadPoolExecutor(max_workers=8) as pool:
            work = [pool.submit(pipe.translate, req) for _ in range(8)]
            try:
                assert first.wait(10)
                waiting.wait(10)
                assert len(tracker.in_flight) == 1
            finally:
                release.set()
            assert [f.result() for f in work] == ["<style id='2'>能量</style> {v1}"] * 8
        bill = tracker.snapshot()
        assert (bill.fallback.calls, bill.cache_hits, bill.total_tokens) == (1, 7, 17)
        assert resources.cache.stats()["hits"] == 7
        assert not resources.cache._pending
    finally:
        resources.close()


@pytest.mark.parametrize("action", ["invalid", "cancel_writer", "cache_full"])
def test_waiters_elect_one_replacement_only_when_needed(tmp_path, monkeypatch, action):
    first = threading.Event()
    joined = threading.Barrier(4)
    retrying = threading.Barrier(3)
    leader = JobExecutionTracker()
    followers = JobExecutionTracker()

    def handle(_):
        if not first.is_set():
            first.set()
            joined.wait(10)
            if action == "cancel_writer":
                leader.cancel()
            return response("lost" if action == "invalid" else "first {v1}")
        # Three independent calls when persistence is disabled, otherwise
        # one HTTP request and two waiters join this second barrier.
        retrying.wait(10)
        return response("second {v1}")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    original = resources.cache.reserve
    if action == "cache_full":
        resources.cache.item_limit = 1

    def reserve(key, wait, **kwargs):
        initial = True

        def arrive(event):
            nonlocal initial
            (joined if initial else retrying).wait(10)
            initial = False
            wait(event)

        return original(key, arrive, **kwargs)

    monkeypatch.setattr(resources.cache, "reserve", reserve)
    request = TranslateRequest("word {v1}", "en", "de")
    cfg = profile(qps=1000, concurrency=4)
    lead = TranslationPipeline(cfg, resources, leader)
    follower = TranslationPipeline(cfg, resources, followers)
    try:
        with futures.ThreadPoolExecutor(max_workers=4) as pool:
            writer = pool.submit(lead.translate, request)
            assert first.wait(10)
            tasks = [pool.submit(follower.translate, request) for _ in range(3)]
            if action == "cache_full":
                assert writer.result() == "first {v1}"
            else:
                reason = "cancelled" if action == "cancel_writer" else "invalid_placeholders"
                with pytest.raises(TranslationError, match=reason):
                    writer.result()
            assert [task.result() for task in tasks] == ["second {v1}"] * 3
        bill = followers.snapshot()
        assert leader.snapshot().main.calls == 1
        expected = (3, 0) if action == "cache_full" else (1, 2)
        assert (bill.main.calls, bill.cache_hits) == expected
        assert not resources.cache._pending
    finally:
        resources.close()


@pytest.mark.parametrize("action", ["cancel", "deadline", "clear", "invalid", "no_cache"])
def test_in_flight_cache_never_shares_unconfirmed_results(tmp_path, monkeypatch, action):
    first, release, waiting = threading.Event(), threading.Event(), threading.Event()

    def handle(_):
        if not first.is_set():
            first.set()
            assert release.wait(10)
            return response("missing" if action == "invalid" else "first {v1}")
        return response("second {v1}")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    lead = TranslationPipeline(profile(qps=100), resources, JobExecutionTracker())
    follower = TranslationPipeline(
        profile(qps=100, retry_budget_sec=0.2 if action == "deadline" else 10),
        resources,
        JobExecutionTracker(),
        no_cache=action == "no_cache",
    )
    original = resources.cache.reserve

    def reserve(key, wait, **kwargs):
        def arrive(event):
            waiting.set()
            wait(event)

        return original(key, arrive, **kwargs)

    monkeypatch.setattr(resources.cache, "reserve", reserve)
    req = TranslateRequest("word {v1}", "en", "de")
    try:
        with futures.ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(lead.translate, req)
            try:
                assert first.wait(8)
                if action == "clear":
                    resources.cache.clear()
                task = pool.submit(follower.translate, req)
                if action in {"clear", "no_cache"}:
                    assert task.result(timeout=4) == "second {v1}"
                else:
                    assert waiting.wait(4)
                    if action == "cancel":
                        follower.tracker.cancel()
                        with pytest.raises(Cancelled):
                            task.result(timeout=2)
                    elif action == "deadline":
                        with pytest.raises(TranslationError, match="retry_budget_exhausted"):
                            task.result(timeout=2)
            finally:
                release.set()
            if action == "invalid":
                with pytest.raises(TranslationError, match="invalid_placeholders"):
                    writer.result()
                assert task.result() == "second {v1}"
            else:
                assert writer.result() == "first {v1}"
        assert follower.tracker.snapshot().cache_hits == 0
        assert not resources.cache._pending
        expected = "second {v1}" if action in {"invalid", "clear"} else "first {v1}"
        assert lead.translate(req) == expected
        assert lead.tracker.snapshot().main.calls == 1
    finally:
        resources.close()


@pytest.mark.parametrize(
    "reply",
    [
        "能量 {v3}",  # no tags
        "<style id='1'>能量 {v3}",  # no end
        "<style id='9'>能量</style> {v3}",
        "<style id='1'>能量</style></style> {v3}",
        "能量<style id='1'> \u200b </style> {v3}",
        "<style id='1'>能量 {v3}</style>",
        "<style id='1'>能量</style> {v3} {v3}",
    ],
)
def test_style_damage_keeps_usage_but_never_populates_cache(tmp_path, reply):
    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(lambda _: response(reply)))
    tracker = JobExecutionTracker()
    try:
        request = TranslateRequest("<style id='1'>energy</style> {v3}", "en", "zh-CN")
        with pytest.raises(TranslationError, match="invalid_placeholders"):
            TranslationPipeline(profile(), resources, tracker).translate(request)
        assert tracker.snapshot().total_tokens == 17
        assert resources.cache.stats()["entries"] == 0
    finally:
        resources.close()


@pytest.mark.parametrize("path", ["plain", "fallback", "batch"])
@pytest.mark.parametrize("reordered", [True, False])
def test_preserve_style_and_formula_tokens_despite_quoting_changes(tmp_path, path, reordered):
    source = "<style id='1'>energy</style> {v3} <style id='4'>pressure</style>"
    result = '<style id = "1">能量</style > { v 3 } <STYLE id="4">压力</STYLE>'
    expected = "<style id='1'>能量</style> {v3} <style id='4'>压力</style>"
    if reordered:
        result = '<STYLE id="4">压力</STYLE> { v 3 } <style id = "1">能量</style >'
        expected = "<style id='4'>压力</style> {v3} <style id='1'>能量</style>"
    if path == "batch":
        source = "## Here is the input:\n" + json.dumps([{"id": 3, "input": source}])
        result = json.dumps([{"id": 3, "output": result}])
    elif path == "fallback":
        source = "Preserve {v99}. Now translate the following text:\n" + source
    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(lambda _: response(result)))
    tracker = JobExecutionTracker()
    try:
        request = TranslateRequest(
            source,
            "en",
            "zh-CN",
            "plain" if path == "plain" else "llm",
            purpose="fallback" if path == "fallback" else "main",
        )
        pipeline = TranslationPipeline(profile(qps=100), resources, tracker)
        for _ in range(2):
            text = pipeline.translate(request)
            if path == "batch":
                assert json.loads(text) == [{"id": 3, "output": expected}]
            else:
                assert text == expected
        assert tracker.snapshot().cache_hits == int(path != "batch")
    finally:
        resources.close()


def test_input_boundaries_survive_literal_prompt_text_in_a_document():
    from pdftrans.translators.types import SINGLE_INPUT, TranslateResponse
    from pdftrans.translators.validation import validate

    source = f"<style id='7'>energy</style> {SINGLE_INPUT} {BATCH_INPUT}"
    prefix = f"Preserve {{v99}}.\n{SINGLE_INPUT}\n\n"
    single = TranslateRequest(prefix + source, "en", "zh-CN", "llm", "fallback")
    assert not single.is_batch
    with pytest.raises(TranslationError, match="invalid_placeholders"):
        validate(single, TranslateResponse("missing style"))
    payload = json.dumps([{"input": source, "id": 0}])
    batch = TranslateRequest(BATCH_INPUT + "\n\n" + payload, "en", "zh-CN", "llm")
    result = json.dumps(
        [{"id": 0, "output": "<style id='7'>能量</style> 请翻译下列文字，输入如下。"}]
    )
    assert validate(batch, TranslateResponse(result)) == result


def test_compaction_is_opt_in_and_only_changes_json_whitespace(tmp_path):
    sent = []
    marker = "<style id='4'>word</style> {v7}"
    original = '  quote "  \\ tab\t中文 😀\n' + BATCH_INPUT + "  " + marker + "  "
    rows = [{"id": 0, "input": original, "layout_label": "plain text"}]
    prefix = 'Example [ "do  not  modify" ]\n\nGlossary\nA  B\n' + BATCH_INPUT + "\n"
    pretty = prefix + "\n" + json.dumps(rows, indent=2)
    compact = prefix + json.dumps(rows, separators=(",", ":"))
    req = TranslateRequest(pretty, "en", "de", "llm")
    assert req.compact_batch().text == compact
    assert req.compact_batch().compact_batch().text == compact
    assert json.loads(compact[len(prefix) :]) == rows
    outputs = [{"id": 0, "output": "保持  空格"}]
    example = "### Example\nInput:\n" + json.dumps(rows, indent=2)
    example += "\nOutput:\n" + json.dumps(outputs, indent=2)
    full = TranslateRequest(example + "\n\n" + pretty, "en", "de", "llm")
    expected = "### Example\nInput:\n" + json.dumps(rows, separators=(",", ":"))
    expected += "\nOutput:\n" + json.dumps(outputs, separators=(",", ":"))
    assert full.compact_batch().text == expected + "\n\n" + compact
    for path, purpose, text in (
        ("llm", "term", pretty),
        ("llm", "fallback", pretty),
        ("plain", "main", pretty),
        ("llm", "main", prefix + "[bad]"),
        ("llm", "main", prefix + '[{"unknown":  2}]'),
    ):
        assert TranslateRequest(text, "en", "de", path, purpose).compact_batch().text == text

    def serve(request):
        sent.append(json.loads(request.content)["messages"][0]["content"])
        return response(json.dumps([{"id": 0, "output": marker}]))

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(serve))
    try:
        for options in ({}, {"compact_json": True}):
            pipe = TranslationPipeline(
                profile(options=options, qps=100), resources, JobExecutionTracker(), no_cache=True
            )
            pipe.translate(req)
        # The worker connection pickles models. Restoring a job sent by a
        # running older supervisor skips Pydantic's constructor and defaults.
        old = profile(qps=100)
        del old.options.__dict__["compact_json"]
        restored = pickle.loads(pickle.dumps(old))
        TranslationPipeline(restored, resources, JobExecutionTracker(), no_cache=True).translate(
            req
        )
        assert sent == [pretty, compact, pretty]
    finally:
        resources.close()


def test_json_object_mode_avoids_retranslating_a_valid_wrapped_array(tmp_path):
    requests = []
    valid = [{"id": 0, "output": "能量 {v1}"}]
    replies = iter(
        [
            {"translations": valid},
            {"items": valid},
            {"results": valid},
            {"translations": valid, "other": []},
            {"translations": [{"id": False, "output": "词 {v1}"}]},
            {"translations": [{"id": 0, "output": "能量"}]},
            {"unknown": valid},
            {"translations": valid},
        ]
    )

    def handle(request):
        requests.append(json.loads(request.content))
        return response(json.dumps(next(replies)))

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    tracker = JobExecutionTracker()
    req = TranslateRequest(
        BATCH_INPUT + '\n[{"id":0,"input":"energy {v1}"}]',
        "en",
        "zh-CN",
        "llm",
        rate_limit_params={"request_json_mode": True},
    )
    try:
        pipe = TranslationPipeline(
            profile(options={"json_mode": True}, qps=1000), resources, tracker
        )
        for _ in range(3):
            assert json.loads(pipe.translate(req)) == valid
        for _ in range(4):
            with pytest.raises(TranslationError):
                pipe.translate(req)
        assert all(r.get("response_format") == {"type": "json_object"} for r in requests)
        with pytest.raises(TranslationError, match="invalid_json_response"):
            TranslationPipeline(profile(qps=1000), resources, tracker).translate(req)
        assert "response_format" not in requests[-1]
        assert tracker.snapshot().total_tokens == 8 * 17
        assert not (tmp_path / "c").exists()
    finally:
        resources.close()


@pytest.mark.parametrize("bad", ["", "without formula", "{v2}", "<style id='1'>bad</style>"])
def test_only_native_row_fallback_may_signal_a_rejected_translation(bad):
    from pdftrans.translators.types import TranslateResponse
    from pdftrans.translators.validation import validate

    rows = [{"id": 0, "input": "Title"}, {"id": 1, "input": "Equation {v1}"}]
    request = TranslateRequest(BATCH_INPUT + "\n" + json.dumps(rows), "en", "zh-CN", "llm")
    first = {"id": 0, "output": "标题"}
    second = {"id": 1, "output": bad}
    reply = TranslateResponse(json.dumps([first, second]))
    with pytest.raises(TranslationError):
        validate(request, reply)
    assert json.loads(validate(request, reply, native_row_fallback=True)) == [
        first,
        {"id": 1, "output": ""},
    ]
    for broken in (
        [second],
        [second, first],
        [first, first],
        [first, {"id": 1, "output": 1}],
        [first, {"id": 1}],
        [{"id": 0, "output": ""}, second],
    ):
        with pytest.raises(TranslationError):
            validate(request, TranslateResponse(json.dumps(broken)), native_row_fallback=True)


def test_401_stops_admission_while_earlier_request_finishes(tmp_path):
    entered = threading.Barrier(2)
    release = threading.Event()
    calls = []

    def handle(request):
        calls.append(request)
        index = entered.wait(timeout=5)
        if index == 0:
            return response("error", status=401)
        release.wait(3)
        return response("a valid translation")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    tracker = JobExecutionTracker()
    pipe = TranslationPipeline(profile(qps=1000, concurrency=2), resources, tracker, no_cache=True)
    try:
        with futures.ThreadPoolExecutor(max_workers=12) as pool:
            work = [
                pool.submit(pipe.translate, TranslateRequest(str(n), "en", "zh-CN"))
                for n in range(12)
            ]
            assert tracker.cancel_event.wait(3)
            assert tracker.first_fatal_error.code == "401"
            assert len(tracker.in_flight) <= 2
            release.set()
            for future in work:
                with pytest.raises(TranslationError, match="401"):
                    future.result(timeout=4)
        assert len(calls) == 2 and not tracker.in_flight and tracker.snapshot().total_tokens == 34
    finally:
        release.set()
        resources.close()


def test_shared_429_wait_and_retry_permit(tmp_path):
    admitted = []

    def handle(request):
        # Concurrency is one, so the current permit remains the latest until
        # this response returns. Transport arrival times include scheduling
        # delays after admission and cannot measure the quota interval.
        with bucket.gate:
            assert bucket.active == 1
            admitted.append(bucket._last_start)
        if len(admitted) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.32"})
        return response("translation")

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handle))
    config = profile(qps=15, concurrency=1, retry_limit=1)
    first = TranslationPipeline(config, resources, JobExecutionTracker(), no_cache=True)
    second = TranslationPipeline(config, resources, JobExecutionTracker(), no_cache=True)
    bucket = resources.quota._bucket(first.group)
    try:
        with futures.ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(first.translate, TranslateRequest("one", "en", "de"))
            with bucket.gate:
                assert bucket.gate.wait_for(
                    lambda: bucket.backoff_until > 0 and bucket.active == 0, timeout=2
                )
                retry_at = bucket.backoff_until
            b = pool.submit(second.translate, TranslateRequest("two", "en", "de", purpose="test"))
            assert a.result(timeout=4) == b.result(timeout=4) == "translation"
        assert len(admitted) == 3
        assert admitted[1] >= retry_at >= admitted[0] + 0.32
        assert admitted[2] >= admitted[1] + 1 / config.qps
        assert first.tracker.snapshot().retry.calls == 1
    finally:
        resources.close()


@pytest.mark.parametrize("when", ["quota", "backoff"])
def test_cancellation_interrupts_wait(tmp_path, when):
    first = threading.Event()

    def handle(request):
        first.set()
        if when == "backoff":
            return httpx.Response(429, headers={"Retry-After": "60"})
        return response("translation")

    resources = Resources(tmp_path / "cache", transport=httpx.MockTransport(handle))
    tracker = JobExecutionTracker()
    pipe = TranslationPipeline(profile(qps=0.05), resources, tracker, no_cache=True)
    try:
        if when == "quota":
            pipe.translate(TranslateRequest("first", "en", "de"))
        with futures.ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(pipe.translate, TranslateRequest("waiting", "en", "de"))
            assert first.wait(3)
            time.sleep(0.05)
            tracker.cancel()
            with pytest.raises(Cancelled):
                work.result(timeout=1)
        assert tracker.snapshot().main.calls == 1 and not tracker.in_flight
    finally:
        resources.close()


def test_timeout_usage_and_total_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pdftrans.translators import pipeline

    # Spend the budget inside the transport, independent of client startup latency.
    now = time.monotonic()
    monkeypatch.setattr(pipeline, "time", SimpleNamespace(monotonic=lambda: now))

    def timeout(_):
        nonlocal now
        now += 29.9
        raise httpx.ReadTimeout("fixture")

    resources = Resources(tmp_path / "cache", transport=httpx.MockTransport(timeout))
    try:
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(profile(retry_budget_sec=30, retry_limit=5), resources, tracker)
        with pytest.raises(TranslationError, match="timeout"):
            pipe.translate(TranslateRequest("time", "en", "de"))
        assert tracker.snapshot().unknown_usage == 1
        assert tracker.snapshot().retry.calls == 0
    finally:
        resources.close()


def test_cannot_decode_response_is_counted_and_not_resent(tmp_path):
    def bad_response(_):
        raise httpx.DecodingError("unreadable payload")

    resources = Resources(tmp_path / "cache", transport=httpx.MockTransport(bad_response))
    try:
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(profile(qps=100), resources, tracker)
        with pytest.raises(TranslationError, match="invalid_response"):
            pipe.translate(TranslateRequest("source", "en", "de"))
        assert tracker.snapshot().main.calls == tracker.snapshot().unknown_usage == 1
        assert not tracker.in_flight and not resources.cache.stats()["entries"]
    finally:
        resources.close()


def test_context_budget_blocks_network_but_does_not_force_fallback_on_cache_hit(tmp_path):
    resources = Resources(
        tmp_path / "cache", transport=httpx.MockTransport(lambda _: response("译文"))
    )
    tracker = JobExecutionTracker()
    try:
        request = TranslateRequest("a slightly longer original text", "en", "zh-CN")
        assert TranslationPipeline(profile(), resources, tracker).translate(request) == "译文"
        small = TranslationPipeline(profile(options={"context_tokens": 1}), resources, tracker)
        assert small.translate(request) == "译文"
        with pytest.raises(TranslationError, match="context_length"):
            small.translate(TranslateRequest("a different long source text", "en", "zh-CN"))
        assert tracker.snapshot().main.calls == tracker.snapshot().cache_hits == 1
    finally:
        resources.close()


@pytest.mark.parametrize(
    ("text", "path", "purpose", "limit", "reply"),
    [
        ("source", "plain", "main", 16, None),
        ("many tokens " * 40, "llm", "term", 128, None),
        ("中文" * 80, "llm", "fallback", 80, None),
        ("body", "llm", "main", 100, 90),
    ],
)
def test_effective_prompt_budget_without_assets(
    tmp_path, monkeypatch, text, path, purpose, limit, reply
):
    from pdftrans.translators.context import offline_encoding

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    assert offline_encoding() is None
    resources = Resources(
        tmp_path / "db", transport=httpx.MockTransport(lambda _: pytest.fail("sent"))
    )
    tracker = JobExecutionTracker()
    try:
        pipe = TranslationPipeline(
            profile(options={"context_tokens": limit, "max_tokens": reply}), resources, tracker
        )
        with pytest.raises(TranslationError, match="context_length"):
            pipe.translate(TranslateRequest(text, "en", "zh-CN", path, purpose))
        assert tracker.snapshot().total_tokens == tracker.snapshot().main.calls == 0
        assert not tracker.in_flight and not tracker.cancel_event.is_set()
    finally:
        resources.close()


def test_fatal_term_error_wakes_other_term_retries_but_preserves_main(tmp_path, monkeypatch):
    sleeping = threading.Event()
    tracker = JobExecutionTracker()
    wait = tracker.cancel_event.wait

    def backoff(timeout):
        sleeping.set()
        return wait(timeout)

    monkeypatch.setattr(tracker.cancel_event, "wait", backoff)
    replies = iter(
        [
            httpx.Response(503, headers={"Retry-After": "60"}),
            response("bad", status=401),
            response("main"),
        ]
    )
    resources = Resources(
        tmp_path / "cache", transport=httpx.MockTransport(lambda _: next(replies))
    )
    try:
        pipe = TranslationPipeline(profile(qps=1000), resources, tracker)
        term = TranslateRequest("extract", "en", "de", "llm", "term")
        with futures.ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(pipe.translate, term)
            try:
                assert sleeping.wait(2)
                with pytest.raises(TranslationError, match="401"):
                    pipe.translate(term)
                with pytest.raises(TranslationError, match="401"):
                    first.result(timeout=1)
                assert tracker.term_error == "401" and not tracker.cancel_event.is_set()
                assert pipe.translate(TranslateRequest("source", "en", "de")) == "main"
                assert tracker.snapshot().term.calls == 2
                assert tracker.snapshot().retry.calls == 0
            finally:
                tracker.cancel()
    finally:
        resources.close()


def test_term_fatal_does_not_cancel_main(tmp_path):
    replies = iter([response("bad", status=401), response("main")])
    resources = Resources(
        tmp_path / "cache", transport=httpx.MockTransport(lambda r: next(replies))
    )
    tracker = JobExecutionTracker()
    try:
        pipeline = TranslationPipeline(profile(qps=100), resources, tracker)
        for _ in range(2):
            with pytest.raises(TranslationError, match="401"):
                pipeline.translate(
                    TranslateRequest("prompt", "en", "zh-CN", path="llm", purpose="term")
                )
        assert tracker.term_error == "401" and not tracker.cancel_event.is_set()
        assert pipeline.translate(TranslateRequest("ok", "en", "zh-CN")) == "main"
        assert tracker.snapshot().total_tokens == 34
    finally:
        resources.close()


@pytest.mark.parametrize("key", ["token\n", "token\tvalue", " token", "密钥"])
def test_malformed_provider_credentials_rejected_without_io(tmp_path, key):
    from pydantic import SecretStr

    tracker = JobExecutionTracker()
    resources = Resources(
        tmp_path / "c", transport=httpx.MockTransport(lambda _: pytest.fail("sent"))
    )
    try:
        pipeline = TranslationPipeline(
            profile().model_copy(update={"api_key": SecretStr(key)}),
            resources,
            tracker,
            no_cache=True,
        )
        with pytest.raises(TranslationError) as exc:
            pipeline.translate(TranslateRequest("source", "en", "de"))
        assert str(exc.value) == "invalid_credentials"
        assert tracker.first_fatal_error.code == "invalid_credentials"
        assert tracker.snapshot().main.calls == 0 and not tracker.in_flight
    finally:
        resources.close()


def test_shared_group_honors_stricter_active_limit_and_spacing():
    from pdftrans.translators.quota import QuotaManager

    manager = QuotaManager()

    def request(group, rate, concurrency, timeout):
        return manager.permit(group, rate, concurrency, lambda: None, time.monotonic() + timeout)

    with request("same", 10000, 1, 1):
        with (
            pytest.raises(TranslationError, match="retry_budget_exhausted"),
            request("same", 10000, 10, 0.05),
        ):
            pytest.fail("the faster profile bypassed the concurrency limit")
        with request("other", 100, 1, 1):
            pass
    with request("slow", 0.1, 3, 1):
        pass
    with (
        pytest.raises(TranslationError, match="retry_budget_exhausted"),
        request("slow", 1000, 10, 0.05),
    ):
        pytest.fail("the faster profile bypassed the shared interval")
    assert not manager._bucket("same").active


def test_shared_clients_never_replay_provider_cookies(tmp_path):
    def handler(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, headers={"Set-Cookie": "trace=123; Path=/"})

    resources = Resources(tmp_path / "cache", transport=httpx.MockTransport(handler))
    try:
        client = resources.client(False)
        for _ in range(2):
            client.get("https://example.org/")
            assert not client.cookies
    finally:
        resources.close()
