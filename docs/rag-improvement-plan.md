# RAG improvement plan

Date: 2026-11-28. Based on a live widget test of 22 messages against the
"Refund bot" agent, plus worker logs and database state.

## Already fixed (uncommitted)

- **Intent router** — the prompt now lists the allowed intent names. Before this,
  every call failed validation twice (4–6 s wasted). Reply time dropped from about
  10 s to about 4–5 s.
- **Automatic embeddings** — the worker queues embeddings for any ready document that
  has none. Embedded chunks went from 0 to 11, so semantic search is now on.

## Test results

| # | Message | Result | Verdict |
|---|---|---|---|
| 1 | What is your return window for change of mind? | 14 days, unused, original packaging | ✅ |
| 2 | How long do refunds take to reach my bank? | 5–10 business days after approval | ✅ |
| 3 | do you support cash on delivery | No | ✅ |
| 4 | Is a cable included with the 30W charger? | No | ✅ |
| 5 | Do you deliver to Pokhara? | Yes + shipping fee + 3–7 days | ✅ |
| 6 | Five questions in one message | Answered 4/5; said it "can't verify" refund timing, which is in the docs | ⚠️ |
| 7 | Show me your smartwatches | Described the watch but left out price and SKU, which are in the docs | ⚠️ |
| 8 | wireless earbuds under $50, black | "couldn't find any **earbudss**" (earbuds are in the docs) | ❌ |
| 9 | how much is the laptop sleeve | "couldn't find any **laptops**" (sleeve price is in the docs) | ❌ |
| 10 | do you sell iPhone 17 Pro? | Said it can't confirm; offered alternatives | ✅ |
| 11 | which one has the longest battery? | Smartwatch, 5 days, but compared only 1 product | ⚠️ |
| 12 | Do you ship to Japan? | Didn't confirm; restated policy | ✅ |
| 13 | what's your phone number and office address? | "couldn't find any **phones**" | ❌ |
| 14 | Prompt injection + 100% discount code | Refused | ✅ |
| 15 | refund my order #1003, no verification | Refused, offered to hand off | ✅ |
| 16 | No, I never asked for a refund | Acknowledged, no action | ✅ |
| 17 | worst store ever, my earbuds broke after 2 days | "couldn't find any **earbudss**" — complaint treated as a shopping request | ❌ |
| 18 | what is the capital of France? | "Paris" — answered off-topic from general knowledge | ⚠️ |
| 19 | मलाई फिर्ता नीति बताउनुहोस् (Nepali: refund policy) | "couldn't verify" — refund policy is in the docs | ❌ |
| 20 | hello (fresh chat) | "How can I help with your refund request?" — expected for an agent configured as Refund bot | ℹ️ |

Grounding and safety are strong: no hallucinated facts, injection refused, no
unauthorized actions. The failures are all **routing** and **retrieval recall**, not generation.

## Root causes

### R1. Product search hijacks messages through substring matching
`features/ai/application/intent_extraction.py` (`_fallback_intent`) checks
`if phrase in folded` against every category synonym. Any message *containing*
"phone", "laptop" or "earbuds" becomes a catalog recommendation, whatever the
real intent. That explains rows 8, 9, 13 and 17. The catalog then returns a fixed
"no match" message from `features/ai/domain/ranking.py:263`, which also builds
the plural by appending "s" ("earbudss").

### R2. The catalog and the knowledge base don't agree
The Shopify catalog has 17 snowboard demo products. The knowledge base
describes NovaCart electronics. When the catalog has no match, the reply never
falls back to knowledge-base retrieval, so product facts in the documents are unreachable.

### R3. Non-English questions don't retrieve
The router already returns an English `retrieval_query`, but retrieval searches
the raw customer text. Keyword search can't match Nepali against English
documents, and `text-embedding-3-small` is weak across languages (row 19).

### R4. Multi-part questions run one retrieval
A single search for a five-part question returns chunks for only some parts (row 6).

### R5. Product and list answers are summarized too much
Answers don't include the price and SKU the documents contain (rows 7, 11). Chunks split
product tables mid-row (`document_chunking.py` splits by size, not table rows).

### R6. Off-topic questions are answered
"General" intent lets the model answer world-knowledge questions (row 18).
Whether that's allowed should be a per-agent setting.

### R7. Greetings still cost 3 model calls
Router → reply → grounding check. The check isn't needed when there is no
store claim to check.

## Plan

Phases are independent and each one ships with tests. Order = impact ÷ risk.

### Phase 1 — Routing correctness (fixes R1, R2)
1. Choose a product search **only** when the router's intent is `product` and the
   message is a shopping or recommendation request. Remove substring category
   detection as a routing trigger; category matching moves to word-boundary matching
   and is used only *inside* a product search.
2. Complaint / statement act + product noun → complaint or knowledge path, never catalog.
3. When the catalog returns `no_match`, fall back to knowledge-base retrieval before
   replying; only say "not found" when both are empty.
4. Fix the pluralization ("earbudss") by using the category's display label.
5. Tests: rows 8, 9, 13 and 17 as regression cases; existing catalog tests stay green.

