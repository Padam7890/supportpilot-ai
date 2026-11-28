"""Application helpers for versioned, document-scoped embedding jobs."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.features.ai.domain.content_hash import PENDING_CONTENT_REVISION
from app.features.ai.infrastructure.embedding_gateway import is_embedding_provider_configured
from app.models import DocumentChunk, DocumentEmbedding, DocumentEmbeddingJob, KnowledgeDocument


async def document_embedding_coverage(
    db: AsyncSession,
    *,
    organization_id,
    document_id,
) -> tuple[int, int]:
    """Return (embedded_chunk_count, chunk_count) for the active model where hashes match."""
    chunk_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(DocumentChunk)
                .where(
                    DocumentChunk.organization_id == organization_id,
                    DocumentChunk.document_id == document_id,
                )
            )
        ).scalar_one()
        or 0
    )
    if chunk_count == 0:
        return 0, 0
    embedded = int(
        (
            await db.execute(
                select(func.count())
                .select_from(DocumentEmbedding)
                .join(
                    DocumentChunk,
                    and_(
                        DocumentChunk.organization_id == DocumentEmbedding.organization_id,
                        DocumentChunk.document_id == DocumentEmbedding.document_id,
                        DocumentChunk.chunk_index == DocumentEmbedding.chunk_index,
                    ),
                )
                .where(
                    DocumentEmbedding.organization_id == organization_id,
                    DocumentEmbedding.document_id == document_id,
                    DocumentEmbedding.embedding_model == settings.ai_embedding_model,
                    DocumentEmbedding.embedding_version == settings.ai_embedding_version,
                    DocumentEmbedding.dimensions == settings.ai_embedding_dimensions,
                    DocumentEmbedding.content_hash == DocumentChunk.content_hash,
                )
            )
        ).scalar_one()
        or 0
    )
    return embedded, chunk_count


async def enqueue_document_embeddings(
    db: AsyncSession,
    *,
    organization_id: UUID,
    document_id: UUID,
    correlation_id: str | None = None,
    expected_content_revision: str | None = None,
) -> UUID | None:
    """Queue or refresh embeddings for the configured model and content revision."""
    if not is_embedding_provider_configured():
        return None

    model = settings.ai_embedding_model
    if not model:
        return None

    document = await db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.organization_id == organization_id,
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if document is None or document.status != "ready":
        return None

    revision = expected_content_revision or document.content_revision
    if revision == PENDING_CONTENT_REVISION:
        return None

    dimensions = settings.ai_embedding_dimensions
    now = datetime.now(UTC)
    job = await db.scalar(
        select(DocumentEmbeddingJob)
        .where(
            DocumentEmbeddingJob.organization_id == organization_id,
            DocumentEmbeddingJob.document_id == document_id,
            DocumentEmbeddingJob.embedding_model == model,
            DocumentEmbeddingJob.embedding_version == settings.ai_embedding_version,
        )
        .with_for_update()
    )

    if job is None:
        job = DocumentEmbeddingJob(
            organization_id=organization_id,
            document_id=document_id,
            correlation_id=correlation_id,
            expected_content_revision=revision,
            embedding_model=model,
            embedding_version=settings.ai_embedding_version,
            dimensions=dimensions,
            status="queued",
            attempt_count=0,
            max_attempts=3,
            next_attempt_at=now,
        )
        db.add(job)
        await db.flush()
        return job.id

    if job.status == "running" and job.expected_content_revision == revision:
        return job.id

    embedded, chunk_total = await document_embedding_coverage(
        db, organization_id=organization_id, document_id=document_id
    )
    if (
        job.status == "succeeded"
        and job.expected_content_revision == revision
        and job.dimensions == dimensions
        and chunk_total > 0
        and embedded >= chunk_total
    ):
        return job.id

    if job.status == "running" and job.expected_content_revision != revision:
        job.last_error_code = "superseded_content_revision"
        job.worker_token = None

    reset_attempts = job.status != "succeeded" or job.expected_content_revision != revision
    job.status = "queued"
    job.expected_content_revision = revision
    job.dimensions = dimensions
    job.correlation_id = correlation_id or job.correlation_id
    job.next_attempt_at = now
    job.worker_token = None
    if reset_attempts:
        job.attempt_count = 0
    job.started_at = None
    job.completed_at = None
    job.last_error_code = None
    await db.flush()
    return job.id


async def backfill_missing_document_embeddings(
    db: AsyncSession,
    *,
    organization_id: UUID,
    limit: int,
    retry_failed: bool,
    correlation_id: str | None = None,
) -> list[UUID]:
    """Queue embeddings for ready documents that have no job for the configured model version.

    ``retry_failed`` also requeues failed or cancelled jobs; automatic background
    backfill leaves those to an explicit operator retry so a broken provider is not
    called in a loop.
    """
    if not is_embedding_provider_configured() or not settings.ai_embedding_model:
        return []
    existing = DocumentEmbeddingJob
    missing_job = existing.id.is_(None)
    eligible = missing_job | existing.status.in_(("failed", "cancelled")) if retry_failed else missing_job
    documents = list(
        await db.scalars(
            select(KnowledgeDocument)
            .outerjoin(
                existing,
                (existing.organization_id == KnowledgeDocument.organization_id)
                & (existing.document_id == KnowledgeDocument.id)
                & (existing.embedding_model == settings.ai_embedding_model)
                & (existing.embedding_version == settings.ai_embedding_version),
            )
            .where(
                KnowledgeDocument.organization_id == organization_id,
                KnowledgeDocument.status == "ready",
                KnowledgeDocument.deleted_at.is_(None),
                eligible,
            )
            .order_by(KnowledgeDocument.created_at, KnowledgeDocument.id)
            .limit(limit)
        )
    )
    job_ids: list[UUID] = []
    for document in documents:
        job_id = await enqueue_document_embeddings(
            db,
            organization_id=organization_id,
            document_id=document.id,
            correlation_id=correlation_id,
        )
        if job_id:
            job_ids.append(job_id)
    return job_ids
