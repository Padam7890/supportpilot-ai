"""Phase 2 tests: multi-query planning, sub-question splitting and rank fusion.

Live failures this guards against:
- "मलाई फिर्ता नीति बताउनुहोस्" (Nepali: tell me the refund policy) retrieved nothing
  from English documents because only the raw text was searched.
- A five-question message answered four and said it "can't verify" refund timing,
  which was in the documents, because one search spent its top-k on other questions.
"""

from uuid import uuid4

import pytest

from app.features.ai.application.multi_query_retrieval import (
    BASE_RESULT_LIMIT,
    MAX_FUSED_RESULTS,
    MAX_RETRIEVAL_QUERIES,
    fuse_search_results,
    fused_result_limit,
    plan_retrieval_queries,
    search_with_queries,
    split_sub_questions,
)
from app.features.ai.application.retrieval_search import KnowledgeMatch, KnowledgeSearchResult

DOC = uuid4()


def match(chunk: int, text: str = "evidence") -> KnowledgeMatch:
    return KnowledgeMatch(
        document_id=DOC, document_name="Policy", knowledge_base_name="KB", chunk_index=chunk,
        excerpt=f"{text} {chunk}", match_basis="hybrid", rrf_score=0.0,
        semantic_similarity=None, keyword_rank=None, semantic_rank=None,
    )


def result(*chunks: int, outcome: str = "ok", method: str = "hybrid", latency: int = 10) -> KnowledgeSearchResult:
    return KnowledgeSearchResult(
        active_assigned_base_count=1, ready_document_count=6, terms_available=True,
        matches=[match(chunk) for chunk in chunks], retrieval_method=method,
        retrieval_latency_ms=latency, embedding_status="ready", embedding_coverage=1.0,
        retrieval_outcome=outcome if chunks or outcome != "ok" else "no_matches",
        keyword_candidate_count=len(chunks), semantic_candidate_count=len(chunks),
    )


# --- sub-question splitting ------------------------------------------------


def test_splits_message_with_several_questions():
    message = (
        "What is your return window for change of mind? How long do refunds take to reach "
        "my bank? do you support cash on delivery"
    )
    assert split_sub_questions(message) == [
        "What is your return window for change of mind?",
        "How long do refunds take to reach my bank?",
        "do you support cash on delivery",
    ]


def test_single_question_is_not_split():
    assert split_sub_questions("Do you deliver to Pokhara?") == []
    assert split_sub_questions("Is a cable included, and is it fast charging?") == []


def test_fragments_shorter_than_three_words_are_not_questions():
    assert split_sub_questions("Hello? Do you deliver to Pokhara?") == []


def test_newlines_semicolons_and_devanagari_danda_are_boundaries():
    assert len(split_sub_questions("refund policy for earbuds\nshipping time to Kathmandu")) == 2
    assert len(split_sub_questions("refund policy for earbuds; shipping time to Kathmandu")) == 2
    assert len(split_sub_questions("फिर्ता नीति के हो। डेलिभरी कति दिन लाग्छ")) == 2


# --- query planning ----------------------------------------------------------


def test_router_english_query_is_added_after_raw_text():
    queries = plan_retrieval_queries("मलाई फिर्ता नीति बताउनुहोस्", ["refund policy"])
    assert queries == ["मलाई फिर्ता नीति बताउनुहोस्", "refund policy"]


def test_duplicate_and_empty_queries_are_dropped():
    assert plan_retrieval_queries("Refund policy", ["  refund   POLICY ", None, "", "   "]) == ["Refund policy"]


def test_query_count_is_capped():
    queries = plan_retrieval_queries("q0 text", [f"q{i} text" for i in range(1, 10)])
    assert len(queries) == MAX_RETRIEVAL_QUERIES
    assert queries[0] == "q0 text"


def test_queries_are_truncated():
    assert len(plan_retrieval_queries("x" * 5000)[0]) == 2000