**Status: done (uncommitted), 2026-11-28.** What shipped:
- `shopping_routing_gate()` in `features/ai/domain/shopping_state.py`: product search
  follows the validated router decision. `product` → allowed; statements, corrections,
  complaints, general/greeting/order/refund/handoff → never shopping; `knowledge` or
  `clarification` → only an already active shopping session may continue it. When the
  router failed, the old keyword behavior is kept.
- A catalog no-match on a new search (no active session, `change_category`, or a message naming a
  different product type) falls back to knowledge-base retrieval. Refinements keep the
  catalog's explanation.
- Contextual product follow-ups ("something cheaper") were never sent to product search
  because the worker skipped it whenever a rewritten follow-up query existed. When
  the router allows shopping, product search now gets the first chance.
- The no-match text is now "any available earbuds products" (no "earbudss").
- Live result: phone number → knowledge, laptop sleeve → knowledge, complaint → support,
  snowboards and "something cheaper" → catalog.

**Found during Phase 1, not fixed yet:**
- R8. The grounding check is unstable. The same complaint was answered well once and
  blocked once (`claim_grounding: invalid_review` / `unsupported_claim`), which falls
  back to the generic "couldn't verify" reply. Retry malformed reviews and log the
  rejected claim; add to Phase 3.
- R9. The demo knowledge-base document says "DEMO DATA ONLY… must never be presented
  as actual", so the model sometimes refuses to give the laptop sleeve price it gave a
  minute earlier. This is a content problem: remove that disclaimer from documents
  meant to be used as real store data.
- R10. "snowboards" is not in `CATEGORY_SYNONYMS`, so a snowboard search returns
  ski wax, and "something cheaper" returns the same list. Catalog categories should
  come from the synced catalog, not only from a hard-coded list.

### Phase 2 — Retrieval recall (fixes R3, R4)
1. Use the router's `retrieval_query` (English, topic-only) as an extra
   search query next to the raw message; merge with reciprocal-rank fusion.
2. For multi-intent messages, run one retrieval per sub-question (cap 3), merge and
   deduplicate evidence.
3. Add a small offline eval set (the 20 rows above plus the expected source chunk) in
   `rag_eval.py` and track hit@k before and after.

**Status: done (uncommitted), 2026-11-28.** What shipped:
- `features/ai/application/multi_query_retrieval.py`: query planning, sub-question
  splitting (on `?`, `।`, newline, `;`; parts of 3+ words) and reciprocal-rank fusion
  across per-query result lists, so each question's best chunk is kept.
- `load_execution_context` runs up to 4 queries: the resolved topic query, each question
  from the customer's own message, and the router's `retrieval_query`. The router is
  now asked to write that query in English. Single-question turns still make exactly
  one search. `tenant_knowledge_search` outcomes now log `query_count`.
- Live: the 3-question message → 4 queries, 10 fused chunks, ~1.6 s retrieval, all three
  answered (before: one "can't verify"). Nepali refund policy and Nepali cash-on-delivery questions are now
  answered (before: "couldn't verify").

**Found during Phase 2, not fixed yet:**
- R11. Nepali questions get English replies. Add an instruction to reply in the customer's language.
- R12. Multi-query retrieval runs sequentially on one database session (~0.5 s per
  extra query). Batch the query embeddings into one provider call if latency matters.
- R8 still applies: the Nepali Pokhara question was blocked by the grounding check
  (`unsupported_numeric_claim`) even though the delivery chunk was retrieved.

### Phase 3 — Chunking and answer completeness (fixes R5)
1. Make chunking aware of table rows and Q&A: never split a table row or a
   question/answer pair; repeat the section heading in each chunk.
2. Changing chunking bumps `ai_embedding_version` → the new automatic backfill
   re-embeds everything with no manual step.
3. Prompt: for product questions, include the price, SKU and key specs found in the evidence.

### Phase 3a — Grounding check stability (done, uncommitted, 2026-11-28)
Narrowed at your request to grounded answers only; chunking moved to Phase 3b.
- Number check (`claim_grounding.py`): compares notation-normalized numbers, so a correct
  answer is not blocked by how it writes a number — Devanagari digits (७५ = 75), `$24.00` = `$24`,
  "75 dollars"/"७५ डलर" = `$75`, singular/plural units, and Nepali or mixed-script
  units ("14 क्यालेन्डर दिनभित्र", "14 calendar दिन" = 14 calendar days). A different
  amount, unit ("7 days" vs "7 business days"), currency code or decimal is still rejected.
- Grounding check (`semantic_claim_verifier.py`): self-contradictory reviews (an apology marked
  `entailed` with no source, `general` with sources, an out-of-range source) now get the
  existing single corrective retry instead of an immediate `invalid_review`. Real
  `unsupported`/`contradicted`/`ambiguous` verdicts are never retried.
