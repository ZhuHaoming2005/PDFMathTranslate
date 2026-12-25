"""Translation text accepted by the engine must contain an actual visible result."""

import json

import pytest

from pdftrans.translators.types import (
    BATCH_INPUT,
    TranslateRequest,
    TranslateResponse,
    TranslationError,
)
from pdftrans.translators.validation import validate


def batch(*sources: str) -> TranslateRequest:
    rows = [{"id": i, "input": source} for i, source in enumerate(sources)]
    return TranslateRequest(BATCH_INPUT + "\n" + json.dumps(rows), "en", "zh-CN", "llm")


@pytest.mark.parametrize("value", ["\u200b \ufeff", "\u2060", "\u200c\u200d", "\ufe0f", "\u202a"])
def test_formatting_alone_cannot_replace_text_or_an_emphasized_word(value):
    with pytest.raises(TranslationError, match="empty_response"):
        validate(TranslateRequest("source", "en", "de"), TranslateResponse(value))
    req = TranslateRequest("<style id='2'>energy</style> {v1}", "en", "zh-CN")
    with pytest.raises(TranslationError, match="invalid_placeholders"):
        validate(req, TranslateResponse(f"<style id='2'>{value}</style> 能量 {{v1}}"))


def test_formula_in_style_does_not_mask_missing_word():
    req = TranslateRequest("For <style id='2'>energy {v1}</style>", "en", "zh-CN")
    result = TranslateResponse("用于能量<style id='2'>{v1}</style>")
    with pytest.raises(TranslationError, match="invalid_placeholders"):
        validate(req, result)
    same = TranslateRequest("For <style id='2'>{v1}</style>", "en", "zh-CN")
    assert validate(same, result) == result.text


def test_real_text_keeps_its_direction_and_joining_characters():
    result = TranslateResponse("می\u200cروم \u2066ABC\u2069 👩\u200d🔬")
    assert validate(TranslateRequest("Leaving now", "en", "fa"), result) == result.text


@pytest.mark.parametrize("bad", ["\u2060", "bad\ud800", "bad\x00value"])
def test_bad_unicode_only_retries_the_affected_row(bad):
    with pytest.raises(TranslationError):
        validate(TranslateRequest("source", "en", "de"), TranslateResponse(bad))
    data = [{"id": 0, "output": "保留"}, {"id": 1, "output": bad}]
    req = batch("keep", "broken")
    result = validate(req, TranslateResponse(json.dumps(data)), native_row_fallback=True)
    assert json.loads(result) == [data[0], {"id": 1, "output": ""}]
    term = TranslateRequest("terms", "en", "zh-CN", "llm", "term")
    with pytest.raises(TranslationError, match="invalid_json_response"):
        validate(term, TranslateResponse(json.dumps([{"src": "broken", "tgt": bad}])))


@pytest.mark.parametrize(
    "reply",
    [
        '[{"id":3,"id":0,"output":"word"}]',
        '[{"id":0,"output":"first","output":"second"}]',
        '{"items":[],"items":[{"id":0,"output":"word"}]}',
    ],
)
def test_ambiguous_json_must_not_be_used_for_a_translation(reply):
    with pytest.raises(TranslationError, match="invalid_json_response"):
        validate(batch("source"), TranslateResponse(reply), json_object=True)


def test_formula_order_can_change_but_counts_and_containing_styles_cannot():
    req = TranslateRequest("Apply {v0} to {v1} then {v0}", "en", "zh-CN")
    assert validate(req, TranslateResponse("对{ V 1 }应用{v0}和{v0}")) == "对{v1}应用{v0}和{v0}"
    with pytest.raises(TranslationError, match="invalid_placeholders"):
        validate(req, TranslateResponse("对{v1}应用{v1}和{v0}"))

    source = "<style id='1'>one <style id='2'>two</style></style>"
    for broken in (
        "<style id='1'>一</style><style id='2'>二</style>",
        "<style id='2'>二<style id='1'>一</style></style>",
        "<style id='1'>一<style id='2'>二</style>",
        "</style><style id='1'>一<style id='2'>二</style>",
    ):
        with pytest.raises(TranslationError, match="invalid_placeholders"):
            validate(TranslateRequest(source, "en", "zh-CN"), TranslateResponse(broken))


def test_repeated_style_ids_match_structure_instead_of_source_order():
    def span(content):
        return f"<style id='1'>{content}</style>"

    req = TranslateRequest(span("alpha") + span("{v0}"), "en", "zh-CN")
    valid = span("{v0}") + span("阿尔法")
    assert validate(req, TranslateResponse(valid.replace("'", '"'))) == valid
    for broken in (span("{v0}阿尔法") + span(""), span("{v0}") + span("") + "阿尔法"):
        with pytest.raises(TranslationError, match="invalid_placeholders"):
            validate(req, TranslateResponse(broken))

    nested = "<style id='2'>{v1}</style>"
    req = TranslateRequest(span(nested + "{v0}") + span("alpha"), "en", "zh-CN")
    valid = span("阿尔法") + span("{v0}" + nested)
    assert validate(req, TranslateResponse(valid)) == valid
    with pytest.raises(TranslationError, match="invalid_placeholders"):
        validate(req, TranslateResponse(span(nested) + span("阿尔法{v0}")))


def test_reordered_repeated_styles_do_not_trigger_batch_retry():
    source = "<style id='2'>theorem</style><style id='2'>{v5}</style>"
    reply = "<style id='2'>{v5}</style><style id='2'>定理</style>"
    items = [{"id": 0, "output": reply}, {"id": 1, "output": "证明"}]
    result = validate(
        batch(source, "proof"), TranslateResponse(json.dumps(items)), native_row_fallback=True
    )
    assert json.loads(result) == items
