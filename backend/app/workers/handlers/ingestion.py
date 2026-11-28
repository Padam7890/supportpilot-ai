"""PostgreSQL-backed document ingestion job handler.

Jobs are claimed with SKIP LOCKED, persisted as running before processing, and
reclaimed after a lease expires if a worker process dies.
"""

import io
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pypdf import PdfReader
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal, set_tenant_context
from app.features.ai.application.document_chunking import CHUNKER_VERSION
from app.features.ai.application.document_chunking import make_chunks as structure_aware_chunks
from app.features.ai.application.embedding_jobs import enqueue_document_embeddings
from app.features.ai.domain.content_hash import hash_chunk_text, hash_document_text
from app.models import (
    DocumentChunk,
    DocumentIngestionJob,
    KnowledgeDocument,
    KnowledgeDocumentSource,
)
from app.workers.domain.ingestion_errors import (
    ENCRYPTED_PDF,
    LEASE_EXHAUSTED,
    NO_SEARCHABLE_TEXT,
    SIZE_LIMIT,
    SOURCE_UNAVAILABLE,
    IngestionInputError,
)
from app.workers.domain.lease_policy import DOCUMENT_INGESTION_LEASE as LEASE_TIMEOUT
from app.workers.domain.retry_policy import retry_delay_seconds

logger = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@dataclass
class RechunkSummary:
    rechunked: int = 0
    failed: int = 0
    remaining: bool = False
JOB_CANDIDATE_BATCH_SIZE = 100


def extract_text(name: str, content: bytes) -> str:
    if name.lower().endswith(".pdf"):
        reader = PdfReader(io.BytesIO(content), strict=True)
        if reader.is_encrypted:
            raise IngestionInputError(ENCRYPTED_PDF)
        parts: list[str] = []
        for index, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                parts.append(f"--- Page {index} ---\n{page_text}")
        return "\n\n".join(parts).strip()
    return content.decode("utf-8-sig").strip()



async def replace_document_chunks(
    db: AsyncSession,
    *,
    document: KnowledgeDocument,
    chunk_rows: list[tuple[str, str | None, int | None]],
    content_revision: str,
    correlation_id: str | None,
) -> None:
    """Swap a locked document's chunks and queue embeddings, inside the caller's transaction.

    Old embeddings are removed by the chunk foreign key cascade, so the embedding job's
    coverage check requeues the new chunks even when the text revision is unchanged.
    """
    organization_id, document_id = document.organization_id, document.id
    await db.execute(
        DocumentChunk.__table__.delete().where(
            DocumentChunk.organization_id == organization_id,
            DocumentChunk.document_id == document_id,
        )
    )
    db.add_all(
        DocumentChunk(
            organization_id=organization_id,
            document_id=document_id,
            chunk_index=index,
            content=content,
            content_hash=hash_chunk_text(content),
            section_label=section,
            page_number=page,
        )
        for index, (content, section, page) in enumerate(chunk_rows)
    )
    document.content_revision = content_revision
    document.chunker_version = CHUNKER_VERSION
    await db.flush()
    await enqueue_document_embeddings(
        db,
        organization_id=organization_id,
        document_id=document_id,
        correlation_id=correlation_id,
        expected_content_revision=content_revision,
    )


