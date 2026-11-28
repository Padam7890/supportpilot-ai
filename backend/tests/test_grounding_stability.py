"""Phase 3 regression tests: correct grounded answers must not be blocked by notation
or by self-contradictory reviewer output, while real unsupported claims still fail.

Live failures this guards against (2026-11-28):
- "my earbuds broke after 2 days": reviewer marked "I'm sorry to hear that." as
  entailed with no source -> invalid_review -> generic "couldn't verify".
- "के तपाईं पोखरामा डेलिभरी गर्नुहुन्छ?": a correct Nepali reply wrote ७५ for the
  source's $75 -> unsupported_numeric_claim.
"""

import json
from unittest.mock import AsyncMock

import pytest

from app.features.ai.application.claim_grounding import check_grounded_claims
from app.features.ai.application.conversation_response_evidence import (
    EvidenceItem,
    ResponseEvidence,
)
from app.features.ai.application.semantic_claim_verifier import verify_candidate

SHIPPING = "Standard shipping is $4.99 below $75 and free at $75+. Delivery takes 3–7 business days."
_EVIDENCE = ResponseEvidence((EvidenceItem("knowledge", SHIPPING, "doc", 0),), "verified")


def _accepted(answer: str, excerpt: str = SHIPPING) -> bool:
    return check_grounded_claims(answer, [{"excerpt": excerpt}]).accepted


# --- numeric notation is normalized ------------------------------------------


@pytest.mark.parametrize("answer", [
    "७५ डलर वा बढीका अर्डरहरूमा ढुवानी नि:शुल्क हुन्छ [source 1].",
    "डेलिभरी ३–७ व्यापारिक दिन लाग्छ [source 1].",
    "Orders of 75 dollars or more ship free [source 1].",
    "Shipping is $4.99 [source 1].",
])
def test_same_claim_in_other_notation_or_language_is_accepted(answer):
    assert _accepted(answer)


@pytest.mark.parametrize("answer", [
    "डेलिभरी भएको 14 क्यालेन्डर दिनभित्र फिर्ता अनुरोध गर्नुहोस् [source 1].",
    "delivery भएको 14 calendar दिनभित्र request गर्नुपर्छ [source 1].",
    "१४ क्यालेन्डर दिन [source 1].",
])
def test_mixed_script_nepali_units_match_english_source(answer):
    # Live: three Nepali refund-policy replies were blocked on "14".
    assert _accepted(answer, "Request a return within 14 calendar days of delivery.")


@pytest.mark.parametrize("answer", ["14 दिन [source 1].", "14 हप्ता [source 1].", "14 व्यापारिक दिन [source 1]."])
def test_nepali_unit_that_changes_the_claim_is_rejected(answer):
    assert not _accepted(answer, "Request a return within 14 calendar days of delivery.")


def test_trailing_decimal_zeros_are_the_same_amount():
    assert _accepted("The sleeve is $24 [source 1].", "Laptop Sleeve 14-inch | $24.00")
    assert _accepted("The sleeve is $24.00 [source 1].", "Laptop Sleeve 14-inch | $24")


def test_singular_and_plural_units_are_the_same_claim():
    assert _accepted("Warranty lasts 1 year [source 1].", "Warranty: 1 years")


# --- real differences still fail -------------------------------------------------


@pytest.mark.parametrize("answer,missing", [
    ("Free shipping over $80 [source 1].", "$80"),
    ("Delivery takes 7 weeks [source 1].", "7 weeks"),
    ("डेलिभरी ७ दिन लाग्छ [source 1].", "7 days"),  # source says business days
    ("Shipping is 4.99 USD [source 1].", "4.99 usd"),  # currency code is not assumed
    ("Shipping is $4.90 [source 1].", "$4.9"),
])
def test_changed_amounts_units_or_currencies_are_still_rejected(answer, missing):
    result = check_grounded_claims(answer, [{"excerpt": SHIPPING}])
    assert not result.accepted
    assert missing in result.unsupported_numbers


def test_decimal_precision_is_kept():
    assert not _accepted("The fee is 2.5% [source 1].", "The fee is 2.0%.")


# --- inconsistent reviews get one corrective retry ----------------------------------


def _reviews(*payloads):
    return AsyncMock(side_effect=[(json.dumps({"spans": spans}), {}, "test") for spans in payloads])


@pytest.mark.anyio
async def test_apology_marked_entailed_without_source_is_retried_and_accepted():
    model = _reviews(
        [{"index": 1, "verdict": "entailed", "sources": []},
         {"index": 2, "verdict": "entailed", "sources": [1]}],
        [{"index": 1, "verdict": "general", "sources": []},
         {"index": 2, "verdict": "entailed", "sources": [1]}],
    )
    result = await verify_candidate(
        "I'm sorry to hear that. Delivery takes 3–7 business days [source 1].",
        _EVIDENCE, review_model=model,
    )
    assert result.accepted
    assert model.await_count == 2
    correction = model.await_args_list[1].args[0][-1]["content"]
    assert "MUST list the excerpt indices" in correction


@pytest.mark.anyio
@pytest.mark.parametrize("bad_span", [
    {"index": 1, "verdict": "general", "sources": [1]},
    {"index": 1, "verdict": "entailed", "sources": [9]},
])
async def test_other_inconsistent_reviews_are_retried(bad_span):
    model = _reviews([bad_span], [{"index": 1, "verdict": "entailed", "sources": [1]}])
    result = await verify_candidate(
        "Delivery takes 3–7 business days [source 1].", _EVIDENCE, review_model=model,
    )
    assert result.accepted
    assert model.await_count == 2


@pytest.mark.anyio
async def test_two_inconsistent_reviews_still_fail_closed():
    bad = [{"index": 1, "verdict": "entailed", "sources": []}]
    model = _reviews(bad, bad)
    result = await verify_candidate(
        "Delivery takes 3–7 business days [source 1].", _EVIDENCE, review_model=model,
    )
    assert not result.accepted
    assert result.reason == "invalid_review"


@pytest.mark.anyio
async def test_retry_does_not_override_a_real_rejection():
    model = _reviews([{"index": 1, "verdict": "unsupported", "sources": []}])
    result = await verify_candidate(
        "Delivery takes 1 business day [source 1].", _EVIDENCE, review_model=model,
    )
    assert not result.accepted
    assert result.reason == "unsupported_claim"
    assert model.await_count == 1
