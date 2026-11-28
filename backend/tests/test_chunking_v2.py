"""Chunker v2, batched query embeddings and background re-chunk scheduling.

The PDF fixture mirrors how pypdf extracted the live NovaCart document: no blank
lines, numbered section headings, product rows wrapped across lines. Chunker v1 cut it
into fixed windows mid-row ("...Warranty: 6" | "months. SKU NC-104 ..."), so the
"6 months" charger warranty and the $39.99 earbuds price were never in one chunk.
"""

from uuid import uuid4

import pytest

from app.features.ai.application import retrieval_search
from app.features.ai.application.document_chunking import (
    CHUNKER_VERSION,
    estimate_tokens,
    make_chunks,
    split_blocks,
)
from app.workers.application import dispatcher as dispatcher_module
from app.workers.application.dispatcher import (
    RECHUNK_FAILURE_RETRY,
    RECHUNK_INTERVAL,
    WorkerDispatcher,
)
from app.workers.handlers.ingestion import RechunkSummary

PDF_TEXT = """--- Page 1 ---
Customer Support & Order Knowledge Base
DEMO DATA ONLY | Store: NovaCart | Version: 1.0 | Updated: 31 October 2026
1. Store Overview
Store name: NovaCart. Currency: USD. Customer support email:
support@novacart.example. Support hours: Monday-Friday, 9:00 AM-6:00 PM.
2. Product Catalog
SKU NC-101 | Wireless Earbuds | $39.99 | Black or White | Bluetooth 5.3 | Battery: up to 6 hours per charge, 24 hours
with case | Warranty: 12 months.
SKU NC-102 | Smartwatch Lite | $69.00 | Black or Silver | Heart rate monitoring, step tracking, notifications | Battery: up
to 5 days | Warranty: 12 months.
SKU NC-103 | USB-C Fast Charger 30W | $19.50 | White | USB-C Power Delivery | Cable not included | Warranty: 6
months.
SKU NC-104 | Laptop Sleeve 14-inch | $24.00 | Gray or Navy | Water-resistant exterior, padded lining | Warranty: 3
months.
3. Shipping & Delivery
Standard shipping: $4.99 for orders below $75; free for orders of $75 or more. Typical delivery: 3-7 business days.
10. FAQ - Suggested Answers
Q: Do you offer free shipping? A: Yes. Standard shipping is free for orders of $75 or more.
Q: Is the charger cable included with NC-103?
A: No, the 30W USB-C charger does not include a cable.
"""


def _chunks(**kwargs):
    return make_chunks(PDF_TEXT, max_tokens=kwargs.get("max_tokens", 120), overlap_tokens=16)


def _chunk_containing(text: str) -> str:
    matches = [body for body, _, _ in _chunks() if text in body]
    assert matches, f"no chunk contains {text!r}"
    return matches[0]


# --- structure ---------------------------------------------------------------------


def test_numbered_headings_become_sections_and_wrapped_colon_lines_do_not():
    sections = {segment.section_label for segment in split_blocks(PDF_TEXT)}
    assert {"1. Store Overview", "2. Product Catalog", "3. Shipping & Delivery",
            "10. FAQ - Suggested Answers"} <= sections
    assert not any(label and "support email" in label for label in sections)


def test_each_product_row_is_one_segment_including_its_wrapped_line():
    rows = [s.text for s in split_blocks(PDF_TEXT) if s.text.startswith("SKU ")]
    assert len(rows) == 4
    charger = next(row for row in rows if "NC-103" in row)
    assert charger.endswith("Warranty: 6 months.")


@pytest.mark.parametrize("fact", [
    "SKU NC-103 | USB-C Fast Charger 30W | $19.50 | White | USB-C Power Delivery | Cable not included | Warranty: 6 months.",
    "SKU NC-101 | Wireless Earbuds | $39.99",
    "SKU NC-104 | Laptop Sleeve 14-inch | $24.00",
])
def test_complete_product_facts_stay_in_one_chunk(fact):
    assert fact in _chunk_containing(fact[:20])


def test_question_and_its_answer_stay_together():
    body = _chunk_containing("Is the charger cable included")
    assert "does not include a cable" in body


def test_chunks_carry_their_section_heading():
    assert _chunk_containing("SKU NC-101").startswith("2. Product Catalog\n")
    assert _chunk_containing("Standard shipping").startswith("3. Shipping & Delivery\n")


def test_no_chunk_starts_mid_record():
    for body, _, _ in _chunks():
        first_line = body.split("\n")[-1] if body.split("\n")[0].endswith(("Catalog", "Delivery")) else body
        assert not first_line.startswith(("months.", "with case", "to 5 days"))


@pytest.mark.parametrize("max_tokens", [60, 120, 300])
def test_every_chunk_respects_the_budget_including_heading(max_tokens):
    for body, _, _ in make_chunks(PDF_TEXT, max_tokens=max_tokens, overlap_tokens=16):
        assert estimate_tokens(body) <= max_tokens + 1


def test_long_prose_splits_at_sentences_not_mid_word():
    sentence = "Delivery estimates are not guarantees and depend on the courier network. "
    text = "Shipping Policy:\n\n" + sentence * 30
    for body, section, _ in make_chunks(text, max_tokens=80, overlap_tokens=0):
        assert section == "Shipping Policy"
        assert body.rstrip().endswith(".")


