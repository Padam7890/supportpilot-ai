"""Multi-query knowledge retrieval: query planning and rank fusion.

One customer message can need more than one search:

- a non-English message against English documents needs the router's English
  ``retrieval_query`` in addition to the raw text, because keyword search cannot
  cross languages and embeddings do so weakly;
- a message with several questions needs one search per question, otherwise the
  top-k is spent on whichever question dominates the embedding.

Each query runs through the same tenant- and bot-scoped ``search_agent_knowledge``;
this module only decides which queries to run and how to merge the ranked lists.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace

from app.features.ai.application.retrieval_search import (
    RRF_K,
    KnowledgeMatch,
    KnowledgeSearchResult,
)

MAX_RETRIEVAL_QUERIES = 4  # resolved topic query + up to three questions
MAX_QUERY_CHARS = 2000
BASE_RESULT_LIMIT = 6
EXTRA_RESULTS_PER_QUERY = 2
MAX_FUSED_RESULTS = 10
_MIN_SUB_QUESTION_WORDS = 3
_SUB_QUESTION_BOUNDARY = re.compile(r"(?<=[?？।])\s+|\s*[\n;]+\s*")


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def split_sub_questions(text: str) -> list[str]:
    """Split a message into separate questions when it clearly asks more than one.

    Only question marks (including the Devanagari danda), newlines and semicolons
    are boundaries; commas and "and" are too ambiguous. A part shorter than three
    words is not treated as its own question.
    """
    parts = [part.strip() for part in _SUB_QUESTION_BOUNDARY.split(text) if part.strip()]
    questions = [part for part in parts if len(part.split()) >= _MIN_SUB_QUESTION_WORDS]
    return questions if len(questions) >= 2 else []


def plan_retrieval_queries(
    primary: str,
    extras: Sequence[str | None] = (),
    *,
    max_queries: int = MAX_RETRIEVAL_QUERIES,
) -> list[str]:
    """Return the primary query first, then distinct extra queries, capped."""
    planned: list[str] = []
    seen: set[str] = set()
    for candidate in (primary, *extras):
        if not candidate:
            continue
        query = candidate.strip()[:MAX_QUERY_CHARS]
        key = _normalized(query)
        if not key or key in seen:
            continue
        seen.add(key)
        planned.append(query)
        if len(planned) >= max_queries:
            break
    return planned


def fused_result_limit(query_count: int) -> int:
    return min(BASE_RESULT_LIMIT + EXTRA_RESULTS_PER_QUERY * max(0, query_count - 1), MAX_FUSED_RESULTS)


def fuse_search_results(
    results: Sequence[KnowledgeSearchResult],
    *,
    limit: int,
    k: int = RRF_K,
) -> KnowledgeSearchResult:
    """Merge per-query ranked lists with reciprocal rank fusion.

    Each query's top hit receives the same score, so every question in the message
    gets its best evidence before any single question gets its second-best. Chunks
    found by several queries rank higher. Duplicates are merged by document and chunk.
    """
    if not results:
        raise ValueError("at least one search result is required")
    if len(results) == 1:
        return results[0]

    scores: dict[tuple[object, int], float] = {}
    first_seen: dict[tuple[object, int], KnowledgeMatch] = {}
    for result in results:
        for rank, match in enumerate(result.matches, start=1):
            key = (match.document_id, match.chunk_index)
            scores[key] = scores.get(key, 0.0) + 1 / (k + rank)
            first_seen.setdefault(key, match)
    ordered = sorted(scores, key=lambda key: scores[key], reverse=True)[:limit]
    matches = [replace(first_seen[key], rrf_score=round(scores[key], 6)) for key in ordered]

    primary = results[0]
    methods = sorted({result.retrieval_method for result in results if result.retrieval_method != "none"})
    return KnowledgeSearchResult(
        active_assigned_base_count=primary.active_assigned_base_count,
        ready_document_count=primary.ready_document_count,
        terms_available=any(result.terms_available for result in results),
        matches=matches,
        retrieval_method="+".join(methods) if methods else "none",
        retrieval_latency_ms=sum(result.retrieval_latency_ms for result in results),
        embedding_status=primary.embedding_status,
        embedding_coverage=primary.embedding_coverage,
        retrieval_outcome=_fused_outcome(results, has_matches=bool(matches)),
        keyword_candidate_count=sum(result.keyword_candidate_count for result in results),
        semantic_candidate_count=sum(result.semantic_candidate_count for result in results),
    )


def _fused_outcome(results: Sequence[KnowledgeSearchResult], *, has_matches: bool) -> str:
    if has_matches:
        return "ok"
    outcomes = [result.retrieval_outcome for result in results]
    # Only report a retrieval error when no query could complete normally.
    if all(outcome == "retrieval_error" for outcome in outcomes):
        return "retrieval_error"
    return next((outcome for outcome in outcomes if outcome != "retrieval_error"), outcomes[0])


SearchOne = Callable[[str, int], Awaitable[KnowledgeSearchResult]]


async def search_with_queries(queries: Sequence[str], search_one: SearchOne) -> KnowledgeSearchResult:
    """Run each planned query (sequentially: they share one database session) and fuse."""
    if not queries:
        raise ValueError("at least one query is required")
    if len(queries) == 1:
        return await search_one(queries[0], BASE_RESULT_LIMIT)
    limit = fused_result_limit(len(queries))
    results = [await search_one(query, BASE_RESULT_LIMIT) for query in queries]
    return fuse_search_results(results, limit=limit)
