"""Validate the response against the actual input, excluding example placeholders."""

import json
import re
import unicodedata
from collections import Counter, defaultdict, deque
from collections.abc import Iterator

from .numbers import number_issue
from .types import TranslateRequest, TranslateResponse, TranslationError, is_rows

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


type _Key = tuple[str, str, str | None]
type _Shape = tuple[str, tuple[int, ...]]
type _Token = tuple[_Key, re.Match[str], str, int, bool]


def _tokens(text: str, shapes: dict[_Shape, int]) -> Iterator[_Token]:
    """Intern unordered subtrees so repeated style IDs retain their own formulas."""
    stack: list[tuple[str, int, list[int]]] = []
    visible = offset = 0
    for match in _TAG.finditer(text):
        content = text[offset : match.start()]
        visible += has_text(content)
        parent = stack[-1][0] if stack else None
        filled = False
        node = 0
        if match["formula"]:
            key = ("formula", match["formula"], parent)
            shape = ("v" + match["formula"], ())
            node = shapes.setdefault(shape, len(shapes) + 1)
        elif match["style"]:
            key = ("open", match["style"], parent)
            stack.append((match["style"], visible, []))
        elif stack:
            style, start, children = stack.pop()
            key = ("close", style, stack[-1][0] if stack else None)
            filled = visible > start
            shape = (style, tuple(sorted(children)))
            node = shapes.setdefault(shape, len(shapes) + 1)
        else:
            raise TranslationError("invalid_placeholders")
        if node and stack:
            stack[-1][2].append(node)
        yield key, match, content, node, filled
        offset = match.end()
    if stack:
        raise TranslationError("invalid_placeholders")


def _placeholders(source: str, result: str) -> list[str]:
    """Match structure independently of sibling order and restore source spelling."""
    if not ("<" in source or "{" in source or "<" in result or "{" in result):
        return [result]
    shapes: dict[_Shape, int] = {}
    expected: defaultdict[tuple[_Key, int], deque[str]] = defaultdict(deque)
    required: Counter[tuple[_Key, int]] = Counter()
    for key, tag, _, node, filled in _tokens(source, shapes):
        expected[key, node].append(tag[0])
        if filled:
            required[key, node] += 1

    pieces: list[str] = []
    offset = 0
    for key, tag, content, node, filled in _tokens(result, shapes):
        if not (originals := expected.get((key, node))):
            raise TranslationError("invalid_placeholders")
        if filled:
            required[key, node] -= 1
        pieces.extend((content, originals.popleft()))
        offset = tag.end()
    if any(expected.values()) or any(count > 0 for count in required.values()):
        raise TranslationError("invalid_placeholders")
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


def _check_rows(
    inputs: list[dict[str, object]], items: list[dict[str, object]], native_row_fallback: bool
) -> bool:
    # Keep the all-or-nothing contract for structural defects: a missing or
    # reordered ID makes it unsafe to attribute even a plausible translation.
    if not inputs or len(inputs) != len(items):
        raise ValueError
    for src, dst in zip(inputs, items, strict=True):
        if type(dst["id"]) is not type(src["id"]) or src["id"] != dst["id"]:
            raise ValueError
    selective = (
        native_row_fallback
        and len(inputs) > 1
        and all(type(row["id"]) is int and row["id"] == i for i, row in enumerate(inputs))
    )
    changed = False
    for src, dst in zip(inputs, items, strict=True):
        try:
            original, output = src["input"], dst["output"]
            if not isinstance(original, str) or not isinstance(output, str):
                raise ValueError
            normalized = _single(original, output)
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


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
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
    items: dict[str, object] | list[object] | None = json.loads(
        text, object_pairs_hook=unique_fields
    )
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
        rows = next(iter(items.values()))
        changed = True
    else:
        rows = items
    if not is_rows(rows):
        raise ValueError
    if req.purpose == "term":
        for item in rows:
            if not all(valid_text(item[key]) for key in ("src", "tgt")):
                raise ValueError
    elif prefix:
        inputs = json.loads(source)
        if not is_rows(inputs):
            raise ValueError
        changed |= _check_rows(inputs, rows, native_row_fallback)
    elif not rows or not all(valid_text(row.get("output")) for row in rows):
        raise ValueError
    return json.dumps(rows, ensure_ascii=False) if changed else text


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
        return validate(req, TranslateResponse(value)) == value and not number_issue(
            req.input_parts()[1], value
        )
    except TranslationError:
        return False
