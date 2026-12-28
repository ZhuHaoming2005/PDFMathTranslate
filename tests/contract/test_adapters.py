import json

import httpx
import pytest

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.engine.babeldoc.bridge import BabelDOCTranslatorBridge
from pdftrans.translators.pipeline import Resources, TranslationPipeline
from pdftrans.translators.presets import PRESETS
from pdftrans.translators.registry import ADAPTERS, provider_schema
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslateRequest, TranslationError

OPENAI = {
    "choices": [{"message": {"content": "译文"}, "finish_reason": "stop"}],
    "usage": {
        "prompt_tokens": 10,
        "completion_tokens": 2,
        "total_tokens": 12,
        "prompt_tokens_details": {"cached_tokens": 4},
    },
}
MT = [{"translations": [{"text": "译文"}]}]
CASES = {
    "openai_compatible": ("/chat/completions", "authorization", "Bearer fake", OPENAI),
    "azure_openai": ("/openai/deployments/demo/chat/completions", "api-key", "fake", OPENAI),
    "qwen_mt": ("/chat/completions", "authorization", "Bearer fake", OPENAI),
    "anthropic": (
        "/messages",
        "x-api-key",
        "fake",
        {
            "content": [{"type": "text", "text": "译文"}],
            "usage": {"input_tokens": 6, "output_tokens": 2, "cache_read_input_tokens": 4},
        },
    ),
    "deepl": (
        "/translate",
        "authorization",
        "DeepL-Auth-Key fake",
        {"translations": [{"text": "译文", "billed_characters": 6}]},
    ),
    "azure_mt": ("/translate", "ocp-apim-subscription-key", "fake", MT),
    "bing": ("/translate", "authorization", "Bearer fake", MT),
    "google": (
        "",
        "x-goog-api-key",
        "fake",
        {"data": {"translations": [{"translatedText": "译文"}]}},
    ),
    "tencent_mt": (
        "/",
        "authorization",
        "TC3-HMAC-SHA256 Credential=example/",
        {"Response": {"TargetText": "译文", "UsedAmount": 6}},
    ),
}


def fake_profile(name, **more):
    return ProviderProfile(
        provider=name,
        endpoint="http://fixture.local/v1",
        model="demo",
        qps=10000,
        api_key="example:fake" if name == "tencent_mt" else "fake",
        **more,
    )