async def rechunk_outdated_documents(organization_id: UUID, *, limit: int) -> RechunkSummary:
    """Re-chunk ready documents produced by an older chunker, keeping them online.

    Unlike a reprocess request, the document stays ``ready`` throughout: chunks are
    replaced in one transaction under the same lock order as ingestion, and a failure
    leaves the old chunks and status untouched. Documents with an active ingestion job
    are skipped; that job will chunk them with the current version anyway.
    """
    summary = RechunkSummary()
    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        active_job = select(DocumentIngestionJob.id).where(
            DocumentIngestionJob.organization_id == KnowledgeDocument.organization_id,
            DocumentIngestionJob.document_id == KnowledgeDocument.id,
            DocumentIngestionJob.status.in_(("queued", "running")),
        )
        # Without a stored source there is nothing to re-chunk; selecting such rows
        # would put them first on every pass and starve real documents.
        has_source = select(KnowledgeDocumentSource.document_id).where(
            KnowledgeDocumentSource.organization_id == KnowledgeDocument.organization_id,
            KnowledgeDocumentSource.document_id == KnowledgeDocument.id,
        )
        candidate_ids = list(await db.scalars(
            select(KnowledgeDocument.id)
            .where(
                KnowledgeDocument.organization_id == organization_id,
                KnowledgeDocument.status == "ready",
                KnowledgeDocument.deleted_at.is_(None),
                KnowledgeDocument.chunker_version < CHUNKER_VERSION,
                ~active_job.exists(),
                has_source.exists(),
            )
            .order_by(KnowledgeDocument.created_at, KnowledgeDocument.id)
            .limit(limit)
        ))
        await db.rollback()

    for document_id in candidate_ids:
        try:
            if await _rechunk_document(organization_id, document_id):
                summary.rechunked += 1
        except Exception:  # one bad document must not block the others
            summary.failed += 1
            logger.exception(
                "document_rechunk_failed",
                extra={"organization_id": str(organization_id), "document_id": str(document_id)},
            )
    summary.remaining = len(candidate_ids) == limit
    return summary


async def _rechunk_document(organization_id: UUID, document_id: UUID) -> bool:
    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        source = await db.scalar(
            select(KnowledgeDocumentSource).where(
                KnowledgeDocumentSource.organization_id == organization_id,
                KnowledgeDocumentSource.document_id == document_id,
            )
        )
        name = await db.scalar(
            select(KnowledgeDocument.name).where(
                KnowledgeDocument.organization_id == organization_id,
                KnowledgeDocument.id == document_id,
            )
        )
        if source is None or name is None:
            return False
        content = bytes(source.content)
        await db.rollback()

    extracted = extract_text(name, content)
    chunk_rows = structure_aware_chunks(extracted)
    if not chunk_rows:
        # Nothing searchable with any chunker version: record the version so the
        # document is not re-extracted on every pass, and keep its existing chunks.
        await _mark_chunker_current(organization_id, document_id)
        return False

    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        document = await db.scalar(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.organization_id == organization_id,
                KnowledgeDocument.id == document_id,
                KnowledgeDocument.deleted_at.is_(None),
                KnowledgeDocument.status == "ready",
                KnowledgeDocument.chunker_version < CHUNKER_VERSION,
            )
            .with_for_update()
        )
        if document is None:
            await db.rollback()
            return False
        await replace_document_chunks(
            db,
            document=document,
            chunk_rows=chunk_rows,
            content_revision=hash_document_text(extracted),
            correlation_id=None,
        )
        await db.commit()
    logger.info(
        "document_rechunked",
        extra={
            "organization_id": str(organization_id),
            "document_id": str(document_id),
            "chunk_count": len(chunk_rows),
            "chunker_version": CHUNKER_VERSION,
        },
    )
    return True


async def _mark_chunker_current(organization_id: UUID, document_id: UUID) -> None:
    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        document = await db.scalar(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.organization_id == organization_id,
                KnowledgeDocument.id == document_id,
            )
            .with_for_update()
        )
        if document is not None:
            document.chunker_version = CHUNKER_VERSION
        await db.commit()
    logger.warning(
        "document_rechunk_no_searchable_text",
        extra={"organization_id": str(organization_id), "document_id": str(document_id)},
    )


