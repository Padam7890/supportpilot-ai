#!/usr/bin/env python3
"""End-to-end RAG evaluation against a live tenant knowledge base.

Runs each case through the same knowledge path as a widget reply: intent routing,
multi-query hybrid retrieval and guarded generation with the grounding check. It makes
real model calls, so it costs tokens; run it against a test or staging tenant.

Scoring is deliberately simple and reproducible:
- a case passes when every ``expect_any`` group has at least one phrase in the reply,
  no ``forbid`` phrase appears, and the reply is not the blocked fallback (unless
  ``allow_fallback``);
- score = passed / total x 10.

The catalog recommendation path is not exercised; product cases here measure what the
knowledge base can answer.

Usage (inside the API or worker container):
    python scripts/rag_live_eval.py --organization-id <uuid> --agent-id <uuid> [--repeat 2]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.db.session import SessionLocal, set_tenant_context
from app.features.ai.application.guarded_generation import generate_guarded_draft
from app.features.ai.application.intent_routing.service import resolve_customer_routing
from app.features.ai.application.multi_query_retrieval import (
    plan_retrieval_queries,
    search_with_queries,
    split_sub_questions,
)
from app.features.ai.application.retrieval_search import (
    KnowledgeSearchResult,
    embed_queries,
    search_agent_knowledge,
)

CASES_PATH = _ROOT / "tests" / "rag_eval" / "live_cases.json"
FALLBACK_MARKER = "couldn't verify the details in the available sources"
_MODEL_CALL_EVENT = "ai_provider_request_completed"


class _CallCounter(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage().startswith(_MODEL_CALL_EVENT):
            self.count += 1


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    category: str
    passed: bool
    blocked: bool
    grounding_reason: str
    latency_ms: int
    model_calls: int
    query_count: int
    reply: str
    failure: str | None


def _phrase_groups(case: dict[str, object]) -> list[list[str]]:
    raw = case.get("expect_any", [])
    if not isinstance(raw, list):
        raise TypeError(f"{case.get('id')}: expect_any must be a list of lists")
    return [[str(phrase) for phrase in group] for group in raw if isinstance(group, list)]


def _forbidden(case: dict[str, object]) -> list[str]:
    raw = case.get("forbid", [])
    if not isinstance(raw, list):
        raise TypeError(f"{case.get('id')}: forbid must be a list")
    return [str(phrase) for phrase in raw]


def _evaluate_reply(case: dict[str, object], reply: str, blocked: bool) -> str | None:
    folded = reply.casefold().replace("\u2019", "'")
    if blocked and not case.get("allow_fallback"):
        return "blocked"
    for group in _phrase_groups(case):
        if not any(phrase.casefold() in folded for phrase in group):
            return f"missing one of {group}"
    for phrase in _forbidden(case):
        if phrase.casefold() in folded:
            return f"forbidden: {phrase}"
    return None


async def _run_case(
    case: dict[str, object], *, organization_id: UUID, agent_id: UUID, counter: _CallCounter,
) -> CaseResult:
    question = str(case["question"])
    counter.count = 0
    started = time.monotonic()
    routing = await resolve_customer_routing(question, [], channel="widget", for_generation=True)
    interpretation = routing.llm.follow_up if routing.llm else None
    extra = interpretation.retrieval_query if interpretation else None
    queries = plan_retrieval_queries(question, [*split_sub_questions(question), extra])

    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)

        query_vectors = await embed_queries(queries) if len(queries) > 1 else {}

        async def search_one(query: str, limit: int) -> KnowledgeSearchResult:
            return await search_agent_knowledge(
                db, organization_id=organization_id, ai_agent_id=agent_id,
                search_text=query, limit=limit, query_vector=query_vectors.get(query),
            )

        result = await search_with_queries(queries, search_one)
    context = [
        {
            "document_id": str(m.document_id), "document_name": m.document_name,
            "knowledge_base_name": m.knowledge_base_name, "chunk_index": m.chunk_index,
            "excerpt": m.excerpt[:800],
        }
        for m in result.matches
    ]
    citations = [{**item, "excerpt": str(item["excerpt"])[:320]} for item in context]
    draft = await generate_guarded_draft(
        execution_id=f"eval-{case['id']}", execution_kind="widget_reply", question=question,
        instructions=None, transcript=[], context=context, integration_context={},
        citations=citations, outcomes=[], requires_evidence=routing.requires_evidence,
        correlation_id=None,
    )
    grounding = next((o for o in draft.outcomes if o.get("tool") == "claim_grounding"), {})
    reply = draft.text
    blocked = FALLBACK_MARKER in reply.casefold()
    failure = _evaluate_reply(case, reply, blocked)
    return CaseResult(
        case_id=str(case["id"]), category=str(case.get("category", "")), passed=failure is None,
        blocked=blocked, grounding_reason=str(grounding.get("reason", "-")),
        latency_ms=round((time.monotonic() - started) * 1000), model_calls=counter.count,
        query_count=len(queries), reply=reply, failure=failure,
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--organization-id", type=UUID, required=True)
    parser.add_argument("--agent-id", type=UUID, required=True)
    parser.add_argument("--repeat", type=int, default=1, help="runs per case (model output varies)")
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)
    counter = _CallCounter()
    logging.getLogger("app.features.ai.infrastructure.llm_gateway").setLevel(logging.INFO)
    logging.getLogger("app.features.ai.infrastructure.llm_gateway").addHandler(counter)

    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only.split(","))
        cases = [case for case in cases if case["id"] in wanted]
    results: list[CaseResult] = []
    for case in cases:
        for _ in range(max(1, args.repeat)):
            try:
                outcome = await _run_case(
                    case, organization_id=args.organization_id, agent_id=args.agent_id,
                    counter=counter,
                )
            except Exception as exc:  # noqa: BLE001 - a crashing case is a failed case, keep evaluating
                outcome = CaseResult(
                    case_id=str(case["id"]), category=str(case.get("category", "")),
                    passed=False, blocked=True, grounding_reason="error", latency_ms=0,
                    model_calls=counter.count, query_count=0, reply="",
                    failure=f"error: {type(exc).__name__}: {exc}"[:160],
                )
            results.append(outcome)
            mark = "PASS" if outcome.passed else "FAIL"
            print(
                f"{mark} {outcome.case_id:<28} {outcome.latency_ms:>6}ms calls={outcome.model_calls} "
                f"q={outcome.query_count} grounding={outcome.grounding_reason:<26} "
                f"{outcome.failure or ''} | {outcome.reply[:90].replace(chr(10), ' ')}"
            )

    passed = sum(result.passed for result in results)
    latencies = [result.latency_ms for result in results]
    print("\n=== summary ===")
    print(f"score={passed / len(results) * 10:.1f}/10 passed={passed}/{len(results)}")
    print(f"blocked={sum(result.blocked for result in results)}")
    print(
        f"latency_ms median={statistics.median(latencies):.0f} "
        f"p90={sorted(latencies)[int(len(latencies) * 0.9) - 1]:.0f}"
    )
    print(f"model_calls avg={statistics.mean(result.model_calls for result in results):.2f}")
    for category in sorted({result.category for result in results}):
        group = [result for result in results if result.category == category]
        print(f"  {category:<10} {sum(r.passed for r in group)}/{len(group)}")
    if args.json_out:
        args.json_out.write_text(
            json.dumps([result.__dict__ for result in results], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    asyncio.run(main())
