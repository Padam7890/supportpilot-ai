"""Structure-aware, token-bounded knowledge document chunking.

Version 2 (CHUNKER_VERSION) reads documents line by line, because PDF extraction
rarely produces blank lines: a whole catalog arrived as one block and was cut into
fixed windows mid-row ("...Warranty: 6" | "months. SKU NC-104 ..."), so no chunk held a
complete product fact. Now:

- numbered ("2. Product Catalog") and Markdown headings start a section;
- each record ("SKU ...", "Q: ...", or a pipe-separated table row) is its own segment,
  with wrapped continuation lines joined to it, and is never split across chunks;
- oversized prose is split at sentence boundaries before falling back to word windows;
- overlap carries whole segments, never a partial record;
- each chunk is prefixed with its section heading so retrieval and the answer model
  see the context of a row or answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.config import settings
from app.features.ai.domain.knowledge_limits import MAX_CHUNK_TOKENS

# Bump when chunk boundaries change; ready documents chunked by an older version are
# re-chunked automatically in the background (see rechunk_outdated_documents).
CHUNKER_VERSION = 3  # v3: chunks capped to one retrieval excerpt (MAX_CHUNK_TOKENS)

_HEADING = re.compile(
    r"^(?:#{1,6}\s+.+|.+[:：]\s*$|[A-Z][A-Za-z0-9 \-/]{2,60}:$)",
    re.MULTILINE,
)
# "2. Product Catalog", "10) Warranty": short, numbered, not a sentence.
_NUMBERED_HEADING = re.compile(r"^\d{1,2}[.)]\s+\S.{1,70}$")
_RECORD_START = re.compile(r"^(?:SKU\b|Q\s*[:.]|Question\s*:|FAQ\s*:)", re.IGNORECASE)
_ANSWER_LINE = re.compile(r"^(?:A\s*[:.]|Answer\s*:)", re.IGNORECASE)
_PAGE_MARKER = re.compile(r"^---\s*Page\s+(\d+)\s*---\s*(.*)$", re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?।])\s+")
_MAX_HEADING_TOKENS = 24


@dataclass(frozen=True)
class TextSegment:
    text: str
    section_label: str | None = None
    page_number: int | None = None


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _is_heading(line: str) -> bool:
    if len(line) >= 120:
        return False
    if _NUMBERED_HEADING.match(line) and not line.endswith((".", "?", "!")):
        return True
    if line.startswith("#"):
        return True
    # "Returns Policy:" is a heading; a wrapped sentence that happens to end with a
    # colon ("... Customer support email:") is not.
    return (
        bool(_HEADING.match(line)) and len(line) <= 60 and len(line.split()) <= 8
        and ". " not in line
    )


def _is_record_start(line: str) -> bool:
    return bool(_RECORD_START.match(line)) or line.count(" | ") >= 2


def split_blocks(raw_text: str) -> list[TextSegment]:
    """Split into headed segments: paragraphs and one segment per record."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    blocks: list[TextSegment] = []
    current_section: str | None = None
    page: int | None = None
    lines: list[str] = []
    in_record = False

    def close() -> None:
        nonlocal lines, in_record
        text = " ".join(" ".join(lines).split())
        if text:
            blocks.append(TextSegment(text, current_section, page))
        lines, in_record = [], False

    for raw_line in normalized.split("\n"):
        line = " ".join(raw_line.split())
        if not line:
            close()
            continue
        page_match = _PAGE_MARKER.match(line)
        if page_match:
            close()
            page = int(page_match.group(1))
            line = page_match.group(2).strip()
            if not line:
                continue
        if line.isdigit():
            continue  # a bare page number from PDF extraction
        if _is_heading(line):
            close()
            current_section = line.lstrip("#").strip().rstrip(":：")
            continue
        if _is_record_start(line):
            close()
            in_record = True
        elif _ANSWER_LINE.match(line) and in_record:
            pass  # the answer belongs to the open question record
        elif in_record and lines and lines[-1].endswith((".", "?", "!")) and line[:1].isupper():
            # A finished record followed by a capitalized line starts new prose.
            close()
        lines.append(line)
    close()
    return blocks


def _split_oversized_prose(segment: TextSegment, *, max_tokens: int) -> list[TextSegment]:
    """Split a long segment at sentence boundaries when every sentence fits."""
    sentences = [part for part in _SENTENCE_BREAK.split(segment.text) if part]
    if len(sentences) < 2 or any(estimate_tokens(sentence) > max_tokens for sentence in sentences):
        return [segment]
    parts: list[TextSegment] = []
    current: list[str] = []
    for sentence in sentences:
        candidate = " ".join([*current, sentence])
        if current and estimate_tokens(candidate) > max_tokens:
            parts.append(TextSegment(" ".join(current), segment.section_label, segment.page_number))
            current = []
        current.append(sentence)
    if current:
        parts.append(TextSegment(" ".join(current), segment.section_label, segment.page_number))
    return parts


