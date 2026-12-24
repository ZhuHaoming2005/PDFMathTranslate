"""Validate the response against the actual input, excluding example placeholders."""

import json
import re
import unicodedata
from itertools import zip_longest

from .types import TranslateRequest, TranslateResponse, TranslationError

_TAG = re.compile(
    r"\{\s*v\s*(?P<formula>\d+)\s*\}"
    r"""|<\s*style\s+id\s*=\s*(?P<quote>['"])\s*(?P<style>\d+)\s*(?P=quote)\s*>"""
    r"|<\s*/\s*style\s*>",
    re.IGNORECASE,
)
_THINK = re.compile(r"^\s*<think(?:ing)?>.*?</think(?:ing)?>\s*", re.DOTALL | re.IGNORECASE)
_INVALID = re.compile(r"[\x00\ud800-\udfff]")


def has_text(value: str) -> bool:
    """Require visible content without removing joiners, marks or direction controls."""
    return any(
        not char.isspace() and unicodedata.category(char) not in {"Cc", "Cf", "Mn", "Me"}
        for char in value
    )


def valid_text(value: object) -> bool:
    return isinstance(value, str) and not _INVALID.search(value) and has_text(value)


def _placeholders(source: str, result: str) -> list[str]:
    """Return alternating text and original tags. Count text inside each style independently."""
    pieces: list[str] = []
    styles: list[tuple[int, int]] = []
    start = offset = source_runs = target_runs = 0
    for left, right in zip_longest(_TAG.finditer(source), _TAG.finditer(result)):
        if (
            left is None
            or right is None
            or left.group("formula", "style") != right.group("formula", "style")
        ):
            raise TranslationError("invalid_placeholders")
        content = result[offset : right.start()]
        if styles:
            source_runs += has_text(source[start : left.start()])
            target_runs += has_text(content)
        if left["style"]:
            styles.append((source_runs, target_runs))
        elif not left["formula"] and styles:
            before, after = styles.pop()
            if source_runs > before and target_runs == after:
                raise TranslationError("invalid_placeholders")
        pieces.extend((content, left[0]))
        start, offset = left.end(), right.end()
    pieces.append(result[offset:])
    return pieces


def _single(source: str, result: str) -> str:
    if _INVALID.search(result):
        raise TranslationError("invalid_response")
    if not has_text(result):
        raise TranslationError("empty_response")
    pieces = _placeholders(source, result)
    plain_source = _TAG.sub("", source).strip()
    plain_result = "".join(pieces[::2]).strip()
    if plain_source and not has_text(plain_result):
        raise TranslationError("empty_response")
    if len(plain_source) > 60 and len(plain_result) < len(plain_source) * 0.08:
        raise TranslationError("short_response")
    return "".join(pieces)


def _check_rows(inputs: list, items: list, native_row_fallback: bool) -> bool:
    # Keep the all-or-nothing contract for structural defects: a missing or
    # reordered ID makes it unsafe to attribute even a plausible translation.
    if not inputs or len(inputs) != len(items):
        raise ValueError
    for src, dst in zip(inputs, items, strict=True):
        if (
            type(dst["id"]) is not type(src["id"])
            or src["id"] != dst["id"]
            or not isinstance(src["input"], str)
            or not isinstance(dst["output"], str)
        ):
            raise ValueError
    selective = (
        native_row_fallback
        and len(inputs) > 1
        and all(type(row["id"]) is int and row["id"] == i for i, row in enumerate(inputs))
    )
    changed = False
    for src, dst in zip(inputs, items, strict=True):
        try:
            normalized = _single(src["input"], dst["output"])
        except TranslationError:
            if not selective:
                raise
            # BabelDOC 0.8.2 retries an empty row with its own single-paragraph
            # template. Never forward the damaged text or cache this group.
            normalized = ""
        if normalized != dst["output"]:
            dst["output"] = normalized
            changed = True
    if all(not row["output"] for row in items):
        raise TranslationError("empty_response")
    return changed


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    """A repeated key makes both a provider reply and its native evidence ambiguous."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous JSON fields")
    return fields


def _structured(
    req: TranslateRequest, text: str, json_object: bool, native_row_fallback: bool
) -> str:
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    items = json.loads(text, object_pairs_hook=unique_fields)
    prefix, source = req.input_parts()
    # Unwrap only a recognized, unambiguous wrapper in explicit object mode.
    changed = False
    if (
        json_object
        and req.is_batch
        and prefix
        and isinstance(items, dict)
        and len(items) == 1
        and next(iter(items)) in {"translations", "items", "results"}
    ):
        items = next(iter(items.values()))
        changed = True
    if not isinstance(items, list):
        raise ValueError
    if req.purpose == "term":
        for item in items:
            if not all(valid_text(item[key]) for key in ("src", "tgt")):
                raise ValueError
    elif prefix:
        changed |= _check_rows(json.loads(source), items, native_row_fallback)
    elif not items or not all(valid_text(row.get("output")) for row in items):
        raise ValueError
    return json.dumps(items, ensure_ascii=False) if changed else text


def validate(
    req: TranslateRequest,
    response: TranslateResponse,
    *,
    json_object: bool = False,
    native_row_fallback: bool = False,
) -> str:
    if response.truncated:
        raise TranslationError("truncated_response")
    if not isinstance(response.text, str):
        raise TranslationError("invalid_response")
    text = _THINK.sub("", response.text).strip()
    if not text or text.lower().startswith(("<think>", "<thinking>")):
        raise TranslationError("empty_response")
    if req.purpose == "term" or req.is_batch:
        try:
            return _structured(req, text, json_object, native_row_fallback)
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError) as exc:
            raise TranslationError("invalid_json_response") from exc
    source = req.input_parts()[1].strip()
    text = _single(source, text)
    if text.startswith(("{", "[")) and not source.startswith(("{", "[")):
        try:
            if isinstance(json.loads(text), (list, dict)):
                raise TranslationError("invalid_response")
        except ValueError:
            pass
        except RecursionError as exc:
            raise TranslationError("invalid_response") from exc
    return text


def valid_cached_single(req: TranslateRequest, value: str) -> bool:
    """Older entries may predate the current placeholder and text rules."""
    try:
        return validate(req, TranslateResponse(value)) == value
    except TranslationError:
        return False
