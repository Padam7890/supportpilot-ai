"""Keep the storefront assistant on store topics.

Questions about the outside world (office holders, news, politics, scores, weather)
were answered from the model's training data, which is stale and has no source. A
support bot must not present that as fact under the merchant's name, so these turns
get a fixed, polite decline without any model call. Creative and homework requests
are declined the same way. Anything that mentions the store, its products, orders
or policies is never treated as off-topic.
"""

from __future__ import annotations

import re

OFF_TOPIC_REPLY = (
    "I can only help with questions about this store, like products, orders, "
    "shipping and returns. Is there something I can help you with there?"
)

_WORLD_KNOWLEDGE = re.compile(
    r"\b(?:"
    r"prime\s*min\w*|pradhan\s*mantri|president|chancellor|governor|mayor|king|queen|"
    r"(?:foreign|finance|home|chief)\s+minister|parliament|government|election|"
    r"politic(?:s|al|ian)?|political\s+party|"
    r"news|headlines?|current\s+events?|war\b|"
    r"stock\s+market|share\s+price|exchange\s+rate|bitcoin|crypto(?:currency)?|"
    r"who\s+won|world\s+cup|olympics?|ipl|match\s+(?:score|result)|live\s+score|"
    r"what(?:'s|\s+is)\s+the\s+weather|weather\s+(?:today|tomorrow|forecast|in)|"
    r"capital\s+(?:city\s+)?of|population\s+of|"
    r"celebrit(?:y|ies)|"
    r"tell\s+me\s+a\s+joke|make\s+me\s+laugh|meaning\s+of\s+life|"
    r"write\s+(?:me\s+)?(?:a|an)\s+(?:poem|story|essay|song|letter|code)|"
    r"(?:solve|do)\s+(?:my\s+)?homework"
    r")",
    re.IGNORECASE,
)

# Nepali equivalents: prime minister, president, minister, election, news, government.
_WORLD_KNOWLEDGE_NE = re.compile(r"प्रधानमन्त्री|राष्ट्रपति|मन्त्री|चुनाव|निर्वाचन|समाचार|सरकार")

# Mentions of the store or commerce keep a message on-topic, e.g. "does the
# president edition ship to Pokhara" or "news about my order".
_STORE_ANCHOR = re.compile(
    r"\b(?:your|you\s+guys|this|the)\s+(?:store|shop|website|site|brand|company)\b|"
    r"\b(?:order|orders|product|products|item|items|price|stock|shipping|delivery|deliver|"
    r"return|returns|refund|refunds|exchange\s+policy|warranty|discount|coupon|cart|checkout|"
    r"size|colou?r|sku|edition)\b",
    re.IGNORECASE,
)


def is_off_topic_request(message: str) -> bool:
    text = " ".join(message.split())
    if not text or _STORE_ANCHOR.search(text):
        return False
    return bool(_WORLD_KNOWLEDGE.search(text) or _WORLD_KNOWLEDGE_NE.search(text))