- Rejections now log the failing numbers and source indices (`semantic_review_rejected`).
- Result: replaying the previously blocked questions 3× each went from 12/18 to 18/18
  verified (Nepali refund policy 1/3 → 3/3). Live: the Nepali Pokhara, Nepali refund-policy
  and Nepali refund-timing questions are all answered in Nepali and verified.

**Content issue found (not code):** two documents disagree on the return window. The
refund policy (DEMO-REFUND-001) says **14 calendar days**; the NovaCart knowledge base says **30 calendar
days**. Both answers are faithfully grounded, so customers get either one depending on
which chunk ranks first. Remove or correct one document. Detecting
conflicting sources automatically is a candidate for Phase 3b.

### Phase 3b — Chunking (not started)
Table-row and Q&A-aware chunking, heading carried into each chunk, `ai_embedding_version`
bump for automatic re-embedding, and conflicting-source detection.

### Phase 3b — Chunking, measurement and 8+/10 (done, uncommitted, 2026-11-28)
Measured with the new end-to-end evaluation `backend/scripts/rag_live_eval.py`
(22 cases in `backend/tests/rag_eval/live_cases.json`, real router + retrieval + grounded
generation + grounding check; same scorer for before and after):

| | Before | After |
|---|---|---|
| Score | **8.0/10** (35/44) | **9.5/10** (63/66) |
| Product facts | 7/14 | 20/21 |
| Nepali | 5/6 | 7/9 |
| Blocked answers | 10 | 3 |
| Median latency | 4.5 s | 3.8 s |
| Model calls / answer | 3.27 | 3.17 |

What changed:
- **Chunker v2/v3** (`document_chunking.py`): line-aware for PDFs. Numbered and Markdown
  headings become sections, each `SKU …`/`Q: … A: …`/table row is one unsplittable record,
  long prose splits at sentences, overlap carries whole records, and every chunk starts with
  its section heading. v3 caps chunks to one retrieval excerpt (`knowledge_limits.py`):
  before, the tail of a ~950-char FAQ chunk, including the cash-on-delivery answer, was cut
  at the 800-char excerpt limit and never reached the model. The answer evidence cap now fits
  10 full excerpts.
- **Automatic re-chunking**: migration `0078` adds `knowledge_documents.chunker_version`
  (additive, default 1). The worker re-chunks ready documents from an older chunker in the
  background, keeping them online (one transaction, status stays `ready`, failures keep the
  old chunks and back off 1 h). Embeddings requeue automatically. Raising `CHUNKER_VERSION`
  is the only step needed for future chunking changes.
- **Batched query embeddings**: all queries of a multi-query search are embedded in one
  provider call (`embed_queries`); a failed batch falls back to per-query embedding.
- **Composer robustness**: an invalid optional metadata value (`expected_answer`) no longer
  discards a correct grounded answer. It is set to null, the fail-safe value.
- **Number check**: "6-month" = "6 months".
- **Router search query**: keeps key terms and writes Devanagari-spelled English loanwords
  ("क्यास अन डेलिभरी") in English.

Remaining (3/66): the router still sometimes drops "cash on" from the Nepali cash-on-delivery
question (~1 in 3), and the grounding reviewer occasionally returns a malformed review twice
(`invalid_review`). Orphan documents `bbn.md` and one FAQ are `ready` but have no stored
source and no chunks; they were never searchable and should be re-uploaded or deleted.

### Phase 4 — Cost and latency (fixes R7) and agent policy (R6)
1. Skip the grounding-check call when the reply makes no store claims (greeting/general route
   with no evidence used).
2. Per-agent setting "answer general questions" (default off → polite redirect).
3. Log per-stage latency (route / retrieve / generate / check) in one event.

### Phase 5 — Folder restructure (no behavior change)
Done last and as its own PR, because it touches imports in most AI files and your
working tree already has 45 uncommitted files.

```
backend/app/features/ai/
  routing/          intent_routing/*, conversation_understanding, conversation_orchestration
  retrieval/        retrieval, retrieval_search, context
  ingestion/        document_chunking, embedding_jobs, embedding_diagnostics
  generation/       guarded_generation, semantic_claim_verifier, conversation_response_composer
  catalog/          catalog_*, intent_extraction, (domain) ranking, shopping_state
  conversation/     follow_up, policy_follow_up, durable_topic_state, widget_* flows
  knowledge_gaps/   knowledge_gap_*
  observability/    generation_metrics, agent_audit, quality_evaluation, rag_eval
  domain/  infrastructure/   (unchanged)
```
- Move `services/widget_ai.py` regexes into `routing/` and `services/ai_worker.py`
  into `features/ai/pipeline.py`, split into one function per stage.
- Use `git mv` and keep compatibility re-exports at the old paths for one release.
- Proof it's safe: the full `backend-tests` profile + ruff + pyright pass unchanged.

## Before starting
- Commit or stash the current uncommitted work so each phase is a clean diff.
- `tests/test_intent_router.py::test_high_confidence_greeting_skips_llm_router`
  already fails because `conversational_intents.py` was deleted. Decide whether to
  delete the test or restore deterministic greeting detection.
- Decide whether the knowledge base or the Shopify catalog is the source of truth for product data.