# --- fusion -------------------------------------------------------------------


def test_single_result_is_returned_unchanged():
    only = result(1, 2)
    assert fuse_search_results([only], limit=6) is only


def test_every_query_top_hit_is_kept_before_any_second_hit():
    # Query A dominates with many hits; query B's single best hit must still survive.
    fused = fuse_search_results([result(1, 2, 3, 4, 5, 6), result(9)], limit=6)
    chunks = [m.chunk_index for m in fused.matches]
    assert chunks[:2] in ([1, 9], [9, 1])
    assert 9 in chunks


def test_chunks_found_by_several_queries_rank_first_and_are_deduplicated():
    fused = fuse_search_results([result(1, 2), result(2, 3)], limit=6)
    chunks = [m.chunk_index for m in fused.matches]
    assert chunks[0] == 2
    assert sorted(chunks) == [1, 2, 3]
    assert fused.matches[0].rrf_score > fused.matches[1].rrf_score


def test_fusion_respects_limit_and_aggregates_diagnostics():
    fused = fuse_search_results(
        [result(1, 2, 3, latency=5), result(4, 5, 6, method="keyword", latency=7)], limit=4,
    )
    assert len(fused.matches) == 4
    assert fused.retrieval_latency_ms == 12
    assert fused.retrieval_method == "hybrid+keyword"
    assert fused.keyword_candidate_count == 6
    assert fused.retrieval_outcome == "ok"


def test_outcome_without_matches_prefers_a_non_error_reason():
    fused = fuse_search_results(
        [result(outcome="retrieval_error"), result(outcome="no_matches")], limit=6,
    )
    assert fused.matches == []
    assert fused.retrieval_outcome == "no_matches"


def test_outcome_is_error_only_when_every_query_failed():
    fused = fuse_search_results(
        [result(outcome="retrieval_error"), result(outcome="retrieval_error")], limit=6,
    )
    assert fused.retrieval_outcome == "retrieval_error"


def test_one_failed_query_does_not_hide_evidence_from_another():
    fused = fuse_search_results([result(outcome="retrieval_error"), result(7)], limit=6)
    assert [m.chunk_index for m in fused.matches] == [7]
    assert fused.retrieval_outcome == "ok"


def test_fusion_requires_results():
    with pytest.raises(ValueError):
        fuse_search_results([], limit=6)


def test_result_limit_grows_with_queries_but_is_capped():
    assert fused_result_limit(1) == BASE_RESULT_LIMIT
    assert fused_result_limit(2) == BASE_RESULT_LIMIT + 2
    assert fused_result_limit(50) == MAX_FUSED_RESULTS


# --- orchestration ------------------------------------------------------------


@pytest.mark.anyio
async def test_single_query_makes_exactly_one_search():
    calls: list[tuple[str, int]] = []

    async def search_one(query: str, limit: int) -> KnowledgeSearchResult:
        calls.append((query, limit))
        return result(1)

    fused = await search_with_queries(["refund policy"], search_one)
    assert calls == [("refund policy", BASE_RESULT_LIMIT)]
    assert [m.chunk_index for m in fused.matches] == [1]


@pytest.mark.anyio
async def test_each_query_is_searched_once_and_fused():
    responses = {"नीति": result(), "refund policy": result(3, 4)}
    calls: list[str] = []

    async def search_one(query: str, limit: int) -> KnowledgeSearchResult:
        calls.append(query)
        return responses[query]

    fused = await search_with_queries(["नीति", "refund policy"], search_one)
    assert calls == ["नीति", "refund policy"]
    assert [m.chunk_index for m in fused.matches] == [3, 4]


@pytest.mark.anyio
async def test_search_requires_a_query():
    async def search_one(query: str, limit: int) -> KnowledgeSearchResult:
        raise AssertionError("unreachable")

    with pytest.raises(ValueError):
        await search_with_queries([], search_one)
