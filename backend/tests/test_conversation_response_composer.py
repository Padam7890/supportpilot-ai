import json
from unittest.mock import AsyncMock, patch

import pytest

from app.features.ai.application.conversation_agent_contracts import AgentInput
from app.features.ai.application.conversation_response_composer import (
    build_answer_messages,
    compose_natural_answer,
)
from app.features.ai.application.conversation_response_evidence import ResponseEvidence


def test_composer_marks_missing_store_evidence() -> None:
    messages = build_answer_messages(
        AgentInput(message="Do you have Samsung phones?", channel="widget"),
        ResponseEvidence(),
    )
    assert "(none for this message)" in messages[-1]["content"]
    assert "Never claim a store product" in messages[0]["content"]


def test_composer_keeps_internal_mechanics_out_of_small_talk() -> None:
    # Regression: "what are you doing?" was answered with "I can't verify any
    # store-specific details because there are no verified store facts in the evidence".
    messages = build_answer_messages(AgentInput(message="what are you doing?", channel="widget"), ResponseEvidence())
    system, prompt = messages[0]["content"], messages[-1]["content"]
    assert "add no verification disclaimer" in system
    assert "Never mention evidence, sources" in system
    assert "verified store facts" not in prompt


@pytest.mark.asyncio
async def test_composer_uses_configured_gateway() -> None:
    with patch(
        "app.features.ai.application.conversation_response_composer.generate_completion",
        new_callable=AsyncMock,
        return_value=("How can I help?", {"prompt_tokens": 12}, "test-model"),
    ) as generate:
        result = await compose_natural_answer(
            AgentInput(message="Hello", channel="widget"),
            ResponseEvidence(),
        )
    assert result.text == "How can I help?"
    generate.assert_awaited_once()



@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "expected"), [
    ('{"text":"When did the parcel reach you?","expected_answer":"delivery_date"}', "delivery_date"),
    ('What was the delivery date?', None),
])
async def test_composer_records_answer_type_only_from_the_envelope(payload, expected) -> None:
    with patch(
        "app.features.ai.application.conversation_response_composer.generate_completion",
        new_callable=AsyncMock,
        return_value=(payload, {}, "test-model"),
    ):
        result = await compose_natural_answer(
            AgentInput(message="My parcel was damaged", channel="widget"), ResponseEvidence(),
        )
    assert result.expected_answer == expected


@pytest.mark.asyncio
async def test_composer_rejects_model_attempt_to_attach_verification() -> None:
    from app.features.ai.infrastructure.llm_gateway import AIProviderError

    with (
        patch(
            "app.features.ai.application.conversation_response_composer.generate_completion",
            new_callable=AsyncMock,
            return_value=(
                '{"text":"Your refund was approved","expected_answer":null,"verification_status":"verified"}',
                {}, "test-model",
            ),
        ),
        pytest.raises(AIProviderError, match="Invalid answer envelope"),
    ):
        await compose_natural_answer(
            AgentInput(message="Can I get a refund?", channel="widget"), ResponseEvidence(),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("field,bad_value", [
    ("expected_answer", "contextual for any other follow-up question"),
    ("answer_resolution", "mostly answered"),
])
async def test_invalid_optional_metadata_is_dropped_not_the_whole_answer(field, bad_value) -> None:
    # Live failure (2026-11-28): a correct grounded answer was discarded because the
    # model copied prompt prose into expected_answer.
    payload = {"text": "Returns are accepted within 14 days [source 1].", "expected_answer": None,
               "answer_resolution": "answered", field: bad_value}
    with patch(
        "app.features.ai.application.conversation_response_composer.generate_completion",
        new_callable=AsyncMock, return_value=(json.dumps(payload), {}, "test-model"),
    ):
        composed = await compose_natural_answer(
            AgentInput(message="What is your return window?", channel="widget"), ResponseEvidence(),
        )
    assert composed.text == payload["text"]
    assert getattr(composed, field) is None


@pytest.mark.asyncio
async def test_invalid_answer_text_still_fails_the_envelope() -> None:
    from app.features.ai.infrastructure.llm_gateway import AIProviderError

    with (
        patch(
            "app.features.ai.application.conversation_response_composer.generate_completion",
            new_callable=AsyncMock,
            return_value=('{"text":"","expected_answer":"contextual extra prose"}', {}, "test-model"),
        ),
        pytest.raises(AIProviderError, match="Invalid answer envelope"),
    ):
        await compose_natural_answer(
            AgentInput(message="Hi", channel="widget"), ResponseEvidence(),
        )
