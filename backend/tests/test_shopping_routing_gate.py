"""Phase 1 regression tests: product search must follow the semantic intent router.

Live widget failures this guards against:
- "what's your phone number?"          -> "couldn't find any phones"
- "how much is the laptop sleeve"      -> "couldn't find any laptops" (price was in the knowledge base)
- "my earbuds broke after 2 days"      -> treated as an earbuds shopping request
- "earbuds under $50"                  -> "couldn't find any earbudss"
"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.features.ai.domain.shopping_state import shopping_routing_gate
from app.schemas.recommendations import RecommendationIntent, RecommendationResult
from app.services import recommendation_conversation as conversation
from app.services.recommendation_conversation import (
    ShoppingConversationState,
    ShoppingTurnAnalysis,
    process_widget_shopping_turn,
)
from app.services.recommendations import CatalogCandidate, build_recommendation_result


def _outcome(*intents: str, act: str = "information_request", mode: str = "llm") -> dict[str, object]:
    return {
        "mode": mode,
        "customer_message_act": act,
        "llm_intents": [
            {"intent": intent, "confidence": 0.95, "requires_knowledge": True, "requires_tools": False}
            for intent in intents
        ],
    }


# --- gate decisions -------------------------------------------------------


def test_product_intent_allows_shopping():
    assert shopping_routing_gate(_outcome("product")) == "allow"


@pytest.mark.parametrize("intent", ["general", "greeting", "order", "refund", "handoff"])
def test_confident_non_product_intent_leaves_shopping_even_mid_session(intent):
    # "what's your phone number?" is classified general and must not be read as a
    # phone search, even while an earlier product session is still active.
    assert shopping_routing_gate(_outcome(intent)) == "deny"


@pytest.mark.parametrize("intent", ["clarification", "knowledge"])
def test_ambiguous_or_knowledge_turns_may_continue_an_active_session(intent):
    # Live: "something cheaper" after a snowboard search was classified knowledge.
    assert shopping_routing_gate(_outcome(intent)) == "follow_up_only"


def test_complaint_about_a_product_never_enters_shopping():
    assert shopping_routing_gate(_outcome("complaint")) == "deny"
    assert shopping_routing_gate(_outcome("complaint", "product", act="statement")) == "deny"


def test_statements_and_corrections_never_enter_shopping():
    assert shopping_routing_gate(_outcome("product", act="statement")) == "deny"
    assert shopping_routing_gate(_outcome("product", act="correction")) == "deny"


def test_frustrated_shopper_asking_for_products_is_still_allowed():
    assert shopping_routing_gate(_outcome("complaint", "product")) == "allow"


@pytest.mark.parametrize(
    "outcome",
    [None, {}, _outcome("general", mode="deterministic_fallback"), {"mode": "llm", "llm_intents": []},
     {"mode": "llm", "llm_intents": "malformed"}],
)
def test_without_a_validated_router_decision_keep_legacy_keyword_behavior(outcome):
    assert shopping_routing_gate(outcome) == "allow"


# --- shopping turn integration ---------------------------------------------


def _fail_if_called(*_args, **_kwargs):
    raise AssertionError("catalog must not be queried for this turn")


@pytest.mark.anyio
@pytest.mark.parametrize("gate", ["deny", "follow_up_only"])
async def test_gated_fresh_turn_never_queries_catalog(monkeypatch, gate):
    monkeypatch.setattr(conversation, "load_candidates", _fail_if_called)
    monkeypatch.setattr(conversation, "analyze_shopping_turn", _fail_if_called)
    outcome = await process_widget_shopping_turn(
        None, uuid4(), uuid4(), "what's your phone number?", None, None, routing_gate=gate,
    )
    assert not outcome.handled


@pytest.mark.anyio
async def test_follow_up_only_lets_an_active_shopping_session_continue(monkeypatch):
    calls: list[str] = []

    async def fake_load_candidates(_db, _org, question):
        calls.append(question)
        return [], ["phone"], []

    async def fake_analyze(*_args, **_kwargs):
        return ShoppingTurnAnalysis(action="none"), {}, None

    monkeypatch.setattr(conversation, "load_candidates", fake_load_candidates)
    monkeypatch.setattr(conversation, "analyze_shopping_turn", fake_analyze)
    active = ShoppingConversationState(active=True, intent=RecommendationIntent(category="phone"))
    await process_widget_shopping_turn(
        None, uuid4(), uuid4(), "a cheaper one", active.model_dump(mode="json"), None,
        routing_gate="follow_up_only",
    )
    assert calls == ["a cheaper one"]


async def _run_recommend_turn(
    monkeypatch, *, raw_state, result: RecommendationResult, action: str = "start_or_refine",
):
    async def fake_load_candidates(_db, _org, _question):
        return [], ["earbuds"], []

    async def fake_analyze(*_args, **_kwargs):
        return ShoppingTurnAnalysis(
            action=action, intent_patch=RecommendationIntent(category="earbuds", budget_amount=Decimal(50)),
        ), {}, None

    async def fake_recommend(_db, _org, _question, _state):
        return conversation.RecommendationToolOutput(result=result), []

    monkeypatch.setattr(conversation, "load_candidates", fake_load_candidates)
    monkeypatch.setattr(conversation, "analyze_shopping_turn", fake_analyze)
    monkeypatch.setattr(conversation, "invoke_recommend_products", fake_recommend)
    return await process_widget_shopping_turn(
        None, uuid4(), uuid4(), "I need wireless earbuds under $50", raw_state, None,
        routing_gate="allow",
    )


def _snowboard() -> CatalogCandidate:
    now = datetime.now(UTC)
    product = SimpleNamespace(
        id=uuid4(), title="The Minimal Snowboard", description="", brand="Acme",
        category="snowboard", specifications={}, images=[],
        canonical_url="https://store.example/product", updated_at=now,
    )
    variant = SimpleNamespace(
        id=uuid4(), title="Standard", attributes={}, price=Decimal(500),
        currency="USD", availability="available",
    )
    return CatalogCandidate(product, variant)


def _no_match() -> RecommendationResult:
    # The catalog has products, but none in the requested category.
    return build_recommendation_result(
        "I need wireless earbuds",
        RecommendationIntent(category="earbuds", is_recommendation=True),
        [_snowboard()],
        catalog_empty=False,
    )


@pytest.mark.anyio
async def test_fresh_catalog_no_match_falls_back_to_knowledge_retrieval(monkeypatch):
    result = _no_match()
    assert result.response_type == "no_match"
    outcome = await _run_recommend_turn(monkeypatch, raw_state=None, result=result)
    assert not outcome.handled
    assert outcome.draft is None


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["change_category"])
async def test_new_search_in_active_session_also_falls_back_to_knowledge(monkeypatch, action):
    # Live failure: an old snowboard/laptop session turned "earbuds under $50" into
    # "couldn't find any laptop products" instead of answering from the knowledge base.
    active = ShoppingConversationState(active=True, intent=RecommendationIntent(category="laptop"))
    outcome = await _run_recommend_turn(
        monkeypatch, raw_state=active.model_dump(mode="json"), result=_no_match(), action=action,
    )
    assert not outcome.handled


@pytest.mark.anyio
@pytest.mark.parametrize(
    "action", ["start_or_refine", "change_budget", "change_brand", "add_preference"],
)
async def test_refinement_no_match_keeps_catalog_explanation(monkeypatch, action):
    # Live failure: "something cheaper than $600" in a snowboard session was sent to
    # the knowledge base because the analyzer labels refinements start_or_refine.
    active = ShoppingConversationState(active=True, intent=RecommendationIntent(category="earbuds"))
    outcome = await _run_recommend_turn(
        monkeypatch, raw_state=active.model_dump(mode="json"), result=_no_match(), action=action,
    )
    assert outcome.handled
    assert outcome.draft


def test_no_match_reply_does_not_double_pluralize_category():
    explanation = _no_match().explanation
    assert "earbudss" not in explanation
    assert "earbuds products" in explanation


@pytest.mark.anyio
async def test_refinement_naming_a_different_product_type_falls_back_to_knowledge(monkeypatch):
    # Live failure: with a snowboard session active, the analyzer read
    # "earbuds under $50, black" as a budget refinement of the snowboard search.
    active = ShoppingConversationState(active=True, intent=RecommendationIntent(category="snowboard"))
    outcome = await _run_recommend_turn(
        monkeypatch, raw_state=active.model_dump(mode="json"), result=_no_match(),
        action="change_budget",
    )
    assert not outcome.handled


def test_mentioned_categories_uses_whole_words():
    from app.features.ai.domain.catalog import mentioned_categories

    assert mentioned_categories("I need wireless earbuds under $50") == {"earbuds"}
    assert mentioned_categories("a cheaper one please") == set()
    assert "phone" not in mentioned_categories("my headphones-free life")
