"""Reuse only terms attested by the native extractor and the exported glossary."""

import csv
import hashlib
import json
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import TranslateRequest
from pdftrans.translators.validation import valid_text

from . import tracking
from .tracking import digest

_FORMAT = b"pdftrans:extracted-terms:1\0"
_MAX_REQUESTS = 4096
_MAX_PENDING = 1 << 20
_MAX_REPLY = 256 << 10
_BAD_DATA = (*tracking.BAD_DATA, csv.Error)


def _pair(source: str, target: str) -> bytes:
    return digest(json.dumps([source, target], ensure_ascii=False))


def _export(path: Path | None) -> set[bytes]:
    if path is None:
        return set()
    if path.stat().st_size > tracking.MAX_FILE:
        raise ValueError("Oversized glossary")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {_pair(row["source"], row["target"]) for row in csv.DictReader(stream, strict=True)}


def _part_evidence(work: Path) -> tuple[set[bytes], dict[bytes, list[dict]]]:
    # Frequencies accumulate across parts. The tracking file describes the
    # current part only. Require both the recorded pair and its native export.
    (path,) = work.rglob("term_extractor_tracking.json")
    freq = tracking.read_json(path.with_name("term_extractor_freq.json"))
    if not isinstance(freq, list):
        raise ValueError("Missing term evidence")
    extracted = {_pair(src, tgt) for src, tgt in freq}
    extracted &= _export(path.with_name("auto_extractor_glossary.csv"))
    records: dict[bytes, list[dict]] = defaultdict(list)
    for page in tracking.read_json(path)["page"]:
        for row in page["paragraph"]:
            records[digest(row["input"])].append(row)
    return extracted, records


def _restore(prompt: str, packed: str) -> str | None:
    try:
        checksum, positions = json.loads(packed)
        if not isinstance(positions, list):
            return None
        rows = []
        remaining = _MAX_REPLY
        for start, end, target in positions:
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(prompt)
            ):
                return None
            remaining -= end - start
            if remaining < 0:
                return None
            source = prompt[start:end]
            if target is None:
                target = source
            if not valid_text(source) or not valid_text(target):
                return None
            rows.append({"src": source, "tgt": target})
        result = json.dumps(rows, ensure_ascii=False)
        return result if digest(result).hex() == checksum else None
    except _BAD_DATA:
        return None


@dataclass(frozen=True, slots=True)
class _Terms:
    epoch: int
    packed: str
    pairs: frozenset[bytes]


def _pack(record: dict, epoch: int, extracted: set[bytes]) -> _Terms | None:
    prompt = record["input"]
    body = "\n\n".join(record["pdf_unicodes"])
    offset = prompt.rfind(body)
    if not body.strip() or offset < 0 or len(record["output"]) > _MAX_REPLY:
        return None
    rows = json.loads(record["output"])
    if not isinstance(rows, list):
        return None
    # Only retain offsets into the identical request. The PDF source, prompt,
    # tracking records and raw model response never enter the translation DB.
    positions = []
    pairs = set()
    normalized = []
    for row in rows:
        if set(row) != {"src", "tgt"}:
            return None
        src, tgt = row["src"], row["tgt"]
        at = body.find(src)
        pair = _pair(src, tgt)
        if at < 0 or pair not in extracted:
            return None
        pairs.add(pair)
        positions.append((offset + at, offset + at + len(src), None if src == tgt else tgt))
        normalized.append({"src": src, "tgt": tgt})
    checksum = digest(json.dumps(normalized, ensure_ascii=False)).hex()
    return _Terms(epoch, json.dumps([checksum, positions], ensure_ascii=False), frozenset(pairs))


class AcceptedTerms:
    """Bound the evidence to this job. Failure to prove reuse never fails the job."""

    def __init__(self, resources: Resources, tracker: JobExecutionTracker):
        self.resources = resources
        self.tracker = tracker
        self._lock = threading.Lock()
        self._pending: dict[bytes, list[tuple[bytes, int, bytes]]] = defaultdict(list)
        self._verified: dict[bytes, _Terms] = {}
        self._count = self._size = 0
        self._disabled = False

    def translate(self, request: TranslateRequest, key: bytes, send: Callable[[], str]) -> str:
        key = hashlib.sha256(_FORMAT + key).digest()
        try:
            epoch, hit = self.resources.cache.lookup(key)
        except (OSError, sqlite3.Error):
            return send()
        if hit is not None and (result := _restore(request.text, hit)) is not None:
            self.tracker.check(term=True)
            self.tracker.cache_hit()
            return result
        # An earlier part can supply the same extraction after native review.
        # Each replay still has to match the next part's evidence.
        previous = self._verified.get(key)
        if (
            not self._disabled
            and previous
            and previous.epoch == epoch
            and (reply := _restore(request.text, previous.packed)) is not None
        ):
            self.tracker.check(term=True)
            self.tracker.cache_hit()
        else:
            reply = send()
        if not self._disabled:
            prompt = digest(request.text)
            evidence = (key, epoch, digest(reply))
            with self._lock:
                self._count += 1
                if self._count > _MAX_REQUESTS:
                    self._disabled = True
                else:
                    self._pending[prompt].append(evidence)
        return reply

    def _remember(self, key: bytes, terms: _Terms | None) -> None:
        if key in self._verified:
            if self._verified[key] != terms:
                raise ValueError("Extraction changed across parts")
            return
        if terms is None:
            return
        size = len(terms.packed.encode()) + len(key)
        if size > self.resources.cache.item_limit:
            return
        self._size += size + 32 * len(terms.pairs) + 96
        if self._size > _MAX_PENDING:
            raise ValueError("Term evidence budget exhausted")
        self._verified[key] = terms

    def finish_part(self, work: Path) -> None:
        if not self._pending or self._disabled:
            return
        try:
            extracted, records = _part_evidence(work)
            for prompt, witnesses in self._pending.items():
                group = records[prompt]
                if len(group) != len(witnesses) or len(set(witnesses)) != 1:
                    raise ValueError("Unmatched term requests")
                key, epoch, output = witnesses[0]
                if any(row != group[0] for row in group) or digest(group[0]["output"]) != output:
                    raise ValueError("Conflicting extraction records")
                self._remember(key, _pack(group[0], epoch, extracted))
        except (*_BAD_DATA, OSError, sqlite3.Error):
            self._disabled = True
            self._verified.clear()
        finally:
            self._pending.clear()

    def commit(self, glossary: Path | None) -> None:
        if not self._verified or self._disabled:
            return
        try:
            exported = _export(glossary)
            for key, terms in self._verified.items():
                # [] is a successful extraction with no glossary file. Failed,
                # malformed or truncated replies never get a witness.
                if terms.pairs <= exported:
                    self.tracker.check()
                    self.resources.cache.put(key, terms.packed, terms.epoch)
        except (*_BAD_DATA, OSError, sqlite3.Error):
            return
        finally:
            self._verified.clear()
