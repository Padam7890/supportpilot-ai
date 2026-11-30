"""Reuse verified answers to repeated first-turn knowledge questions.

The cache key covers everything the composer and verifier see: workspace, bot,
bot instructions, the normalized question and the exact retrieved evidence. Editing
a document changes the evidence and therefore the key, so a stale answer can never
be served; entries also expire. Only accepted, fully answered, cited replies are
stored, and only for self-contained first turns (no earlier conversation), where the
same question with the same evidence deterministically deserves the same answer.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import replace
from typing import Any
from uuid import UUID

from app.features.ai.application.guarded_generation import GuardedDraft

CACHE_TTL_SECONDS = 30 * 60
CACHE_MAX_ENTRIES = 1024

_cache: OrderedDict[str, tuple[float, GuardedDraft]] = OrderedDict()


def _normalize(question: str) -> str:
    return " ".join(question.casefold().split()).rstrip("?!. ")


def answer_cache_key(
    *,
    organization_id: UUID,
    ai_agent_id: UUID | None,
    instructions: str | None,
    question: str,
    context: list[dict[str, Any]],
) -> str | None:
    if ai_agent_id is None or not context or not _normalize(question):
        return None
    payload = json.dumps(
        {
            "org": str(organization_id),
            "agent": str(ai_agent_id),
            "instructions": instructions or "",
            "question": _normalize(question),
            "context": context,
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def is_cacheable_turn(*, execution_kind: str, transcript: list[dict[str, str]], integration_context: dict) -> bool:
    if execution_kind != "widget_reply" or integration_context:
        return False
    customer_turns = sum(1 for turn in transcript if turn.get("sender") == "customer")
    other_turns = sum(1 for turn in transcript if turn.get("sender") != "customer")
    return customer_turns <= 1 and other_turns == 0


def get_cached_answer(key: str, outcomes: list[dict[str, Any]]) -> GuardedDraft | None:
    entry = _cache.get(key)
    if entry is None:
        return None
    stored_at, draft = entry
    if time.monotonic() - stored_at > CACHE_TTL_SECONDS:
        _cache.pop(key, None)
        return None
    _cache.move_to_end(key)
    grounding = [item for item in draft.outcomes if item.get("tool") == "claim_grounding"]
    return replace(
        draft,
        outcomes=[*outcomes, *grounding, {"tool": "answer_cache", "status": "hit"}],
        usage={},
    )


def remember_answer(key: str, draft: GuardedDraft) -> None:
    if not (draft.accepted and draft.citations and draft.answer_resolution == "answered"):
        return
    _cache[key] = (time.monotonic(), draft)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)


def clear_answer_cache() -> None:
    _cache.clear()
