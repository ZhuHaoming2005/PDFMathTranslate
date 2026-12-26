"""Check the effective outbound text after prompt assembly and cache lookup."""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from .base import prompt_for
from .types import Payload, TranslateRequest

if TYPE_CHECKING:
    from tiktoken import Encoding

_VOCAB = "fb374d419588a4632f3f557e76b4b70aebbca790"
_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


@lru_cache(maxsize=1)
def _encoding(directory: str) -> Encoding | None:
    # BabelDOC configures this cache before starting the engine. Never ask
    # tiktoken to fetch a missing or damaged vocabulary during a profile test.
    if not directory:
        return None
    vocab = Path(directory) / _VOCAB
    try:
        if not vocab.is_file() or hashlib.sha256(vocab.read_bytes()).hexdigest() != _SHA256:
            return None
    except OSError:
        return None
    import tiktoken

    return tiktoken.get_encoding("o200k_base")


def offline_encoding() -> Encoding | None:
    return _encoding(os.environ.get("TIKTOKEN_CACHE_DIR", ""))


def _input(body: object) -> tuple[str, int]:
    # All adapters currently submit a single string. Include inline markup
    # and the plain-text LLM wrapper, not model names, credentials or URLs.
    match body:
        case {"messages": [{"content": str(text)}], "max_tokens": int(cap)}:
            # Include defaults injected by the adapter (e.g. Anthropic).
            return text, 8 + cap
        case {"messages": [{"content": str(text)}]}:
            return text, 8
        case (
            {"q": str(text)}
            | {"SourceText": str(text)}
            | [{"Text": str(text)}]
            | {"text": [str(text)]}
        ):
            return text, 0
        case _:
            raise ValueError("unsupported translation payload")


def fits_context(req: TranslateRequest, payload: Payload, limit: int) -> bool:
    text, reserved = _input(payload.body)
    # A local budgeting convention, not a provider billing counter.
    budget = limit - reserved
    if budget <= 0 or req.rate_limit_params.get("paragraph_token_count", 0) > budget:
        return False
    if len(text.encode()) <= budget:
        return True  # byte-pair encoding cannot exceed one token per byte
    encoding = offline_encoding()
    if encoding is not None:
        return len(encoding.encode_ordinary(text)) <= budget
    # Without assets bound variable text by UTF-8 bytes. The known English
    # wrapper uses < 40 o200k tokens, excluding the two language codes.
    if reserved and req.path == "plain" and text == prompt_for(req):
        return 40 + len((req.lang_in + req.lang_out + req.text).encode()) <= budget
    return False
