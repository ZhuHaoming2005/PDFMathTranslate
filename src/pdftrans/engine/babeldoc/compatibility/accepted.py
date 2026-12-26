"""Reuse translations only after BabelDOC has accepted every row of an exact request.

The native tracking file is additional, optional evidence. It never decides
whether the job succeeded. An entry holds accepted targets or references
to separately verified single translations, never a rejected batch response.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from pdftrans.storage.cache import TwoTierCache
from pdftrans.translators.numbers import number_issue
from pdftrans.translators.pipeline import Resources, TranslationPipeline
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslateRequest, TranslateResponse, TranslationError
from pdftrans.translators.validation import validate

from .terms import AcceptedTerms
from .tracking import BAD_DATA, digest, read_json

if TYPE_CHECKING:
    from ..rich_text.hints import StyleHints

_FORMAT = b"pdftrans:accepted-rows:1\0"
_MAX_PENDING = 8 << 20
_MAX_REQUESTS = 4096
_SINGLE_BYTES = 6 * 32 + 8  # prompt, cache key, both source/target pairs and epoch


def _paragraphs(work: Path) -> Iterator[tuple[int, dict, list]]:
    for part, path in enumerate(work.rglob("translate_tracking.json")):
        tracking = read_json(path)
        for group in ("page", "cross_page", "cross_column"):
            for page in tracking[group]:
                for paragraph in page["paragraph"]:
                    if calls := paragraph["llm_translate_trackers"]:
                        yield part, paragraph, calls


def _single_source(request: TranslateRequest) -> bytes:
    # Strip only the native template's separator, never source whitespace.
    return digest(request.input_parts()[1].removeprefix("\n\n"))


def _restore(request: TranslateRequest, packed: str, cache: TwoTierCache, epoch: int) -> str | None:
    try:
        rows = json.loads(packed)
        if not isinstance(rows, list) or not rows:
            return None
        for index, target in enumerate(rows):
            if isinstance(target, str):
                continue
            # A retry is owned by its original single-request cache entry.
            # Eviction, replacement or clearing invalidates the whole replay.
            if (
                not isinstance(target, list)
                or len(target) != 2
                or not all(isinstance(s, str) and len(s) == 64 for s in target)
            ):
                return None
            generation, text = cache.lookup(bytes.fromhex(target[0]))
            if generation != epoch or not text or digest(text).hex() != target[1]:
                return None
            rows[index] = text
        # Older caches can contain responses admitted before numeric review.
        inputs = json.loads(request.input_parts()[1])
        if any(number_issue(item["input"], text) for item, text in zip(inputs, rows, strict=True)):
            return None
        reply = [{"id": i, "output": text} for i, text in enumerate(rows)]
        return validate(request, TranslateResponse(json.dumps(reply, ensure_ascii=False)))
    except (*BAD_DATA, TranslationError, OSError, sqlite3.Error):
        return None


@dataclass(frozen=True, slots=True)
class _Translation:
    key: bytes
    epoch: int
    packed: str


@dataclass(slots=True)
class _Single:
    key: bytes
    epoch: int
    marked_input: bytes
    marked_output: bytes
    native_input: bytes
    native_output: bytes
    copies: int = field(default=1, compare=False)


type Singles = dict[tuple[TranslationPipeline, bytes], _Single | None]


@dataclass(frozen=True, slots=True)
class _Row:
    source: bytes
    marked_source: bytes
    target: bytes


@dataclass(slots=True)
class _Candidate:
    translation: _Translation
    reply: bytes
    rows: tuple[_Row, ...]
    pipeline: TranslationPipeline = field(compare=False)
    # Repeated batches must agree on all fields above. A part can restart
    # BabelDOC's numbering, so track row coverage separately for every file.
    copies: int = field(default=1, compare=False)
    seen: dict[tuple[int, int], set[int]] = field(default_factory=dict, compare=False)
    retries: dict[int, _Single | None] = field(default_factory=dict, compare=False)

    def accept(self, part: int, paragraph: dict, calls: list, singles: Singles) -> bool:
        first, last = calls[0], calls[-1]
        group = paragraph["multi_paragraph_id"]
        index = paragraph["multi_paragraph_index"]
        if (
            len(calls) not in (1, 2)
            or last["has_error"] is not False
            or last["fallback_to_translate"] is not False
            or last["placeholder_full_match"] is not True
            or paragraph["removed_hallucinated_placeholders"]
            or type(group) is not int
            or type(index) is not int
            or not 0 <= index < len(self.rows)
            or digest(first["output"]) != self.reply
            or digest(paragraph["input"]) != self.rows[index].source
            or not paragraph["output"].strip()
            or paragraph["input"].strip() == paragraph["output"].strip()
            or number_issue(paragraph["input"], paragraph["output"])
        ):
            return False
        row = self.rows[index]
        retry = None
        if len(calls) == 2:
            retry = singles.get((self.pipeline, digest(last["input"])))
            if (
                first["has_error"] is not True
                or first["fallback_to_translate"] is not True
                or not retry
                or not retry.copies
                or retry.epoch != self.translation.epoch
                or retry.marked_input != row.marked_source
                or retry.native_input != row.source
                or last["output"] != paragraph["output"]
                or retry.native_output != digest(paragraph["output"])
            ):
                return False
            retry.copies -= 1
        elif row.target != digest(paragraph["output"]):
            return False
        if self.retries.setdefault(index, retry) != retry:
            return False
        seen = self.seen.setdefault((part, group), set())
        if index in seen or len(self.seen) > self.copies:
            return False
        seen.add(index)
        return True

    def verified(self) -> _Translation | None:
        if len(self.seen) != self.copies or not all(
            len(indices) == len(self.rows) for indices in self.seen.values()
        ):
            return None
        if not any(self.retries.values()):
            return self.translation
        targets = json.loads(self.translation.packed)
        # At least one original row must have been accepted or independently
        # confirmed. Never remember the failure of an entire batch.
        confirmed = False
        for i, retry in self.retries.items():
            if retry:
                reference = [retry.key.hex(), retry.marked_output.hex()]
                if isinstance(targets[i], list):
                    # A previously verified part must resolve to the same retry.
                    if targets[i] != reference:
                        return None
                    confirmed = True
                else:
                    confirmed |= digest(targets[i]) == retry.marked_output
                    targets[i] = reference
            else:
                confirmed = True
        if not confirmed:
            return None
        return replace(self.translation, packed=json.dumps(targets, ensure_ascii=False))


class AcceptedBatches:
    """One job. Bind the effective, marked request to the native callback on both sides."""

    def __init__(
        self, resources: Resources, tracker: JobExecutionTracker, *, extract_terms: bool = False
    ):
        self.resources = resources
        self.tracker = tracker
        self.terms = AcceptedTerms(resources, tracker) if extract_terms else None
        self._pending: dict[bytes, _Candidate | None] = {}
        self._verified: dict[bytes, _Translation | None] = {}
        self._singles: Singles = {}
        self._disabled = False
        self._size = 0
        self._count = 0
        self._lock = threading.Lock()

    def fallback(
        self, request: TranslateRequest, pipeline: TranslationPipeline, hints: StyleHints | None
    ) -> str:
        """Keep a witness only when the retry has a committed cache entry."""
        stored: tuple[bytes, int, bytes, bytes] | None = None

        def remember(marked: TranslateRequest, key: bytes, epoch: int, text: str):
            nonlocal stored
            stored = key, epoch, _single_source(marked), digest(text)

        dispatch = partial(pipeline.translate, on_cached_single=remember)
        native = hints.translate(request, dispatch) if hints else dispatch(request)
        if stored and not self._disabled:
            key = (pipeline, digest(request.text))
            single = _Single(*stored, _single_source(request), digest(native))
            with self._lock:
                if key in self._singles:
                    previous = self._singles[key]
                    if previous and previous == single:
                        previous.copies += 1
                    else:
                        self._singles[key] = None
                elif (
                    self._size + _SINGLE_BYTES <= _MAX_PENDING
                    and len(self._singles) < _MAX_REQUESTS
                ):
                    self._singles[key] = single
                    self._size += _SINGLE_BYTES
        return native

    def translate(
        self, request: TranslateRequest, pipeline: TranslationPipeline, hints: StyleHints | None
    ) -> str:
        draft: _Translation | None = None
        effective = request
        prompt = digest(request.text)

        def reuse(marked: TranslateRequest, key: bytes, send: Callable[[], str]) -> str:
            nonlocal draft, effective
            effective = marked
            # Keep the whole context in the key. Never splice a cached row
            # into a different prompt, or mix two sets of sampled answers.
            key = hashlib.sha256(_FORMAT + key).digest()
            try:
                cache = self.resources.cache
                epoch, hit = cache.lookup(key)
            except (OSError, sqlite3.Error):
                return send()
            if hit is not None and (result := _restore(marked, hit, cache, epoch)) is not None:
                self.tracker.check()
                self.tracker.cache_hit()
                return result
            # A finished part can supply an exact request in a later part
            # of this job. Require fresh native evidence for the replay too.
            previous = self._verified.get(prompt)
            if (
                previous is not None
                and previous.epoch == epoch
                and previous.key == key
                and (result := _restore(marked, previous.packed, cache, epoch)) is not None
            ):
                self.tracker.check()
                self.tracker.cache_hit()
                draft = previous
                return result
            answer = send()
            if self._disabled:
                return answer
            rows = json.loads(answer)  # already validated by the pipeline
            if rows and all(
                type(row["id"]) is int and row["id"] == i for i, row in enumerate(rows)
            ):
                packed = json.dumps([row["output"] for row in rows], ensure_ascii=False)
                if len(packed.encode()) + len(key) <= cache.item_limit:
                    draft = _Translation(key, epoch, packed)
            return answer

        dispatch = partial(pipeline.translate, batch=reuse)
        native = hints.translate(request, dispatch) if hints else dispatch(request)
        if draft is not None:
            self._record(prompt, request, native, draft, effective, pipeline)
        return native

    def _record(
        self,
        prompt: bytes,
        request: TranslateRequest,
        native: str,
        value: _Translation,
        effective: TranslateRequest,
        pipeline: TranslationPipeline,
    ) -> None:
        # Verify the native rows too, including any text unmarked by StyleHints.
        # Keep only digests of that context and parse the JSON once per batch.
        try:
            inputs = json.loads(request.input_parts()[1])
            marked = inputs if effective is request else json.loads(effective.input_parts()[1])
            rows = tuple(
                _Row(digest(src["input"]), digest(sent["input"]), digest(dst["output"]))
                for src, sent, dst in zip(inputs, marked, json.loads(native), strict=True)
            )
        except BAD_DATA:
            return
        draft = _Candidate(value, digest(native), rows, pipeline)
        # Budget for the larger of three live digests and a serialized reference.
        cost = len(value.packed.encode()) + 136 * len(rows) + 96
        with self._lock:
            self._count += 1
            if self._count > _MAX_REQUESTS or self._size + cost > _MAX_PENDING:
                if prompt in self._pending:
                    self._pending[prompt] = None
                if prompt in self._verified:
                    self._verified[prompt] = None
                return
            self._size += cost
            if prompt not in self._pending:
                self._pending[prompt] = draft
            elif (previous := self._pending[prompt]) is not None:
                if previous == draft:
                    previous.copies += 1
                else:
                    # Conflicting contexts, markings or answers are ambiguous.
                    self._pending[prompt] = None

    def finish_part(self, work: Path) -> None:
        """Consume evidence before BabelDOC cleans up a part. Do not persist it."""
        if self.terms:
            self.terms.finish_part(work)
        if not self._pending:
            self._singles.clear()
            return
        try:
            for part, paragraph, calls in _paragraphs(work):
                prompt = digest(calls[0]["input"])
                candidate = self._pending.get(prompt)
                if candidate and not candidate.accept(part, paragraph, calls, self._singles):
                    self._pending[prompt] = None
            for prompt, candidate in self._pending.items():
                value = candidate.verified() if candidate else None
                if prompt in self._verified and self._verified[prompt] != value:
                    value = None
                self._verified[prompt] = value
        except (*BAD_DATA, OSError):
            # Bad optional evidence must never fail the translation or publish
            # unverified values from an earlier part.
            self._verified.clear()
            self._disabled = True
        finally:
            self._pending.clear()
            self._singles.clear()

    def commit(self, work: Path, glossary: Path | None = None) -> None:
        """Persist only after stage, formula, style and output checks on the entire job."""
        self.finish_part(work)  # Unsplit jobs still have their tracking file.
        if self.terms:
            self.terms.commit(glossary)
        try:
            for value in self._verified.values():
                if value:
                    self.tracker.check()
                    self.resources.cache.put(value.key, value.packed, value.epoch)
        except (OSError, sqlite3.Error):
            return
        finally:
            self._verified.clear()