@pytest.mark.parametrize("provider", CASES)
def test_extract_usage_once_per_successful_response(provider, tmp_path, monkeypatch):
    payload = CASES[provider][3]
    resources = Resources(
        tmp_path / "c", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    adapter = ADAPTERS[provider]
    usage = adapter.usage
    reads = []

    def observe(data):
        reads.append(data)
        return usage(data)

    monkeypatch.setattr(adapter, "usage", observe)
    try:
        pipe = TranslationPipeline(fake_profile(provider), resources, JobExecutionTracker())
        assert pipe.translate(TranslateRequest("test", "en", "zh-CN")) == "译文"
        assert reads == [payload]
    finally:
        resources.close()


@pytest.mark.parametrize(
    "reason", ["refusal", "pause_turn", "tool_use", "model_context_window_exceeded", "max_tokens"]
)
def test_incomplete_anthropic_answer_is_billed_but_never_reused(tmp_path, reason):
    payload = {**CASES["anthropic"][3], "stop_reason": reason}
    resources = Resources(
        tmp_path / "c", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    tracker = JobExecutionTracker()
    try:
        pipe = TranslationPipeline(fake_profile("anthropic"), resources, tracker)
        with pytest.raises(TranslationError):
            pipe.translate(TranslateRequest("test", "en", "zh-CN"))
        assert tracker.snapshot().main.total_tokens == 12
        assert resources.cache.stats()["entries"] == 0
    finally:
        resources.close()


@pytest.mark.parametrize(
    "details", ["unknown", [1], {"cached_tokens": -1}, {"cached_tokens": True}]
)
def test_bad_optional_usage_field_cannot_discard_confirmed_tokens(details):
    usage = ADAPTERS["openai_compatible"].usage(
        {"usage": {"prompt_tokens": "8", "completion_tokens": 2, "prompt_tokens_details": details}}
    )
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (8, 2, 10)
    assert usage.cached_tokens == 0


def test_usage_fields_are_independent_and_cache_tokens_are_counted_once():
    raw = {"input_tokens": 3, "output_tokens": 2, "cache_read_input_tokens": 7}
    provider = ADAPTERS["anthropic"]
    partial = provider.usage({"usage": {**raw, "cache_creation_input_tokens": "unknown"}})
    assert (partial.prompt_tokens, partial.cached_tokens, partial.total_tokens) == (10, 7, 12)
    full = provider.usage({"usage": {**raw, "cache_creation_input_tokens": 1, "total_tokens": 13}})
    assert (full.prompt_tokens, full.cached_tokens, full.total_tokens) == (11, 7, 13)
    bad = ADAPTERS["openai_compatible"].usage(
        {"usage": {"prompt_tokens": -3, "completion_tokens": 2, "total_tokens": -1}}
    )
    assert (bad.prompt_tokens, bad.completion_tokens, bad.total_tokens) == (0, 2, 2)
    assert not ADAPTERS["deepl"].usage({"translations": [{"billed_characters": -9}]}).characters
    assert not ADAPTERS["tencent_mt"].usage({"Response": {"UsedAmount": 2.5}}).characters


@pytest.mark.parametrize("provider", ["azure_mt", "bing", "google", "deepl"])
def test_one_text_request_does_not_accept_an_ambiguous_translation_list(provider):
    data = json.loads(json.dumps(CASES[provider][3]))
    parent = data[0] if isinstance(data, list) else data.get("data", data)
    parent["translations"] *= 2
    with pytest.raises(TranslationError, match="invalid_response"):
        ADAPTERS[provider].parse(data)


def test_openai_refusal_with_visible_message_is_not_a_translation():
    data = {"choices": [{"message": {"content": "An explanation", "refusal": "declined"}}]}
    with pytest.raises(TranslationError, match="invalid_response"):
        ADAPTERS["openai_compatible"].parse(data)


@pytest.mark.parametrize("provider", ["deepl", "google", "azure_mt", "bing"])
def test_inline_text_remains_translatable(provider, tmp_path):
    req = TranslateRequest("x < y & z <style id='13'>energy</style> {v0} &amp;", "en", "zh-CN")
    calls = []

    def send(request):
        calls.append(request)
        body = json.loads(request.content)
        if provider == "deepl":
            assert body["tag_handling"] == "xml"
            assert body["ignore_tags"] == ["ph"]
            assert body["non_splitting_tags"] == ["span", "ph"]
            text = body["text"][0]
            formula = "<ph>{v0}</ph>"
        else:
            if provider == "google":
                assert body["format"] == "html"
                text = body["q"]
            else:
                assert request.url.params["textType"] == "html"
                text = body[0]["Text"]
            formula = '<span class="notranslate">{v0}</span>'
        assert text == (
            '<p>x &lt; y &amp; z <span id="pdftrans-13">energy</span> ' + formula + " &amp;amp;</p>"
        )
        translated = text.replace("energy", "能量")
        if provider == "google":
            result = {"data": {"translations": [{"translatedText": translated}]}}
        elif provider == "deepl":
            result = {"translations": [{"text": translated, "billed_characters": 21}]}
        else:
            result = [{"translations": [{"text": translated}]}]
        return httpx.Response(200, json=result)

    resources = Resources(tmp_path / "cache.db", transport=httpx.MockTransport(send))
    try:
        tracker = JobExecutionTracker()
        pipeline = TranslationPipeline(fake_profile(provider), resources, tracker)
        for _ in range(2):
            assert pipeline.translate(req) == req.text.replace("energy", "能量")
        assert len(calls) == 1 and tracker.snapshot().cache_hits == 1
        if provider == "deepl":
            assert tracker.snapshot().main.characters == 21
    finally:
        resources.close()


@pytest.mark.parametrize(
    "output",
    [
        "<p>能量</p>",
        '<span id="pdftrans-2">能量</span>',
        '<p><span id="pdftrans-1">能量</p>',
        '<span id="pdftrans-1"><div>能量</div></span>',
        '<span id="pdftrans-1"><!--能量--></span>',
    ],
)
def test_invalid_mt_markup_never_enters_cache(output, tmp_path):
    resources = Resources(
        tmp_path / "cache.db",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"translations": [{"text": output}]})
        ),
    )
    try:
        pipeline = TranslationPipeline(fake_profile("deepl"), resources, JobExecutionTracker())
        with pytest.raises(TranslationError, match="invalid_placeholders"):
            pipeline.translate(TranslateRequest("<style id='1'>energy</style>", "en", "zh-CN"))
        assert resources.cache.stats()["entries"] == 0
    finally:
        resources.close()


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_presets_default_url_http_fields_and_json(preset, tmp_path):
    info = PRESETS[preset]
    profile = ProviderProfile(preset=preset, api_key="a", options={"json_mode": True}, qps=10000)
    calls = []

    def send(request):
        calls.append(request)
        assert str(request.url) == info.endpoint + "/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == info.model
        assert body["messages"] == [{"role": "user", "content": "test"}]
        assert ("response_format" in body) == info.json_mode
        if info.json_mode:
            assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={**OPENAI, "choices": [{"message": {"content": '[{"id":1,"output":"译文"}]'}}]},
        )

    resources = Resources(tmp_path / "cache.db", transport=httpx.MockTransport(send))
    try:
        req = TranslateRequest(
            "test", "en", "zh-CN", path="llm", rate_limit_params={"request_json_mode": True}
        )
        tracker = JobExecutionTracker()
        pipeline = TranslationPipeline(profile, resources, tracker)
        pipeline.translate(req)
        pipeline = TranslationPipeline(
            ProviderProfile(preset=preset, api_key="b", options={"json_mode": True}, qps=10000),
            resources,
            tracker,
        )
        pipeline.translate(req)
        assert [r.headers["Authorization"] for r in calls] == ["Bearer a", "Bearer b"]
        assert tracker.snapshot().main.total_tokens == 24
        assert tracker.snapshot().main.cached_tokens == 8
        assert not (tmp_path / "cache.db").exists()
    finally:
        resources.close()


