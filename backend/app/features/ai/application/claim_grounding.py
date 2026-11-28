"""Conservative claim-level checks for knowledge-grounded support responses.

This module never treats retrieval overlap as semantic entailment. It is an
additional safety gate for citations and numeric claims, not an LLM judge.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

CITATION_PATTERN = re.compile(r"\[(?:source|doc)\s*:?\s*(\d+)\]", re.IGNORECASE)

# Localized unit words, mapped to the English unit a source excerpt would use. A reply
# in Nepali must be able to state "७ व्यापारिक दिन" or a mixed "14 calendar दिनभित्र"
# for a source's "7 business days" / "14 calendar days", while "7 days" and
# "7 weeks" (or "days" and "business days") stay different claims.
_LOCAL_QUALIFIERS: dict[str, str] = {
    "क्यालेन्डर": "calendar",
    "व्यापारिक": "business",
    "कार्य": "business",
    "calendar": "calendar",
    "business": "business",
}
_LOCAL_BASE_UNITS: dict[str, str] = {
    "दिन": "days",
    "हप्ता": "weeks",
    "महिना": "months",
    "वर्ष": "years",
    "घण्टा": "hours",
    "घन्टा": "hours",
}
# Generic dollar wording is the same claim as a "$" amount. ISO codes (usd, cad, ...)
# stay distinct units so a reply cannot silently change the currency.
_DOLLAR_WORDS = ("dollars", "dollar", "डलर")
_ENGLISH_UNITS = (
    r"(?:calendar |business )?days?|hours?|weeks?|months?|years?|usd|eur|gbp|cad|aud|npr|inr|"
    r"mm|cm|kg|mg|km|ml|gb|tb|mah|hz"
)


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


# Nepali words take glued postpositions ("दिनभित्र" = within days), so no trailing
# word boundary is required after a Nepali unit.
_LOCAL_UNIT_PATTERN = (
    r"(?:(?:" + _alternation(_LOCAL_QUALIFIERS) + r")\s*)?(?:" + _alternation(_LOCAL_BASE_UNITS) + r")"
    r"|डलर"
)
_NUMBER = re.compile(
    r"(?<!\w)(?P<currency>[$€£₹]\s*)?(?P<amount>\d+(?:,\d{3})*(?:\.\d+)?)"
    # "6-month" and "7-day" are the same claims as "6 months" and "7 days".
    r"(?P<unit>\s*%|\s*(?:" + _LOCAL_UNIT_PATTERN + r")|(?:\s*|-)(?:" + _ENGLISH_UNITS + r"|dollars?)\b)?",
    re.IGNORECASE,
)
_THOUSANDS_SEPARATOR = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_SINGULAR_UNITS = {"day": "days", "hour": "hours", "week": "weeks", "month": "months", "year": "years"}


def _ascii_digits(value: str) -> str:
    """Map any Unicode decimal digit (for example Devanagari ७५) to ASCII (75)."""
    return "".join(str(unicodedata.digit(char)) if char.isdecimal() else char for char in value)


def _english_unit(unit: str) -> str:
    """Translate a matched unit to canonical English: "क्यालेन्डर दिन" -> "calendar days"."""
    for local, english in _LOCAL_BASE_UNITS.items():
        if unit.endswith(local):
            qualifier = unit[: -len(local)].strip()
            unit = " ".join(filter(None, (_LOCAL_QUALIFIERS.get(qualifier, qualifier), english)))
            break
    words = unit.split(" ")
    words[-1] = _SINGULAR_UNITS.get(words[-1], words[-1])
    return " ".join(words)


def _canonical_number(match: re.Match[str]) -> str:
    amount = _THOUSANDS_SEPARATOR.sub("", _ascii_digits(match.group("amount")))
    if "." in amount:
        # 24.00 and 24 are the same amount; 2.5 and 2.0 are not.
        amount = amount.rstrip("0").rstrip(".")
    currency = (match.group("currency") or "").strip()
    unit = " ".join((match.group("unit") or "").casefold().lstrip("-").split())
    if unit in _DOLLAR_WORDS:
        currency, unit = currency or "$", ""
    unit = _english_unit(unit)
    if unit == "%":
        return f"{currency}{amount}%"
    return f"{currency}{amount}" + (f" {unit}" if unit else "")


@dataclass(frozen=True)
class ClaimCheck:
    accepted: bool
    reason: str
    cited_source_indices: tuple[int, ...] = ()
    unsupported_numbers: tuple[str, ...] = ()


def check_grounded_claims(
    response: str,
    sources: Sequence[Mapping[str, object]],
    *,
    require_citations: bool = True,
) -> ClaimCheck:
    """Check cited source indices and exact numeric claims against cited excerpts.

    Indexing is one-based. Missing/invalid citations fail closed. Numeric
    matches are conservative lexical checks, not proof of policy correctness.
    """
    if not response.strip():
        return ClaimCheck(False, "empty_answer")
    cited = tuple(sorted({int(value) for value in CITATION_PATTERN.findall(response)}))
    if not sources:
        return ClaimCheck(False, "no_sources", cited)
    if require_citations and not cited:
        return ClaimCheck(False, "missing_citations")
    if any(index < 1 or index > len(sources) for index in cited):
        return ClaimCheck(False, "invalid_citation_index", cited)
    evidence = " ".join(
        str(sources[index - 1].get("excerpt", ""))
        for index in cited
    ) if cited else " ".join(str(source.get("excerpt", "")) for source in sources)
    if not evidence.strip():
        return ClaimCheck(False, "empty_evidence", cited)
    answer_without_citations = CITATION_PATTERN.sub("", response)
    # Preserve units: 7 days and 7 weeks are not interchangeable. Normalize only
    # notation: 1,000 = 1000, $24.00 = $24, ७५ = 75, "75 dollars" = $75.
    def numeric_claims(value: str) -> set[str]:
        return {_canonical_number(match) for match in _NUMBER.finditer(value)}

    numbers = numeric_claims(answer_without_citations)
    source_numbers = numeric_claims(evidence)
    missing = tuple(sorted(numbers - source_numbers))
    if missing:
        return ClaimCheck(False, "unsupported_numeric_claim", cited, missing)
    return ClaimCheck(True, "lexical_checks_passed", cited)