async def claim_one(organization_id: UUID) -> tuple[UUID, UUID] | None:
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        candidates = (
            await db.execute(
                select(DocumentIngestionJob.id, DocumentIngestionJob.document_id)
                .join(
                    KnowledgeDocument,
                    and_(
                        KnowledgeDocument.organization_id == DocumentIngestionJob.organization_id,
                        KnowledgeDocument.id == DocumentIngestionJob.document_id,
                    ),
                )
                .where(
                    DocumentIngestionJob.organization_id == organization_id,
                    KnowledgeDocument.deleted_at.is_(None),
                    DocumentIngestionJob.attempt_count < DocumentIngestionJob.max_attempts,
                    or_(
                        and_(
                            DocumentIngestionJob.status == "queued",
                            DocumentIngestionJob.next_attempt_at <= now,
                        ),
                        and_(
                            DocumentIngestionJob.status == "running",
                            DocumentIngestionJob.updated_at <= now - LEASE_TIMEOUT,
                        ),
                    ),
                )
                .order_by(DocumentIngestionJob.created_at, DocumentIngestionJob.id)
                .limit(JOB_CANDIDATE_BATCH_SIZE)
            )
        ).all()
        for job_id, document_id in candidates:
            document = await db.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.organization_id == organization_id,
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.deleted_at.is_(None),
                )
                .with_for_update(skip_locked=True)
            )
            if document is None:
                continue
            job = await db.scalar(
                select(DocumentIngestionJob)
                .where(
                    DocumentIngestionJob.id == job_id,
                    DocumentIngestionJob.organization_id == organization_id,
                )
                .with_for_update(skip_locked=True)
            )
            if job is None:
                continue
            can_claim = job.attempt_count < job.max_attempts and (
                (job.status == "queued" and job.next_attempt_at <= now)
                or (job.status == "running" and job.updated_at <= now - LEASE_TIMEOUT)
            )
            if not can_claim:
                continue
            job.status = "running"
            job.attempt_count += 1
            job.started_at = now
            job.last_error = None
            document.status = "processing"
            await db.commit()
            return job_id, document_id
        await db.rollback()
        return None


async def fail_exhausted_leases(organization_id: UUID) -> bool:
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        await set_tenant_context(db, organization_id)
        candidates = (
            await db.execute(
                select(DocumentIngestionJob.id, DocumentIngestionJob.document_id)
                .where(
                    DocumentIngestionJob.organization_id == organization_id,
                    DocumentIngestionJob.status == "running",
                    DocumentIngestionJob.attempt_count >= DocumentIngestionJob.max_attempts,
                    DocumentIngestionJob.updated_at <= now - LEASE_TIMEOUT,
                )
                .order_by(DocumentIngestionJob.updated_at, DocumentIngestionJob.id)
                .limit(JOB_CANDIDATE_BATCH_SIZE)
            )
        ).all()
        for job_id, document_id in candidates:
            document = await db.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.organization_id == organization_id,
                    KnowledgeDocument.id == document_id,
                )
                .with_for_update(skip_locked=True)
            )
            if document is None:
                continue
            job = await db.scalar(
                select(DocumentIngestionJob)
                .where(
                    DocumentIngestionJob.id == job_id,
                    DocumentIngestionJob.organization_id == organization_id,
                )
                .with_for_update(skip_locked=True)
            )
            if (
                job is None
                or job.status != "running"
                or job.attempt_count < job.max_attempts
                or job.updated_at > now - LEASE_TIMEOUT
            ):
                continue
            if document.deleted_at is not None:
                job.status = "cancelled"
                job.completed_at = now
                job.last_error = "Document was removed during ingestion"
                await db.commit()
                return True
            job.status = "failed"
            job.completed_at = now
            job.last_error = LEASE_EXHAUSTED
            document.status = "failed"
            await db.commit()
            return True
        await db.rollback()
        return False


