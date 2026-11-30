"""Resolve customer routing with opt-in LLM-first interpretation and safe fallbacks."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from app.core.config import settings
from app.features.ai.application.catalog_discovery import is_catalog_discovery_request
from app.features.ai.application.conversation_interpretation_policy import (
    ConversationInterpretationPolicy,
)
from app.features.ai.application.conversation_orchestration import (
    CustomerTurnPlan,
    plan_widget_turn,
)
from app.features.ai.application.conversation_understanding import (
    read_policy_conversation,
    understand_conversation_turn,
)
from app.features.ai.application.follow_up import (
    FollowUp,
    read_pending_turn,
    resolve_follow_up,
    resolve_order_support,
)
from app.features.ai.application.intent_routing.deterministic import (
    assess_deterministic_route,
    looks_like_information_request,
)
from app.features.ai.application.intent_routing.llm_router import invoke_llm_intent_router
from app.features.ai.application.intent_routing.metrics import (
    IntentRouterMetrics,
    estimate_router_cost_usd,
    log_intent_router_event,
    record_aggregate,
)
from app.features.ai.application.intent_routing.policy import should_invoke_llm_router
from app.features.ai.application.intent_routing.schemas import (
    DeterministicRouteAssessment,
    Intent,
    RoutingDecision,
)
from app.features.ai.application.policy_follow_up import PolicyFollowUp, resolve_policy_follow_up
from app.services import widget_ai

CLARIFICATION_PROMPT = (
    "I want to make sure I help with the right thing. Could you share a bit more detail "
    "about what you need—for example your order, a product, or a store policy?"
)


@dataclass
class CustomerRoutingResolution:
    deterministic: DeterministicRouteAssessment
    llm: RoutingDecision | None = None
    mode: str = "deterministic"
    failure_code: str | None = None
    clarify: bool = False
    multi_intent: bool = False
    metrics: IntentRouterMetrics = field(default_factory=IntentRouterMetrics)
    understanding: dict[str, object] = field(default_factory=dict)
    # Set when the model was skipped for a clear route; the model's own act wins otherwise.
    deterministic_message_act: str | None = None

    @property
    def requires_evidence(self) -> bool:
        assessment = self.deterministic
        if assessment.requires_tools or assessment.intent in {
            Intent.ORDER, Intent.REFUND, Intent.PRODUCT,
        }:
            return True
        if assessment.requires_context or assessment.competing:
            return True
        # The default knowledge classification means "unknown". Only a
        # confident, unambiguous GENERAL prediction can relax that fallback.
        if (
            settings.ai_conversation_llm_first_enabled
            and assessment.reason_code == "default_knowledge"
            and self.llm is not None
            and not self.clarify
            and not self.multi_intent
            and not self.llm.requires_context
            and len(self.llm.intents) == 1
        ):
            decision = self.llm.intents[0]
            return not (
                decision.intent in {Intent.GENERAL, Intent.GREETING}
                and decision.confidence >= settings.ai_intent_router_high_confidence
                and not decision.requires_knowledge
                and not decision.requires_tools
            )
        return assessment.requires_knowledge or bool(
            self.llm and any(item.requires_knowledge or item.requires_tools for item in self.llm.intents)
        )

    def tool_outcome(self) -> dict[str, object]:
        det = self.deterministic
        return {
            "tool": "intent_router",
            "status": "completed" if not self.failure_code else "degraded",
            "mode": self.mode,
            "primary_intent": det.intent.value,
            "customer_message_act": (
                self.llm.customer_message_act if self.llm else self.deterministic_message_act or "unclear"
            ),
            "deterministic_confidence": det.confidence,
            "candidate_intents": [intent.value for intent in det.candidate_intents],
            "requires_context": det.requires_context,
            "requires_tools": det.requires_tools,
            "requires_knowledge": det.requires_knowledge,
            "risk_level": det.risk_level,
            "llm_failure_code": self.failure_code,
            "multi_intent": self.multi_intent,
            "should_clarify": self.clarify,
            "llm_intents": [
                {
                    "intent": item.intent.value,
                    "confidence": item.confidence,
                    "requires_knowledge": item.requires_knowledge,
                    "requires_tools": item.requires_tools,
                }
                for item in self.llm.intents
            ] if self.llm else [],
            "metrics": self.metrics.to_log_fields(),
            "understanding": self.understanding,
        }


async def resolve_customer_routing(
    message: str,
    transcript: list[dict[str, str]],
    *,
    channel: str,
    for_generation: bool = False,
    allow_model: bool = True,
    interpret_follow_up: bool = False,
    follow_up_topic: str | None = None,
) -> CustomerRoutingResolution:
    started = time.monotonic()
    understanding = understand_conversation_turn(message, transcript)
    assessment = assess_deterministic_route(message, transcript)
    metrics = IntentRouterMetrics(deterministic_route_count=1)
    if assessment.competing or assessment.confidence < 0.75:
        metrics.ambiguous_intent_count = 1

    resolution = CustomerRoutingResolution(
        deterministic=assessment, mode="deterministic",
        multi_intent=assessment.competing or understanding.multi_intent,
        understanding={
            "language": understanding.language,
            "contextual_follow_up": understanding.contextual_follow_up,
            "topic_switch": understanding.topic_switch,
            "correction": understanding.correction,
            "negated_action": understanding.negated_action,
            "multi_intent": understanding.multi_intent,
            "needs_clarification": understanding.needs_clarification,
        },
    )
    if resolution.multi_intent:
        metrics.multi_intent_count = 1
    if understanding.needs_clarification:
        resolution.clarify = True
    # Standalone negations and context-free references are deterministic;
    # an extra model call cannot authorize an action or invent missing context.
    interpret_commerce = (
        for_generation and settings.ai_intent_router_enabled and assessment.requires_tools
    )
    invoke = allow_model and ConversationInterpretationPolicy(
        model_first=(
            for_generation
            and settings.ai_conversation_llm_first_enabled
            and assessment.reason_code == "default_knowledge"
        ),
    ).should_use_model(
        risk_level=assessment.risk_level,
        negated_action=understanding.negated_action,
        needs_clarification=understanding.needs_clarification and not interpret_follow_up,
        semantic_signal=(
            understanding.correction
            or understanding.contextual_follow_up
            or interpret_follow_up
            or interpret_commerce
        ),
        legacy_router_would_invoke=(
            interpret_follow_up or should_invoke_llm_router(assessment, message)
        ),
    )
    llm_invoked = False
    fast_act = (
        _clear_route_message_act(message, transcript, assessment, understanding)
        if for_generation and not interpret_follow_up and not interpret_commerce
        else None
    )
    if fast_act is not None:
        resolution.deterministic_message_act = fast_act
    if invoke and fast_act is not None:
        # Latency: the route is already unambiguous, so the model call (~2-3s)
        # could not change what happens next. Evidence rules are unchanged.
        invoke = False
        resolution.mode = "deterministic_fast_path"

    if invoke:
        llm_invoked = True
        metrics.llm_router_invocation_count = 1
        decision, usage, router_model, failure = await invoke_llm_intent_router(
            message, transcript, assessment,
            **({"channel": channel} if for_generation else {}),
            **({"follow_up_topic": follow_up_topic} if interpret_follow_up else {}),
            require_follow_up=(
                interpret_follow_up
                or understanding.negated_action
                or understanding.correction
                or understanding.contextual_follow_up
                or interpret_commerce
            ),
        )
        if decision is not None and not assessment.requires_tools and any(
            item.requires_tools or (
                item.intent in {Intent.ORDER, Intent.REFUND}
                and not (interpret_follow_up and decision.follow_up is not None)
            )
            for item in decision.intents
        ) and assessment.intent not in {Intent.ORDER, Intent.REFUND}:
            # Model-suggested commerce actions cannot upgrade a deterministic
            # non-commerce request into an actionable order/refund workflow.
            decision = None
            failure = "unsafe_llm_commerce_escalation"
        if decision is not None:
            resolution.mode = "llm"
            resolution.llm = decision
            resolution.multi_intent = len(decision.intents) > 1 or assessment.competing or understanding.multi_intent
            resolution.clarify = decision.should_clarify or any(
                item.confidence < settings.ai_intent_router_low_confidence for item in decision.intents
            )
            if resolution.multi_intent:
                metrics.multi_intent_count = 1
            metrics.router_prompt_tokens = usage.get("prompt_tokens", 0)
            metrics.router_completion_tokens = usage.get("completion_tokens", 0)
            metrics.estimated_router_cost_usd = estimate_router_cost_usd(
                prompt_tokens=metrics.router_prompt_tokens,
                completion_tokens=metrics.router_completion_tokens,
                model_name=router_model,
            )
        else:
            metrics.llm_router_failure_count = 1
            resolution.failure_code = failure
            resolution.clarify = (
                assessment.confidence < settings.ai_intent_router_low_confidence
                or assessment.competing and assessment.risk_level != "high"
            )
            resolution.mode = "deterministic_fallback"

    metrics.routing_latency_ms = round((time.monotonic() - started) * 1000)
    resolution.metrics = metrics
    record_aggregate(llm_invoked=llm_invoked)
    log_intent_router_event(metrics, mode=resolution.mode, reason_code=assessment.reason_code)
    return resolution


MIN_SELF_CONTAINED_WORDS = 5
FAST_PATH_REASONS = frozenset({"small_talk", "policy_question", "product_question", "default_knowledge"})


def _clear_route_message_act(
    message: str,
    transcript: list[dict[str, str]],
    assessment: DeterministicRouteAssessment,
    understanding: object,
) -> str | None:
    """Return the message act when routing needs no model, else None.

    Only low-risk, single-intent turns qualify: greetings, and standalone questions.
    Mid-conversation, any contextual signal keeps the model; on a first turn there is
    no earlier context, so a full question (not a fragment like "how long?") is clear.
    Corrections, negations, competing intents and actions always keep the model.
    """
    if (
        assessment.reason_code not in FAST_PATH_REASONS
        or assessment.competing
        or assessment.requires_tools
        or assessment.risk_level != "low"
        or getattr(understanding, "correction", False)
        or getattr(understanding, "negated_action", False)
        # The turn planner turns this flag into a clarification unless a model
        # interpretation clears it, so these turns must keep the model.
        or getattr(understanding, "needs_clarification", False)
    ):
        return None
    first_turn = sum(1 for turn in transcript if turn.get("sender") == "customer") <= 1 and all(
        turn.get("sender") == "customer" for turn in transcript
    )
    contextual = assessment.requires_context or getattr(understanding, "contextual_follow_up", False)
    if assessment.reason_code == "small_talk":
        return None if contextual and not first_turn else "statement"
    if not looks_like_information_request(message):
        return None
    if first_turn:
        return "information_request" if len(message.split()) >= MIN_SELF_CONTAINED_WORDS else None
    if contextual or assessment.reason_code == "default_knowledge":
        # A keyword-free or referential question mid-conversation may lean on earlier turns.
        return None
    return "information_request"


def apply_routing_to_widget_plan(
    message: str,
    transcript: list[dict[str, str]],
    resolution: CustomerRoutingResolution,
    *,
    base: CustomerTurnPlan | None = None,
) -> CustomerTurnPlan:
    if base is None:
        base = plan_widget_turn(message, transcript)
    if base.route != "knowledge":
        return base

    intent_set = {item.intent for item in resolution.llm.intents} if resolution.llm else set()
    if resolution.llm is None:
        intent_set = set(resolution.deterministic.candidate_intents)

    follow_up = resolution.llm.follow_up if resolution.llm else None
    information_only = bool(
        follow_up
        and follow_up.confidence >= settings.ai_intent_router_high_confidence
        and follow_up.action == "information"
        and follow_up.confirmation != "retract"
    )
    if (
        Intent.ORDER in intent_set
        and resolution.deterministic.requires_tools
        and not information_only
    ):
        sensitive = widget_ai.widget_sensitive_reply(message)
        if sensitive is not None:
            draft, safe_summary = sensitive
            return CustomerTurnPlan(
                route="sensitive",
                draft=draft,
                safe_summary=safe_summary,
                intent="multi_intent_order",
                reply_status="escalated",
                tool_name="intent_router_sensitive",
            )

    should_clarify = resolution.clarify
    if resolution.llm is not None:
        should_clarify = should_clarify or resolution.llm.should_clarify
    if should_clarify and (
        resolution.understanding.get("needs_clarification") is True
        or resolution.llm is not None
        or resolution.deterministic.confidence < settings.ai_intent_router_low_confidence
    ):
        return CustomerTurnPlan(
            route="clarification",
            draft=CLARIFICATION_PROMPT,
            safe_summary="Intent was ambiguous; a clarification was returned without inventing store facts.",
            intent="clarification",
            tool_name="intent_router_clarification",
        )
    return base


async def resolve_contextual_policy_turn(
    message: str,
    transcript: list[dict[str, str]],
    *,
    channel: str,
    agent_id: UUID,
    now: datetime,
) -> tuple[PolicyFollowUp | None, CustomerRoutingResolution | None]:
    """Resolve context first and return any router result for reuse by normal routing."""
    state = read_policy_conversation(
        message, transcript, agent_id=agent_id, now=now, preview=channel == "playground",
    )
    if state is None:
        return None, None
    assessment = assess_deterministic_route(message, transcript)
    if assessment.requires_tools or assessment.intent in {Intent.HANDOFF, Intent.GREETING}:
        return None, None
    source_time = now
    if transcript and transcript[-1].get("sender") == "customer":
        try:
            submitted = datetime.fromisoformat(transcript[-1].get("created_at", ""))
        except ValueError:
            submitted = now
        if submitted.tzinfo is not None and submitted <= now:
            source_time = submitted
    if fast := resolve_policy_follow_up(message, state, source_time):
        return fast, None
    if (
        widget_ai.PURCHASE_INTENT.search(message)
        or is_catalog_discovery_request(message)
    ):
        return None, None
    routing = await resolve_customer_routing(
        message, transcript, channel=channel, for_generation=True, interpret_follow_up=True,
        follow_up_topic=state.topic,
    )
    interpretation = routing.llm.follow_up if routing.llm is not None else None
    if (
        interpretation is None
        or interpretation.confidence < settings.ai_intent_router_high_confidence
        or routing.multi_intent
    ):
        return None, routing
    return resolve_policy_follow_up(message, state, source_time, interpretation=interpretation), routing


async def resolve_refund_slot(
    message: str,
    transcript: list[dict[str, str]],
    *,
    agent_id: UUID,
    source_message_id: UUID | None,
    now: datetime,
) -> tuple[FollowUp | None, CustomerRoutingResolution | None]:
    """Interpret one turn against the active persisted question and reuse its decision.

    The model may identify meaning and extracted text, but every extracted value is
    still checked by deterministic parsers and the existing authorized workflows.
    """
    state = read_pending_turn(message, transcript, agent_id, now)
    if state is None:
        return None, None
    assessment = assess_deterministic_route(message, transcript)
    if assessment.intent == Intent.GREETING or assessment.reason_code == "policy_question":
        return None, None
    routing = await resolve_customer_routing(
        message, transcript, channel="widget", for_generation=True, interpret_follow_up=True,
        follow_up_topic=(
            f"Active intent: {state.active_intent}. Workflow stage: {state.stage}. "
            f"Expected answer type: {state.expected_answer_type}. "
            f"Requested action: {state.order_action or 'none'}."
        ),
    )
    interpretation = routing.llm.follow_up if routing.llm is not None else None
    if interpretation is None or interpretation.confidence < settings.ai_intent_router_high_confidence or routing.multi_intent:
        return None, routing
    if state.active_intent == "order":
        return resolve_order_support(
            message, state, source_message_id=source_message_id, interpretation=interpretation,
        ), routing
    return resolve_follow_up(
        message, state, source_message_id=source_message_id, interpretation=interpretation,
    ), routing
