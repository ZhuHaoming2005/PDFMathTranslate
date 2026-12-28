"""Synchronous callback pipeline shared by the engine and explicit profile tests."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from http.cookiejar import CookieJar
from pathlib import Path

import httpx

from pdftrans.config.models import ProviderProfile, valid_header_token
from pdftrans.storage.cache import TwoTierCache, cache_key

from .adapters.markup import decode_response
from .base import ProviderData, http_error
from .context import fits_context
from .numbers import number_issue
from .quota import QuotaManager
from .registry import ADAPTERS
from .tracker import JobExecutionTracker
from .types import Payload, TranslateRequest, TranslationError, Usage
from .validation import valid_cached_single, validate

logger = logging.getLogger(__name__)

type BatchHandler = Callable[[TranslateRequest, bytes, Callable[[], str]], str]
type CachedSingle = Callable[[TranslateRequest, bytes, int, str], None]


class _StatelessCookies(CookieJar):
    def extract_cookies(self, response: object, request: object) -> None:
        # A client is shared across profiles. Provider cookies have no job lifetime.
        pass


class Resources:
    """Worker lifetime. Neither the HTTP clients nor the LRU store credentials."""

    def __init__(
        self,
        cache_path: Path,
        target: int = 512 << 20,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.quota = QuotaManager()
        self._path = cache_path
        self._target = target
        self._transport = transport
        self._clients: dict[bool, httpx.Client] = {}
        self._cache: TwoTierCache | None = None
        self._lock = threading.Lock()

    def client(self, http2: bool) -> httpx.Client:
        with self._lock:
            if http2 not in self._clients:
                self._clients[http2] = httpx.Client(
                    http1=True,
                    http2=http2,
                    transport=self._transport,
                    cookies=_StatelessCookies(),
                    limits=httpx.Limits(max_connections=256, max_keepalive_connections=64),
                )
            return self._clients[http2]

    @property
    def cache(self) -> TwoTierCache:
        with self._lock:
            if self._cache is None:
                self._cache = TwoTierCache(self._path, self._target)
            return self._cache

    def idle(self):
        if self._cache:
            try:
                self._cache.maintain()
            except (OSError, sqlite3.Error):
                # Cache maintenance is optional. An already published PDF remains valid.
                logger.warning("Cache maintenance deferred")

    def close(self):
        for client in self._clients.values():
            client.close()
        self._clients.clear()
        if self._cache:
            try:
                self._cache.close()
            except (OSError, sqlite3.Error):
                logger.warning("Could not flush cache statistics")
            finally:
                self._cache = None


class TranslationPipeline:
    def __init__(
        self,
        profile: ProviderProfile,
        resources: Resources,
        tracker: JobExecutionTracker,
        *,
        no_cache: bool = False,
        on_usage: Callable[[Usage], None] | None = None,
        native_row_fallback: bool = False,
    ):
        self.profile = profile
        self.adapter = ADAPTERS[profile.provider]
        # A replacement worker can receive an already serialized profile
        # from a supervisor that predates this optional setting.
        self.compact_json = self.adapter.llm and getattr(profile.options, "compact_json", False)
        self.resources = resources
        self.tracker = tracker
        self.no_cache = no_cache
        self.on_usage = on_usage
        self.native_row_fallback = native_row_fallback
        fingerprint = (
            hashlib.sha256(profile.api_key.get_secret_value().encode()).hexdigest()
            if profile.api_key
            else ""
        )
        self.group = profile.quota_group or f"{profile.base_url}|{fingerprint}"

    def translate(
        self,
        req: TranslateRequest,
        *,
        batch: BatchHandler | None = None,
        on_cached_single: CachedSingle | None = None,
    ) -> str:
        is_term = req.purpose == "term"
        self.tracker.check(is_term)
        if self.compact_json:
            req = req.compact_batch()
        payload = self.adapter.prepare(self.profile, req)
        deadline = time.monotonic() + self.profile.retry_budget_sec
        if self.no_cache or req.purpose == "test":
            return self._send(req, payload, deadline)
        if req.is_batch or is_term:
            # Only the engine can prove acceptance of a batch or term list
            # after the callback. A bare pipeline always requests a fresh result.
            if batch is None:
                return self._send(req, payload, deadline)
            key = cache_key(self.profile, req, payload)
            return batch(req, key, lambda: self._send(req, payload, deadline))
        return self._cached_single(req, payload, deadline, on_cached_single)

    def _cached_single(
        self,
        req: TranslateRequest,
        payload: Payload,
        deadline: float,
        on_cached_single: CachedSingle | None,
    ) -> str:
        def wait(done: threading.Event) -> None:
            while not done.is_set():
                self.tracker.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TranslationError("retry_budget_exhausted")
                done.wait(min(0.05, remaining))

        key = cache_key(self.profile, req, payload)
        with ExitStack() as stack:
            try:
                cache = self.resources.cache
                # An outdated hit elects just one replacement writer, like a miss.
                reservation = cache.reserve(key, wait, accept=partial(valid_cached_single, req))
                epoch, hit = stack.enter_context(reservation)
            except (OSError, sqlite3.Error):
                return self._send(req, payload, deadline)
            self.tracker.check()
            if hit is not None:
                self.tracker.cache_hit()
                if on_cached_single:
                    on_cached_single(req, key, epoch, hit)
                return hit
            text = self._send(req, payload, deadline)
            if number_issue(req.input_parts()[1], text):
                return text
            try:
                saved = cache.put(key, text, epoch)
            except (OSError, sqlite3.Error):
                saved = False
            if saved and on_cached_single:
                on_cached_single(req, key, epoch, text)
            return text

    def _send(self, req: TranslateRequest, payload: Payload, deadline: float) -> str:
        profile = self.profile
        is_term = req.purpose == "term"
        # Only outbound requests use the context window. A verified cached
        # batch must not turn into several paid retries when this limit shrinks.
        limit = profile.options.context_tokens
        if limit and not fits_context(req, payload, limit):
            error = TranslationError("context_length")
            if not req.is_batch:
                self.tracker.fail(error, term=is_term)
            raise error
        for attempt in range(profile.retry_limit + 1):
            try:
                text = self._attempt(req, payload, attempt, deadline)
            except TranslationError as exc:
                if exc.fatal or not exc.retryable or attempt == profile.retry_limit:
                    self.tracker.fail(exc, term=is_term)
                    raise
                delay = max(exc.retry_after, min(0.25 * 2**attempt, 8.0))
                if time.monotonic() + delay >= deadline:
                    self.tracker.fail(exc, term=is_term)
                    raise
                self.tracker.wait_for_retry(delay, term=is_term)
                continue
            self.tracker.check(is_term)
            return text
        raise TranslationError("retry_budget_exhausted")

    def _request(self, payload: Payload, deadline: float) -> httpx.Request:
        profile = self.profile
        key = profile.api_key.get_secret_value() if profile.api_key else ""
        if not key and not profile.endpoint and profile.preset != "ollama":
            raise TranslationError("missing_credentials", fatal=True)
        if key and not valid_header_token(key):
            raise TranslationError("invalid_credentials", fatal=True)
        timeout = min(profile.timeout_sec, deadline - time.monotonic())
        if timeout <= 0:
            raise TranslationError("retry_budget_exhausted")
        # Never inherit cookies or authentication headers from another job.
        request = httpx.Request(
            "POST",
            payload.url,
            json=payload.body,
            params=payload.params,
            headers=payload.headers,
            extensions={"timeout": httpx.Timeout(timeout).as_dict()},
        )
        if key:
            self.adapter.authenticate(request, key)
        return request

    def _attempt(
        self, req: TranslateRequest, payload: Payload, attempt: int, deadline: float
    ) -> str:
        profile = self.profile
        is_term = req.purpose == "term"
        quota = self.resources.quota
        with quota.permit(
            self.group,
            profile.qps,
            profile.concurrency,
            lambda: self.tracker.check(is_term),
            deadline,
        ):
            client = self.resources.client(profile.options.http2)
            request = self._request(payload, deadline)
            usage = Usage()
            unknown = False
            category = "retry" if attempt else ("main" if req.purpose == "test" else req.purpose)
            ticket = self.tracker.admit(is_term)
            try:
                response = client.send(request)
                try:
                    data: ProviderData = response.json()
                except (ValueError, RecursionError):
                    data = {}
                usage = self.adapter.usage(data)
                if not response.is_success:
                    raise http_error(response)
                try:
                    parsed = decode_response(payload, self.adapter.parse(data))
                except (ValueError, TypeError, IndexError, KeyError, AttributeError) as exc:
                    raise TranslationError("invalid_response") from exc
                return validate(
                    req,
                    parsed,
                    json_object=isinstance(payload.body, dict)
                    and payload.body.get("response_format") == {"type": "json_object"},
                    native_row_fallback=self.native_row_fallback,
                )
            except httpx.DecodingError as exc:
                unknown = True
                raise TranslationError("invalid_response") from exc
            except httpx.TransportError as exc:
                unknown = True
                code = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport_error"
                raise TranslationError(code, retryable=True) from exc
            except TranslationError as exc:
                if exc.fatal:
                    self.tracker.fail(exc, term=is_term)
                if exc.code == "429":
                    quota.backoff(self.group, max(exc.retry_after, 0.25 * 2**attempt))
                raise
            finally:
                self.tracker.finish(ticket, category, usage, unknown)
                if self.on_usage:
                    self.on_usage(usage)


def test_profile(profile: ProviderProfile, resources: Resources) -> dict[str, object]:
    tracker = JobExecutionTracker()
    pipeline = TranslationPipeline(profile, resources, tracker, no_cache=True)
    start = time.monotonic()
    error = None
    try:
        pipeline.translate(
            TranslateRequest("A short translation test.", "en", "zh-CN", purpose="test")
        )
    except TranslationError as exc:
        error = exc.code
    return {
        "error": error,
        "elapsed_ms": round(1000 * (time.monotonic() - start)),
        "usage": tracker.snapshot().model_dump(),
    }