async def process_job(organization_id: UUID, job_id: UUID, document_id: UUID) -> None:
    correlation_id: str | None = None
    try:
        async with SessionLocal() as db:
            await set_tenant_context(db, organization_id)
            job = await db.scalar(
                select(DocumentIngestionJob).where(
                    DocumentIngestionJob.id == job_id,
                    DocumentIngestionJob.organization_id == organization_id,
                    DocumentIngestionJob.status == "running",
                )
            )
            document = await db.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.organization_id == organization_id,
                    KnowledgeDocument.deleted_at.is_(None),
                )
            )
            source = await db.get(KnowledgeDocumentSource, (organization_id, document_id))
            if job is None:
                await db.rollback()
                return
            correlation_id = job.correlation_id
            if document is None:
                await db.rollback()
                return
            if source is None:
                raise IngestionInputError(SOURCE_UNAVAILABLE)
            if len(source.content) > MAX_UPLOAD_BYTES:
                raise IngestionInputError(SIZE_LIMIT)
            document_name = document.name
            source_content = bytes(source.content)
            await db.rollback()

        extracted = extract_text(document_name, source_content)
        chunk_rows = structure_aware_chunks(extracted)
        if not chunk_rows:
            raise IngestionInputError(NO_SEARCHABLE_TEXT)
        content_revision = hash_document_text(extracted)

        # Recheck both rows under a stable lock order before publishing chunks.
        # Deletion locks the document first, then cancels jobs and removes source/chunks.
        async with SessionLocal() as db:
            await set_tenant_context(db, organization_id)
            document = await db.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.organization_id == organization_id,
                    KnowledgeDocument.deleted_at.is_(None),
                )
                .with_for_update()
            )
            job = await db.scalar(
                select(DocumentIngestionJob)
                .where(
                    DocumentIngestionJob.id == job_id,
                    DocumentIngestionJob.organization_id == organization_id,
                )
                .with_for_update()
            )
            if job is None:
                await db.rollback()
                return
            if document is None or job.status != "running":
                if job.status == "running":
                    job.status = "cancelled"
                    job.completed_at = datetime.now(UTC)
                    job.last_error = "Document was removed during ingestion"
                    await db.commit()
                else:
                    await db.rollback()
                return
            await replace_document_chunks(
                db,
                document=document,
                chunk_rows=chunk_rows,
                content_revision=content_revision,
                correlation_id=correlation_id,
            )
            document.status = "ready"
            job.status = "succeeded"
            job.completed_at = datetime.now(UTC)
            job.last_error = None
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - persist every processing failure and retry or dead-letter it
        input_failure = isinstance(exc, (IngestionInputError, UnicodeDecodeError))
        logger.error(
            "Document ingestion failed",
            extra={
                "job_id": str(job_id),
                "organization_id": str(organization_id),
                "correlation_id": correlation_id,
                "error_type": type(exc).__name__,
            },
        )
        async with SessionLocal() as db:
            await set_tenant_context(db, organization_id)
            document = await db.scalar(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.organization_id == organization_id,
                )
                .with_for_update()
            )
            job = await db.scalar(
                select(DocumentIngestionJob)
                .where(
                    DocumentIngestionJob.id == job_id,
                    DocumentIngestionJob.organization_id == organization_id,
                )
                .with_for_update()
            )
            if job is None or job.status != "running":
                await db.rollback()
                return
            if document is None or document.deleted_at is not None:
                job.status = "cancelled"
                job.completed_at = datetime.now(UTC)
                job.last_error = "Document was removed during ingestion"
                await db.commit()
                return
            terminal = input_failure or job.attempt_count >= job.max_attempts
            now = datetime.now(UTC)
            job.status = "failed" if terminal else "queued"
            job.last_error = (
                str(exc)
                if isinstance(exc, IngestionInputError)
                else f"{type(exc).__name__}: processing failed"[:500]
            )
            job.completed_at = now if terminal else None
            if not terminal:
                job.next_attempt_at = now + timedelta(
                    seconds=retry_delay_seconds(job.attempt_count, base_seconds=10, cap_seconds=300)
                )
            if document:
                document.status = "failed" if terminal else "queued"
            await db.commit()
