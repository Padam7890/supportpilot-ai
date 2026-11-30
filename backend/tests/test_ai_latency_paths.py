"""Latency paths: router fast path, speculative query embedding and verified-answer cache.

Live timing before this change: every widget reply made three sequential model calls
(router ~2-3s, composer, verifier) plus a 1.5s query embedding after routing.
"""

from uuid import uuid4

import pytest

from app.features.ai.application import query_embedding_cache as qcache
from app.features.ai.application import retrieval_search
from app.features.ai.application.answer_cache import (
    answer_cache_key,
    get_cached_answer,
    is_cacheable_turn,
    remember_answer,
)
from app.features.ai.application.guarded_generation import GuardedDraft
from app.features.ai.application.intent_routing import service as routing_service
from app.features.ai.application.intent_routing.deterministic import assess_deterministic_route
from app.features.ai.application.intent_routing.schemas import Intent

CUSTOMER = {"sender": "customer", "content": "earlier"}
ASSISTANT = {"sender": "ai", "content": "earlier answer"}


# --- deterministic small talk --------------------------------------------------------


@pytest.mark.parametrize("message", ["hey", "Hi there!", "thank you so much 🙂", "Good morning", "namaste"])
def test_small_talk_is_a_greeting_without_knowledge(message):
    assessment = assess_deterministic_route(message, [])
    assert assessment.intent == Intent.GREETING
    assert not assessment.requires_knowledge


@pytest.mark.parametrize("message", ["ok", "yes", "hey is the charger in stock", "thanks, where is my order"])
def test_confirmations_and_real_requests_are_not_small_talk(message):
    assert assess_deterministic_route(message, []).reason_code != "small_talk"


# --- router fast path ----------------------------------------------------------------


@pytest.fixture
def router_calls(monkeypatch):
    calls: list[str] = []

    async def fake_router(message, *args, **kwargs):
        calls.append(message)
        return None, {}, None, "router_unavailable"

    monkeypatch.setattr(routing_service, "invoke_llm_intent_router", fake_router)
    return calls