@pytest.mark.parametrize(
    ("mode", "effort"),
    [(None, None), (None, "low"), ("disabled", "max"), ("enabled", "high"), ("enabled", None)],
)
def test_deepseek_effective_body(mode, effort):
    p = ProviderProfile(
        preset="deepseek", options={"thinking_mode": mode, "reasoning_effort": effort}
    )
    body = ADAPTERS[p.provider].prepare(p, TranslateRequest("a", "en", "zh-CN")).body
    assert body.get("thinking") == ({"type": mode} if mode else None)
    assert body.get("reasoning_effort") == (effort if mode != "disabled" else None)


@pytest.mark.parametrize(
    ("provider", "preset"),
    [(name, None) for name in sorted(ADAPTERS)]
    + [("openai_compatible", name) for name in sorted(PRESETS)],
)
def test_provider_contract(provider, preset, tmp_path):
    # Keep the same 100-token input + framing budget for the adapter that
    # supplies a default output limit even when the profile omits it.
    budget = 100 + (4096 if provider == "anthropic" else 0)
    profile = fake_profile(
        provider, preset=preset, options={"region": "local", "context_tokens": budget}
    )
    path, auth, prefix, body = CASES[provider]
    calls = []

    def send(request):
        calls.append(request)
        assert request.url.path == "/v1" + path
        assert request.headers[auth].startswith(prefix)
        _check_provider_payload(provider, request)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "busy"})
        if len(calls) == 3:
            return httpx.Response(401, json=body)
        return httpx.Response(200, json=body)

    resources = Resources(tmp_path / "cache.db", transport=httpx.MockTransport(send))
    try:
        tracker = JobExecutionTracker()
        pipe = TranslationPipeline(profile, resources, tracker, no_cache=True)
        assert pipe.translate(TranslateRequest("source", "en", "zh-CN")) == "译文"
        assert tracker.snapshot().main.calls == tracker.snapshot().retry.calls == 1
        if provider in {"openai_compatible", "anthropic", "azure_openai", "qwen_mt"}:
            assert tracker.snapshot().retry.total_tokens == 12
            assert tracker.snapshot().retry.cached_tokens == 4
        if provider in {"deepl", "tencent_mt"}:
            assert tracker.snapshot().retry.characters == 6
        with pytest.raises(TranslationError, match="context_length"):
            pipe.translate(
                TranslateRequest(
                    "source", "en", "zh-CN", rate_limit_params={"paragraph_token_count": 101}
                )
            )
        for _ in range(2):
            with pytest.raises(TranslationError, match="401"):
                pipe.translate(TranslateRequest("source", "en", "zh-CN"))
        assert len(calls) == 3
        assert tracker.first_fatal_error is not None
        assert not (tmp_path / "cache.db").exists()
    finally:
        resources.close()


