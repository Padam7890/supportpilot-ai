"""Process-local cache for customer-query embeddings, with speculative prefetch.

A query embedding is a pure function of (model, text) and carries no tenant data, so
one cache serves every workspace. The worker starts embedding the customer's question
while the intent router is still deciding (``prefetch_query_embedding``); retrieval
then picks up the finished or in-flight vector instead of paying the provider round
trip a second time. Repeated questions (FAQs) skip the provider call entirely.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from app.core.config import settings
from app.features.ai.infrastructure.embedding_gateway import embed_texts

EmbedFn = Callable[[list[str]], Awaitable[Sequence[Any]]]

logger = logging.getLogger(__name__)

MAX_QUERY_CHARS = 2000
CACHE_MAX_ENTRIES = 4096
CACHE_TTL_SECONDS = 6 * 60 * 60

_cache: OrderedDict[tuple[str, str], tuple[float, list[float]]] = OrderedDict()
_in_flight: dict[tuple[str, str], asyncio.Task[list[float]]] = {}


def _key(text: str) -> tuple[str, str]:
    model = getattr(settings, "ai_embedding_model", "") or ""
    return model, " ".join(text[:MAX_QUERY_CHARS].split())


def cached_query_embedding(text: str) -> list[float] | None:
    key = _key(text)
    entry = _cache.get(key)
    if entry is None:
        return None
    stored_at, vector = entry
    if time.monotonic() - stored_at > CACHE_TTL_SECONDS:
        _cache.pop(key, None)
        return None
    _cache.move_to_end(key)
    return vector


def remember_query_embedding(text: str, vector: list[float]) -> None:
    key = _key(text)
    _cache[key] = (time.monotonic(), vector)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)


async def _embed_and_remember(text: str, embed: EmbedFn | None = None) -> list[float]:
    vector = list((await (embed or embed_texts)([_key(text)[1]]))[0].values)
    remember_query_embedding(text, vector)
    return vector


async def embed_query_cached(text: str, *, embed: EmbedFn | None = None) -> list[float]:
    """Return the cached vector, join an in-flight prefetch, or embed now.

    Provider errors propagate exactly as an uncached ``embed_texts`` call would.
    """
    if (vector := cached_query_embedding(text)) is not None:
        return vector
    key = _key(text)
    task = _in_flight.get(key)
    if task is None:
        return await _embed_and_remember(text, embed)
    try:
        return await asyncio.shield(task)
    except Exception:  # noqa: BLE001 - prefetch errors are re-raised by the retry below
        # The background prefetch failed; embed again so the error (if any) is
        # reported by the retrieval path that actually needs the vector.
        return await _embed_and_remember(text, embed)


async def await_in_flight_embedding(text: str) -> list[float] | None:
    """Wait for a running prefetch of ``text``; None if there is none or it failed."""
    task = _in_flight.get(_key(text))
    if task is None:
        return cached_query_embedding(text)
    try:
        return await asyncio.shield(task)
    except Exception:  # noqa: BLE001 - failure was logged by the prefetch callback
        return None


def prefetch_query_embedding(text: str) -> None:
    """Start embedding ``text`` in the background; never raises.

    The result is used only if retrieval later searches the same text. A failed
    prefetch is logged and dropped; retrieval then embeds (and reports) on its own.
    """
    key = _key(text)
    if not key[1] or key in _in_flight or cached_query_embedding(text) is not None:
        return

    def _done(task: asyncio.Task[list[float]]) -> None:
        _in_flight.pop(key, None)
        if not task.cancelled() and task.exception() is not None:
            logger.info("query_embedding_prefetch_failed", extra={"error": type(task.exception()).__name__})

    task = asyncio.create_task(_embed_and_remember(text))
    _in_flight[key] = task
    task.add_done_callback(_done)


def clear_query_embedding_cache() -> None:
    _cache.clear()
    _in_flight.clear()