def test_markdown_faq_heading_is_kept_with_its_answer():
    chunks = make_chunks("# Do you deliver your order to Pokhara?\n\nYes We deliver to the pokhara and all nepal")
    assert chunks == [(
        "Do you deliver your order to Pokhara?\nYes We deliver to the pokhara and all nepal",
        "Do you deliver your order to Pokhara?",
        None,
    )]


def test_chunker_version_is_current():
    assert CHUNKER_VERSION == 3


def test_default_chunks_always_fit_in_one_retrieval_excerpt(monkeypatch):
    # Live failure: a 950-character FAQ chunk lost its cash-on-delivery answer because
    # excerpts are cut at 800 characters. A larger configured budget is capped.
    from app.core.config import settings
    from app.features.ai.domain.knowledge_limits import KNOWLEDGE_EXCERPT_MAX_CHARS

    monkeypatch.setattr(settings, "ai_ingestion_chunk_tokens", 300)
    faq = "10. FAQ\n" + "\n".join(
        f"Q: Question number {i} about delivery? A: Answer {i} with some policy detail here." for i in range(40)
    )
    for body, _, _ in make_chunks(PDF_TEXT + faq):
        assert len(" ".join(body.split())) <= KNOWLEDGE_EXCERPT_MAX_CHARS


# --- batched query embeddings -----------------------------------------------------------


@pytest.mark.anyio
async def test_queries_are_embedded_in_one_provider_call(monkeypatch):
    calls: list[list[str]] = []

    async def fake_embed(texts):
        calls.append(texts)
        return [type("V", (), {"values": [float(i)]})() for i, _ in enumerate(texts)]

    monkeypatch.setattr(retrieval_search, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_search, "is_embedding_provider_configured", lambda: True)
    vectors = await retrieval_search.embed_queries(["refund policy", "मलाई फिर्ता नीति", "refund policy"])
    assert calls == [["refund policy", "मलाई फिर्ता नीति"]]
    assert vectors == {"refund policy": [0.0], "मलाई फिर्ता नीति": [1.0]}


@pytest.mark.anyio
async def test_batch_failure_falls_back_to_per_query_embedding(monkeypatch):
    async def failing_embed(texts):
        raise retrieval_search.EmbeddingProviderError("embedding_provider_timeout", retryable=True)

    monkeypatch.setattr(retrieval_search, "embed_texts", failing_embed)
    monkeypatch.setattr(retrieval_search, "is_embedding_provider_configured", lambda: True)
    assert await retrieval_search.embed_queries(["refund policy", "shipping time"]) == {}


@pytest.mark.anyio
async def test_single_or_unconfigured_queries_are_not_batched(monkeypatch):
    async def unexpected(texts):
        raise AssertionError("must not embed")

    monkeypatch.setattr(retrieval_search, "embed_texts", unexpected)
    monkeypatch.setattr(retrieval_search, "is_embedding_provider_configured", lambda: True)
    assert await retrieval_search.embed_queries(["refund policy"]) == {}
    monkeypatch.setattr(retrieval_search, "is_embedding_provider_configured", lambda: False)
    assert await retrieval_search.embed_queries(["refund policy", "shipping"]) == {}


# --- background re-chunk scheduling ------------------------------------------------------


class _NoopRepository:
    async def approved_organizations(self, cursor=None):
        return []


def _dispatcher(monkeypatch, summary_or_error):
    calls: list[tuple[object, int]] = []

    async def fake_rechunk(organization_id, *, limit):
        calls.append((organization_id, limit))
        if isinstance(summary_or_error, Exception):
            raise summary_or_error
        return summary_or_error

    monkeypatch.setattr(dispatcher_module, "rechunk_outdated_documents", fake_rechunk)
    monkeypatch.setattr(dispatcher_module.time, "monotonic", lambda: 100.0)
    return WorkerDispatcher(handlers=[object()], repository=_NoopRepository()), calls  # type: ignore[list-item]


@pytest.mark.anyio
async def test_rechunk_runs_once_per_tenant_then_waits(monkeypatch):
    dispatcher, calls = _dispatcher(monkeypatch, RechunkSummary(rechunked=2))
    org = uuid4()
    await dispatcher._rechunk_outdated_if_due([org])
    await dispatcher._rechunk_outdated_if_due([org])
    assert len(calls) == 1
    assert dispatcher._next_rechunk_due[org] == 100.0 + RECHUNK_INTERVAL.total_seconds()


@pytest.mark.anyio
async def test_rechunk_continues_immediately_while_documents_remain(monkeypatch):
    dispatcher, _ = _dispatcher(monkeypatch, RechunkSummary(rechunked=5, remaining=True))
    org = uuid4()
    await dispatcher._rechunk_outdated_if_due([org])
    assert dispatcher._next_rechunk_due[org] == 100.0


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", [RechunkSummary(failed=1), RuntimeError("db down")])
async def test_rechunk_failures_back_off_instead_of_retrying_every_pass(monkeypatch, outcome):
    dispatcher, _ = _dispatcher(monkeypatch, outcome)
    org = uuid4()
    await dispatcher._rechunk_outdated_if_due([org])
    assert dispatcher._next_rechunk_due[org] == 100.0 + RECHUNK_FAILURE_RETRY.total_seconds()
