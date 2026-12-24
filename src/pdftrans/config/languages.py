"""Normalize language tags at the public boundary and map vendor-specific codes."""

import re

_ALIASES = {
    "zh": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-hant": "zh-TW",
    "zh-hk": "zh-TW",
    "zh-sg": "zh-CN",
    "iw": "he",
}


def normalize_language(value: str) -> str:
    tag = value.strip().replace("_", "-").lower()
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2,4})?", tag):
        raise ValueError("Expected a language code such as en or zh-CN")
    if tag in _ALIASES:
        return _ALIASES[tag]
    language, _, region = tag.partition("-")
    if not region:
        return language
    return language + "-" + (region.upper() if len(region) == 2 else region.title())


def language_for(provider: str, code: str, *, source: bool = False) -> str:
    tag = normalize_language(code)
    if provider == "deepl":
        if source:
            return tag.split("-")[0].upper()
        return {"zh-CN": "ZH-HANS", "zh-TW": "ZH-HANT"}.get(tag, tag.upper())
    if provider in {"azure_mt", "bing"}:
        return {"zh-CN": "zh-Hans", "zh-TW": "zh-Hant"}.get(tag, tag)
    if provider == "tencent_mt":
        return {"zh-CN": "zh", "zh-TW": "zh-TW"}.get(tag, tag.split("-")[0])
    if provider == "qwen_mt":
        return {
            "zh-CN": "Chinese",
            "zh-TW": "Traditional Chinese",
            "en": "English",
            "fr": "French",
            "de": "German",
            "ja": "Japanese",
            "ko": "Korean",
            "es": "Spanish",
            "it": "Italian",
            "ru": "Russian",
            "pt": "Portuguese",
            "ar": "Arabic",
        }.get(tag, tag)
    return tag
