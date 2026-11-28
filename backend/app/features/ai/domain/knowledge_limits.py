"""Size limits shared by knowledge chunking, retrieval and answer composition.

A chunk must fit inside one retrieval excerpt: if it does not, the tail of the chunk
(for example the last Q&A pairs of an FAQ section) never reaches the answer model,
even though retrieval "found" the chunk.
"""

KNOWLEDGE_EXCERPT_MAX_CHARS = 800
# estimate_tokens() counts four characters per token.
MAX_CHUNK_TOKENS = KNOWLEDGE_EXCERPT_MAX_CHARS // 4
# Room for the largest fused result set (MAX_FUSED_RESULTS = 10) of full excerpts
# plus their "[source n] knowledge:" labels.
ANSWER_EVIDENCE_MAX_CHARS = 10 * (KNOWLEDGE_EXCERPT_MAX_CHARS + 40)