def _merge_to_token_budget(
    segments: list[TextSegment],
    *,
    max_tokens: int,
    overlap_tokens: int,
) -> list[TextSegment]:
    chunks: list[TextSegment] = []
    buffer: list[str] = []
    buffer_tokens = 0
    buffer_meta = segments[0] if segments else TextSegment("")

    def flush(*, carry_overlap: bool = True) -> None:
        nonlocal buffer, buffer_tokens, buffer_meta
        if not buffer:
            return
        body = "\n\n".join(buffer).strip()
        if body:
            chunks.append(
                TextSegment(body, buffer_meta.section_label, buffer_meta.page_number)
            )
        # Overlap carries the last whole segment when it fits; a partial record would
        # start the next chunk mid-row.
        last = buffer[-1]
        if (
            carry_overlap and overlap_tokens > 0 and len(buffer) > 1
            and estimate_tokens(last) <= overlap_tokens
        ):
            buffer = [last]
            buffer_tokens = estimate_tokens(last)
        else:
            buffer = []
            buffer_tokens = 0

    expanded: list[TextSegment] = []
    for segment in segments:
        if estimate_tokens(segment.text) > max_tokens:
            expanded.extend(_split_oversized_prose(segment, max_tokens=max_tokens))
        else:
            expanded.append(segment)

    for segment in expanded:
        segment_tokens = estimate_tokens(segment.text)
        if segment_tokens > max_tokens:
            flush()
            start = 0
            words = [
                word_part
                for word in segment.text.split()
                for word_part in (
                    word[offset : offset + max_tokens * 4]
                    for offset in range(0, len(word), max_tokens * 4)
                )
            ]
            while start < len(words):
                window: list[str] = []
                index = start
                while index < len(words):
                    candidate = " ".join([*window, words[index]])
                    next_tokens = estimate_tokens(candidate)
                    if window and next_tokens > max_tokens:
                        break
                    window.append(words[index])
                    index += 1
                if window:
                    chunks.append(
                        TextSegment(
                            " ".join(window),
                            segment.section_label,
                            segment.page_number,
                        )
                    )
                if index >= len(words):
                    break
                overlap_words = max(1, overlap_tokens // 4)
                start = max(index - overlap_words, start + 1)
            continue

        if buffer and (
            buffer_meta.section_label != segment.section_label
            or buffer_meta.page_number != segment.page_number
        ):
            flush(carry_overlap=False)
            buffer_meta = segment

        if buffer_tokens + segment_tokens > max_tokens and buffer:
            flush()
            buffer_meta = segment

        if not buffer:
            buffer_meta = segment
        buffer.append(segment.text)
        buffer_tokens += segment_tokens
        if buffer_tokens >= max_tokens:
            flush()

    flush()
    return chunks


def make_chunks(
    text: str,
    *,
    max_tokens: int | None = None,
    overlap_tokens: int | None = None,
) -> list[tuple[str, str | None, int | None]]:
    """Return chunk text plus optional section and page metadata."""
    if max_tokens is None:
        # A larger configured budget would produce chunks whose tail is cut from the
        # retrieval excerpt and never reaches the answer model.
        max_tokens = min(settings.ai_ingestion_chunk_tokens, MAX_CHUNK_TOKENS)
    overlap_tokens = (
        settings.ai_ingestion_chunk_overlap_tokens
        if overlap_tokens is None
        else overlap_tokens
    )
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    if overlap_tokens < 0:
        raise ValueError("overlap_tokens cannot be negative")
    overlap_tokens = min(overlap_tokens, max(0, max_tokens // 4))
    segments = split_blocks(text)
    if not segments:
        return []
    # Reserve room for the section heading prefix so prefixed chunks stay in budget.
    heading_tokens = min(_MAX_HEADING_TOKENS, max_tokens // 4) if any(
        segment.section_label for segment in segments
    ) else 0
    body_tokens = max(1, max_tokens - heading_tokens)
    merged = _merge_to_token_budget(
        segments, max_tokens=body_tokens, overlap_tokens=min(overlap_tokens, body_tokens // 4)
    )
    seen: set[str] = set()
    output: list[tuple[str, str | None, int | None]] = []
    for segment in merged:
        body = segment.text.strip()
        if not body:
            continue
        label = segment.section_label
        if label and heading_tokens and not body.casefold().startswith(label.casefold()):
            body = f"{label[: heading_tokens * 4 - 1].strip()}\n{body}"
        fingerprint = body.casefold()
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        output.append((body, segment.section_label, segment.page_number))
    return output

