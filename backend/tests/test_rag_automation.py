"""Regression tests for intent-router enum guidance and automatic embedding backfill."""

from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from app.core.config import settings
from app.features.ai.application import embedding_jobs
from app.features.ai.application.intent_routing import llm_router
from app.features.ai.application.intent_routing.deterministic import assess_deterministic_route
from app.features.ai.application.intent_routing.schemas import Intent
from app.workers.application import dispatcher as dispatcher_module
from app.workers.application.dispatcher import (
    EMBEDDING_BACKFILL_BATCH,
    EMBEDDING_BACKFILL_FAILURE_RETRY,
    EMBEDDING_BACKFILL_INTERVAL,
    WorkerDispatcher,
)


class _NoopRepository:
    async def approved_organizations(self, cursor=None):
        return []


class _FakeSession:
    async def commit(self):
        return None


@asynccontextmanager
async def _fake_session_local():
    yield _FakeSession()


async def _noop_tenant_context(db, organization_id):
    return None


def test_router_prompt_lists_every_allowed_intent():
    # Regression: the model invented "general_greeting" because valid names were never listed.
    assessment = assess_deterministic_route("whats up", [])
    prompt = llm_router._build_user_prompt("whats up", [], assessment)
    for intent in Intent:
        assert intent.value in prompt
    assert "Do not invent other intent names" in prompt


@pytest.mark.anyio
async def test_backfill_returns_nothing_without_embedding_provider(monkeypatch):
    monkeypatch.setattr(embedding_jobs, "is_embedding_provider_configured", lambda: False)
    result = await embedding_jobs.backfill_missing_document_embeddings(
        object(),  # type: ignore[arg-type]  # never touched when unconfigured
        organization_id=uuid4(),
        limit=10,
        retry_failed=False,
    )
    assert result == []


@pytest.mark.anyio
async def test_backfill_returns_nothing_without_embedding_model(monkeypatch):
    monkeypatch.setattr(embedding_jobs, "is_embedding_provider_configured", lambda: True)
    monkeypatch.setattr(settings, "ai_embedding_model", None)
    result = await embedding_jobs.backfill_missing_document_embeddings(
        object(),  # type: ignore[arg-type]
        organization_id=uuid4(),
        limit=10,
        retry_failed=False,
    )
    assert result == []


def _dispatcher(monkeypatch, backfill):
    monkeypatch.setattr(dispatcher_module, "SessionLocal", _fake_session_local)
    monkeypatch.setattr(dispatcher_module, "set_tenant_context", _noop_tenant_context)
    monkeypatch.setattr(dispatcher_module, "backfill_missing_document_embeddings", backfill)
    return WorkerDispatcher(handlers=[object()], repository=_NoopRepository())  # type: ignore[list-item]


@pytest.mark.anyio
async def test_dispatcher_backfill_is_automatic_tenant_scoped_and_throttled(monkeypatch):
    calls: list[tuple[object, bool]] = []

    async def backfill(db, *, organization_id, limit, retry_failed):
        calls.append((organization_id, retry_failed))
        return [uuid4()]

    dispatcher = _dispatcher(monkeypatch, backfill)
    org_a, org_b = uuid4(), uuid4()
    monkeypatch.setattr(dispatcher_module.time, "monotonic", lambda: 1000.0)

    await dispatcher._backfill_embeddings_if_due([org_a, org_b])
    await dispatcher._backfill_embeddings_if_due([org_a, org_b])

    # Each tenant is checked once, failed jobs are never retried automatically.
    assert calls == [(org_a, False), (org_b, False)]
    assert dispatcher._next_embedding_backfill_due[org_a] == pytest.approx(
        1000.0 + EMBEDDING_BACKFILL_INTERVAL.total_seconds()
    )


@pytest.mark.anyio
async def test_dispatcher_backfill_continues_immediately_when_batch_is_full(monkeypatch):
    async def backfill(db, *, organization_id, limit, retry_failed):
        return [uuid4() for _ in range(EMBEDDING_BACKFILL_BATCH)]

    dispatcher = _dispatcher(monkeypatch, backfill)
    org = uuid4()
    monkeypatch.setattr(dispatcher_module.time, "monotonic", lambda: 50.0)
    await dispatcher._backfill_embeddings_if_due([org])
    assert dispatcher._next_embedding_backfill_due[org] == 50.0


@pytest.mark.anyio
async def test_dispatcher_backfill_failure_is_logged_and_retried_later(monkeypatch, caplog):
    async def backfill(db, *, organization_id, limit, retry_failed):
        raise RuntimeError("database unavailable")

    dispatcher = _dispatcher(monkeypatch, backfill)
    org = uuid4()
    monkeypatch.setattr(dispatcher_module.time, "monotonic", lambda: 10.0)
    await dispatcher._backfill_embeddings_if_due([org])
    assert dispatcher._next_embedding_backfill_due[org] == pytest.approx(
        10.0 + EMBEDDING_BACKFILL_FAILURE_RETRY.total_seconds()
    )
    assert "worker_embedding_backfill_failed" in caplog.text
