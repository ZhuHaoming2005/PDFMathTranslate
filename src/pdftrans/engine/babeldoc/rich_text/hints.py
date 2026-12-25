"""Supply missing native style tags, scoped to one translation job.

0.8.2 disables rich tags on the MT path and above 40 placeholders. It can
also merge visually different fonts. Only add ranges proved by the source
capture. The provider sees the same markup as in native rich-text requests.
The native parser receives only its own tags back.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import accumulate, pairwise
from pathlib import Path

from pdftrans.translators.types import TranslateRequest

from ..compatibility.captures import CAPTURE_ERRORS, read_stage, stage_index
from ..compatibility.traits import Face, page_faces, paragraph_face
from .layout import SourceWords

_TOKEN = re.compile(r"\{v\d+\}|<style id='\d+'>|</style>|\S")
_PAIR = re.compile(r"<style id='(\d+)'>(.*?)</style>", re.S)
_JOIN = re.compile(r"\w(?:<style id='\d+'>|</style>)?\w")
type Range = tuple[int, int, int]  # output start, output end, source start
type Markers = tuple[str, dict[str, int]]  # source key and extra tag IDs to remove


def _positions(text: str) -> list[int]:
    return [m.start() for m in _TOKEN.finditer(text) if len(m[0]) == 1]


def _compact(text: str) -> str:
    # Offsets count actual translated glyphs. Normalizing provider punctuation
    # here would change the key for Chinese full-width commas and parentheses.
    return "".join(text[i] for i in _positions(text))


def source_runs(content: list) -> list[tuple[int, str]]:
    return [
        (stage_index(value["style"]), value["text"])
        for item in content
        if (value := item.get("StyledSourceText")) and value["text"]
    ]


@dataclass(frozen=True)
class _Hint:
    gaps: frozenset[int]
    ranges: tuple[tuple[int, int], ...]

    def merge(self, other: _Hint) -> _Hint:
        # Native MT may deduplicate identical text. Keep spaces supported by
        # both occurrences, but preserve every style boundary, including ties.
        gaps = self.gaps & other.gaps
        if self.ranges == other.ranges:
            return _Hint(gaps, self.ranges)
        changes: dict[int, int] = {}
        for start, end in (*self.ranges, *other.ranges):
            changes[start] = changes.get(start, 0) + 1
            changes[end] = changes.get(end, 0) - 1
        ranges = []
        active = 0
        for start, end in pairwise(sorted(changes)):
            active += changes[start]
            if active:
                ranges.append((start, end))
        return _Hint(gaps, tuple(ranges))

    def spaces(self, source: str, positions: list[int]) -> str:
        # Insert outside a native tag. Formula tokens and existing whitespace
        # cannot match, and all offsets refer to the unmodified request.
        pieces = []
        offset = 0
        for index in sorted(self.gaps):
            left, right = positions[index - 1], positions[index]
            if _JOIN.fullmatch(source[left : right + 1]):
                at = right if source[left + 1 : right] == "</style>" else left + 1
                pieces.extend((source[offset:at], " "))
                offset = at
        return "".join(pieces) + source[offset:] if pieces else source


def _index(
    document: dict, descriptors: dict[str, Face], originals: dict[int, SourceWords] | None = None
) -> dict[str, _Hint]:
    result = {}
    needs_spaces: set[str] = set()
    for page in document["pages"]:
        faces = page_faces(document, page, descriptors)
        words = originals.get(page["page_number"]) if originals else None
        for paragraph in page["paragraphs"]:
            content = paragraph["content"]
            multiple = len(content) > 1
            if not multiple and not words:
                continue
            body = paragraph_face(paragraph, faces)
            runs = source_runs(content)
            key = "".join(text for _, text in runs)
            if not key:
                continue
            tokens = (paragraph.get("unicode") or "").split()
            gaps = frozenset()
            if key == "".join(tokens):
                # A space can disappear during style tagging, or earlier when
                # the engine constructs a single run like “Universityof Antwerp”.
                known = frozenset(accumulate(map(len, tokens[:-1])))
                original = words.gaps(key) if words else frozenset()
                # A plain OCR copy can already contain the space that a styled
                # copy lost. Intersect evidence, not just pending corrections.
                gaps = known | original
                if (multiple and gaps) or not original.issubset(known):
                    needs_spaces.add(key)
            ranges = []
            start = 0
            for style, run in runs:
                end = start + len(run)
                if multiple and faces[style] != body:
                    ranges.append((start, end))
                start = end
            hint = _Hint(gaps, tuple(ranges))
            result[key] = result[key].merge(hint) if key in result else hint
    return {
        key: hint
        for key, hint in result.items()
        if hint.ranges or (hint.gaps and key in needs_spaces)
    }


def _mark(text: str, index: dict[str, _Hint]) -> tuple[str, Markers | None]:
    positions = _positions(text)
    key = "".join(text[i] for i in positions)
    hint = index.get(key)
    if not hint:
        return text, None
    if hint.gaps:
        spaced = hint.spaces(text, positions)
        if spaced != text:
            text = spaced
            positions = _positions(text)
    native = list(_PAIR.finditer(text))
    next_id = max((int(m[1]) for m in native), default=0) + 1
    markers = {}
    pieces = []
    offset = 0
    for start, end in hint.ranges:
        a, b = positions[start], positions[end - 1] + 1
        if any(m.start() < b and a < m.end() for m in native) or "{v" in text[a:b]:
            continue
        markers[str(next_id)] = start
        pieces.extend((text[offset:a], f"<style id='{next_id}'>", text[a:b], "</style>"))
        offset = b
        next_id += 1
    if not markers:
        return text, None
    return "".join(pieces) + text[offset:], (key, markers)


class StyleHints:
    def __init__(self, captures: Path, parts: set[int]):
        self.captures = captures
        self.descriptors: dict[str, Face] = {}
        self.originals: dict[int, SourceWords] = {}
        self._lock = threading.Lock()
        self._parts = sorted(parts, reverse=True)
        self._part = -1
        self._root: Path | None = None
        self._hints: dict[str, _Hint] = {}
        # Preserve native style and formula boundaries in the reply key. Two
        # paragraphs can share the same visible text and need different repairs.
        self.translated: dict[tuple[int, str, str], list[Range] | None] = {}

    def _current(self) -> tuple[int, dict[str, _Hint]]:
        with self._lock:
            # 0.8.2 finishes one part before starting the next. Once we reach
            # the last (usually only) part, no request needs filesystem access.
            if self._root is None:
                path = next(self.captures.glob("*/part-*/styles.json.zst"), None)
                if path is None:
                    return -1, {}
                self._root = path.parent.parent
            latest = None
            while self._parts:
                path = self._root / f"part-{self._parts[-1]:04d}" / "styles.json.zst"
                if not path.is_file():
                    break
                self._part = self._parts.pop()
                latest = path
            if latest:
                self._hints = {}
                try:
                    self._hints = _index(read_stage(latest), self.descriptors, self.originals)
                except CAPTURE_ERRORS:
                    # The final verifier decides what is provable from the captures.
                    pass
                finally:
                    self.originals.clear()
            return self._part, self._hints

    def release_index(self):
        self._hints.clear()
        self.originals.clear()

    def _unmark(self, part: int, markers: Markers | None, text: str) -> str:
        if markers is None or not text:
            return text
        key, added = markers
        ranges = []
        offset = length = 0
        parts = []
        for pair in _PAIR.finditer(text):
            if pair[1] not in added:
                continue
            prefix = text[offset : pair.start()]
            parts.extend((prefix, pair[2]))
            length += len(_compact(prefix))
            end = length + len(_compact(pair[2]))
            ranges.append((length, end, added[pair[1]]))
            offset, length = pair.end(), end
        clean = "".join(parts) + text[offset:]
        identity = part, key, "".join(clean.split())
        with self._lock:
            if self.translated.setdefault(identity, ranges) != ranges:
                # Conflicting boundaries are ambiguous regardless of callback order.
                self.translated[identity] = None
        return clean

    def ranges_for(
        self, part: int, source: str, text: str, native: str | None
    ) -> list[Range] | None:
        """Resolve only the exact native reply, with offsets into its visible characters."""
        rich = native or text
        ranges = self.translated.get((part, source, "".join(rich.split())), [])
        if ranges and _compact(rich) != text:
            return None
        return ranges

    def translate(self, req: TranslateRequest, send: Callable[[TranslateRequest], str]) -> str:
        # The pipeline validates and caches the marked request exactly as sent.
        part, index = self._current()
        if not index:
            return send(req)
        prefix, text = req.input_parts()
        if req.is_batch and prefix:
            rows = json.loads(text)
            keys = []
            changed = False
            for row in rows:
                original = row["input"]
                row["input"], key = _mark(original, index)
                changed |= row["input"] != original
                keys.append(key)
            if not changed:
                return send(req)
            marked = prefix + json.dumps(rows, ensure_ascii=False)
            response = send(replace(req, text=marked))
            if not any(keys):
                return response
            items = json.loads(response)
            for item, key in zip(items, keys, strict=True):
                item["output"] = self._unmark(part, key, item["output"])
            return json.dumps(items, ensure_ascii=False)
        marked, key = _mark(text, index)
        return self._unmark(part, key, send(replace(req, text=prefix + marked)))
