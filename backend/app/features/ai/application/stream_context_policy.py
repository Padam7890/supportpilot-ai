"""Privacy boundaries for provisional AI streaming context.

This module is deliberately pure: it cannot fetch data or authorize streaming.
Passing this filter is not permission to publish model tokens; downstream
source authorization and claim validation remain mandatory.
"""

from app.features.ai.application.retrieval import is_contextual_follow_up


def can_stream_transcript(transcript: list[dict[str, str]]) -> bool:
    """Exclude prior staff replies and assistant turns that may contain order facts."""
    # Model-generated assistant text is never treated as safe merely because
    # the preceding customer turn looked like a hard-coded social phrase.
    return not transcript


def stream_conversation_context(
    question: str, transcript: list[dict[str, str]],
) -> list[dict[str, str]] | None:
    if can_stream_transcript(transcript):
        return transcript
    if is_contextual_follow_up(question):
        # A reference can depend on an earlier reply with private order data.
        return None
    # Standalone turns already have the current question and authorized sources.
    # Do not send historical assistant or staff content to a provisional reply.
    return []