def _check_provider_payload(provider, request):
    payload = json.loads(request.content)
    if provider in {"azure_mt", "bing"}:
        assert request.url.params["to"] == "zh-Hans"
        assert request.url.params["from"] == "en"
        assert payload == [{"Text": "source"}]
    elif provider == "deepl":
        assert payload["source_lang"] == "EN" and payload["target_lang"] == "ZH-HANS"
        assert payload["text"] == ["source"]
    elif provider == "google":
        assert payload == {"q": "source", "source": "en", "target": "zh-CN", "format": "text"}
    elif provider == "tencent_mt":
        assert payload["SourceText"] == "source" and payload["Target"] == "zh"
        assert request.headers["x-tc-action"] == "TextTranslate"
    elif provider == "qwen_mt":
        assert payload["translation_options"] == {
            "source_lang": "English",
            "target_lang": "Chinese",
        }
        assert payload["messages"][0]["content"] == "source"
    else:
        assert "Translate the following text from en to zh-CN." in payload["messages"][0]["content"]
        if provider == "azure_openai":
            assert "model" not in payload and "api-version" in request.url.params
        if provider == "anthropic":
            assert "anthropic-version" in request.headers


def test_bridge_probe_templates_placeholders_separate_counters(tmp_path):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 2:
            return httpx.Response(200, json={**OPENAI, "choices": [{"message": {"content": "[]"}}]})
        return httpx.Response(200, json=OPENAI)

    resources = Resources(tmp_path / "c", transport=httpx.MockTransport(handler))
    try:
        opts = JobOptions()
        tracker = JobExecutionTracker()
        p = fake_profile("openai_compatible", options={"json_mode": True})
        main = BabelDOCTranslatorBridge(p, opts, resources, tracker)
        term = BabelDOCTranslatorBridge(p, opts, resources, tracker, term=True)
        mt = BabelDOCTranslatorBridge(fake_profile("deepl"), opts, resources, tracker)
        assert main.do_llm_translate(None) is None
        with pytest.raises(NotImplementedError):
            mt.do_llm_translate(None)
        assert not calls
        assert main.translate("short") == "译文"
        assert main.token_count.value == 12 and term.token_count.value == 0
        assert term.llm_translate("raw", {"request_json_mode": True}) == "[]"
        assert calls[1]["messages"][0]["content"] == "raw"
        assert "response_format" not in calls[0]
        assert term.cache_hit_prompt_token_count.value == 4 and main.prompt_token_count.value == 10
        assert main.get_formular_placeholder(4)[0] == "{v4}"
        assert main.get_rich_text_left_placeholder(3)[0] == "<style id='3'>"
        assert main.get_rich_text_right_placeholder(3)[0] == "</style>"
    finally:
        resources.close()


