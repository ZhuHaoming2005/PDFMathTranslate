"""Read one stage at a time, including on Python versions before 3.14."""

import sys
import unicodedata
from importlib import import_module
from pathlib import Path
from typing import Annotated, Any, TypedDict, cast

from pydantic import AfterValidator, TypeAdapter, with_config

zstd = import_module("compression.zstd" if sys.version_info >= (3, 14) else "backports.zstd")
CAPTURE_ERRORS = (
    OSError,
    EOFError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    IndexError,
    RecursionError,
    zstd.ZstdError,
)


def stage_index(value: object) -> int:
    """Native references are unsigned IDs. Never let -1, True or 1.0 alias a valid entry."""
    if type(value) is not int or value < 0:
        raise ValueError("invalid stage index")
    return value


def stage_pages(document: dict, part: int, part_size: int) -> dict[int, dict]:
    """Translation and typesetting use the same zero-based offsets within each part."""
    pages = document["pages"]
    if not isinstance(pages, list) or not pages:
        raise ValueError("missing pages")
    indexed = {}
    for page in pages:
        offset = stage_index(page["page_number"])
        number = part_size * part + offset + 1
        if (part_size and offset >= part_size) or number in indexed:
            raise ValueError("invalid or duplicate page")
        if not isinstance(page["paragraphs"], list):
            raise ValueError("unknown paragraph schema")
        indexed[number] = page
    return indexed


def _decoded(value: dict) -> str:
    """Match the engine's normalization of ligatures, excluding synthetic gaps."""
    parts = []
    for char in value["characters"]:
        decode = char["payload"].get("SourceGlyph", {}).get("decode")
        if isinstance(decode, dict) and "Decoded" in decode:
            parts.append(decode["Decoded"]["text"])
        elif isinstance(decode, dict) and "FallbackCid" in decode:
            parts.append(f"(cid:{decode['FallbackCid']['cid']})")
    return unicodedata.normalize("NFKC", "".join(parts))


def source_text(value: dict) -> str:
    return "".join(_decoded(value).split())


def _source(run: dict) -> dict:
    value = run["value"]
    decoded = _decoded(value)
    projected = {"style": value["style"], "text": "".join(decoded.split())}
    # Preserve separators for numeric comparison without changing glyph offsets.
    if decoded != projected["text"] and any(c.isdecimal() for c in decoded):
        projected["spaced"] = decoded
    return projected


# Project only the fields the verifier or style pass uses. Source glyph trees
# in particular can dwarf the actual text. Drop each as soon as its run is read.
# Leave IDs and outcomes uncoerced for the strict checks in verifier.py.
@with_config(extra="forbid")
class _Run(TypedDict, total=False):
    StyledSourceText: Annotated[dict, AfterValidator(_source)]
    TranslatedText: dict
    RenderedCharacter: dict
    Formula: dict


class _Paragraph(TypedDict, total=False):
    id: Any
    translation_outcome: Any
    unicode: Any
    style: Any
    content: list[_Run]
    source_content: list[_Run]


class _Page(TypedDict, total=False):
    page_number: Any
    paragraphs: list[_Paragraph]
    fonts: list
    styles: list


class _Stage(TypedDict, total=False):
    pages: list[_Page]
    fonts: list
    graphic_states: list
    graphic_ops: list


_STAGE = TypeAdapter(_Stage)


def read_stage(path: Path) -> dict:
    with zstd.open(path, "rb") as stream:
        return cast(dict, _STAGE.validate_json(stream.read(), strict=True))