async def _route(message, transcript=None):
    return await routing_service.resolve_customer_routing(
        message, transcript or [], channel="widget", for_generation=True,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(("message", "act"), [
    ("hey", "statement"),
    ("What is the warranty on the USB-C charger?", "information_request"),
    ("what is your warranty policy", "information_request"),
    ("Do you support cash on delivery?", "information_request"),
])
async def test_clear_routes_skip_the_model_router(router_calls, message, act):
    resolution = await _route(message)
    assert router_calls == []
    assert resolution.mode in {"deterministic", "deterministic_fast_path"}
    assert resolution.tool_outcome()["customer_message_act"] == act


@pytest.mark.anyio
async def test_fast_path_keeps_evidence_requirements(router_calls):
    assert (await _route("Do you support cash on delivery?")).requires_evidence
    assert not (await _route("hello")).requires_evidence


@pytest.mark.anyio
@pytest.mark.parametrize(("message", "transcript"), [
    ("I bought it last week", []),  # statement, not a question
    ("How long does it last?", [CUSTOMER, ASSISTANT]),  # keyword-free mid-conversation
    ("how long?", []),  # fragment, even on a first turn
    # Flagged for clarification by the turn planner; only the model can clear it.
    ("How long does the smartwatch battery last?", []),
    ("what about the warranty?", [CUSTOMER, ASSISTANT]),  # referential follow-up
    ("cancel my order 1003", []),  # action, high risk
    ("I want a refund, the shipping was terrible", []),  # competing intents
])
async def test_ambiguous_or_risky_turns_still_use_the_model(router_calls, message, transcript):
    await _route(message, transcript)
    assert router_calls == [message]


# --- speculative query embedding ---------------------------------------------------------


class _Vector:
    def __init__(self, values):
        self.values = values


@pytest.mark.anyio
async def test_prefetched_embedding_is_reused_by_search(monkeypatch):
    calls: list[list[str]] = []

    async def fake_embed(texts):
        calls.append(texts)
        return [_Vector([1.0, 2.0]) for _ in texts]

    monkeypatch.setattr(qcache, "embed_texts", fake_embed)
    qcache.prefetch_query_embedding("refund policy")
    assert await qcache.embed_query_cached("refund   policy", embed=fake_embed) == [1.0, 2.0]
    assert await qcache.embed_query_cached("refund policy", embed=fake_embed) == [1.0, 2.0]
    assert calls == [["refund policy"]]


@pytest.mark.anyio
async def test_failed_prefetch_falls_back_to_a_fresh_embedding(monkeypatch):
    async def failing(texts):
        raise RuntimeError("provider down")

    async def working(texts):
        return [_Vector([3.0]) for _ in texts]

    monkeypatch.setattr(qcache, "embed_texts", failing)
    qcache.prefetch_query_embedding("shipping time")
    assert await qcache.embed_query_cached("shipping time", embed=working) == [3.0]


@pytest.mark.anyio
async def test_batch_embedding_skips_already_cached_queries(monkeypatch):
    calls: list[list[str]] = []

    async def fake_embed(texts):
        calls.append(texts)
        return [_Vector([float(len(t))]) for t in texts]

    qcache.remember_query_embedding("refund policy", [9.0])
    monkeypatch.setattr(retrieval_search, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_search, "is_embedding_provider_configured", lambda: True)
    vectors = await retrieval_search.embed_queries(["refund policy", "shipping"])
    assert calls == [["shipping"]]
    assert vectors == {"refund policy": [9.0], "shipping": [8.0]}


# --- verified answer cache -------------------------------------------------------------


CONTEXT = [{"document_id": "d1", "chunk_index": 0, "excerpt": "Battery: up to 5 days"}]


def _draft(**overrides):
    values = {
        "text": "Up to 5 days.", "accepted": True, "grounding_reason": None,
        "citations": [{"document_id": "d1"}], "outcomes": [{"tool": "claim_grounding", "status": "verified"}],
        "usage": {"total_tokens": 900}, "model_name": "m", "answer_resolution": "answered",
    }
    return GuardedDraft(**{**values, **overrides})


def _key(org=None, context=CONTEXT, question="How long does the battery last?"):
    return answer_cache_key(
        organization_id=org or ORG, ai_agent_id=AGENT, instructions="Be brief", question=question, context=context,
    )


ORG, AGENT = uuid4(), uuid4()


def test_repeated_question_with_same_evidence_hits():
    remember_answer(_key(), _draft())
    hit = get_cached_answer(_key(question="how long does the battery last"), [{"tool": "intent_router"}])
    assert hit is not None and hit.text == "Up to 5 days."
    assert hit.usage == {}
    assert {"tool": "answer_cache", "status": "hit"} in hit.outcomes


def test_changed_evidence_or_other_workspace_misses():
    remember_answer(_key(), _draft())
    edited = [{**CONTEXT[0], "excerpt": "Battery: up to 7 days"}]
    assert get_cached_answer(_key(context=edited), []) is None
    assert get_cached_answer(_key(org=uuid4()), []) is None


@pytest.mark.parametrize("draft", [
    _draft(accepted=False), _draft(citations=[]), _draft(answer_resolution="insufficient_evidence"),
])
def test_only_verified_answers_are_stored(draft):
    remember_answer(_key(), draft)
    assert get_cached_answer(_key(), []) is None


def test_only_self_contained_widget_turns_are_cacheable():
    assert is_cacheable_turn(execution_kind="widget_reply", transcript=[CUSTOMER], integration_context={})
    assert not is_cacheable_turn(execution_kind="widget_reply", transcript=[CUSTOMER, ASSISTANT, CUSTOMER],
                                 integration_context={})
    assert not is_cacheable_turn(execution_kind="reply_draft", transcript=[CUSTOMER], integration_context={})
    assert answer_cache_key(organization_id=ORG, ai_agent_id=AGENT, instructions=None,
                            question="q", context=[]) is None