@pytest.mark.parametrize("provider", sorted(ADAPTERS))
def test_json_mode_is_only_applied_to_eligible_requests(provider):
    configured = fake_profile(provider, options={"json_mode": True})
    adapter = ADAPTERS[provider]
    ordinary = TranslateRequest("text", "en", "zh-CN")
    structured = TranslateRequest(
        "prompt", "en", "zh-CN", path="llm", rate_limit_params={"request_json_mode": True}
    )
    assert "response_format" not in adapter.prepare(configured, ordinary).body
    assert "response_format" not in adapter.prepare(fake_profile(provider), structured).body
    body = adapter.prepare(configured, structured).body
    if provider in {"openai_compatible", "azure_openai"}:
        assert body["response_format"] == {"type": "json_object"}
    else:
        assert "response_format" not in body


@pytest.mark.parametrize(
    ("name", "output", "fatal", "retryable"),
    [
        ("AuthFailure.SignatureFailure", "401", True, False),
        ("UnauthorizedOperation", "401", True, False),
        ("RequestLimitExceeded", "429", False, True),
        ("InternalError", "provider_error", False, True),
        ("InvalidParameter", "provider_error", False, False),
    ],
)
def test_provider_error_in_http_200(name, output, fatal, retryable):
    with pytest.raises(TranslationError) as problem:
        ADAPTERS["tencent_mt"].parse({"Response": {"Error": {"Code": name}}})
    error = problem.value
    assert (error.code, error.fatal, error.retryable) == (output, fatal, retryable)


@pytest.mark.parametrize("provider", sorted(ADAPTERS))
def test_malformed_success_is_never_billed_as_valid_or_cached(provider, tmp_path):
    resources = Resources(
        tmp_path / "test.db",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"unknown": [1]})),
    )
    tracker = JobExecutionTracker()
    try:
        pipeline = TranslationPipeline(fake_profile(provider), resources, tracker)
        with pytest.raises(TranslationError, match="invalid_response"):
            pipeline.translate(TranslateRequest("source", "en", "zh-CN"))
        assert tracker.snapshot().main.calls == 1
        assert resources.cache.stats()["entries"] == 0
    finally:
        resources.close()


@pytest.mark.parametrize(
    "effort", [None, "none", "minimal", "low", "medium", "high", "xhigh", "max"]
)
@pytest.mark.parametrize("provider", ["openai_compatible", "azure_openai"])
def test_reasoning_effort(provider, effort):
    profile = fake_profile(provider, options={"reasoning_effort": effort})
    body = ADAPTERS[provider].prepare(profile, TranslateRequest("hello", "en", "zh-CN")).body
    assert "thinking" not in body
    if effort is None:
        assert "reasoning_effort" not in body
    else:
        assert body["reasoning_effort"] == effort


def test_provider_specific_reasoning_options():
    with pytest.raises(ValueError):
        fake_profile("deepl", options={"reasoning_effort": "high"})
    with pytest.raises(ValueError):
        fake_profile("openai_compatible", preset="deepseek", options={"reasoning_effort": "medium"})


def test_all_advertised_efforts_reach_provider_requests():
    schema = provider_schema(include_schema=False)
    targets = [(item["id"], None, item["reasoning_levels"]) for item in schema["providers"]]
    targets.extend(
        ("openai_compatible", name, item["reasoning_levels"])
        for name, item in schema["presets"].items()
    )
    for provider, preset, levels in targets:
        assert bool(levels) == ADAPTERS[provider].llm
        if not levels:
            with pytest.raises(ValueError):
                fake_profile(provider, options={"reasoning_effort": "high"})
        for effort in (None, *levels):
            profile = fake_profile(provider, preset=preset, options={"reasoning_effort": effort})
            body = (
                ADAPTERS[provider].prepare(profile, TranslateRequest("hello", "en", "zh-CN")).body
            )
            if not effort:
                assert "output_config" not in body and "reasoning_effort" not in body
            elif provider == "anthropic":
                assert body["output_config"] == {"effort": effort}
                assert "reasoning_effort" not in body
            else:
                assert body["reasoning_effort"] == effort
                assert "output_config" not in body
