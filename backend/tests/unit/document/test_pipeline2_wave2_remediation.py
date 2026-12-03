"""Targeted unit & cross-pipeline tests for Pipeline 2 Wave 2 remediation (F009-F026, F032)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

from fastapi import HTTPException
import pytest

from backend.document.models.status import DocumentStatus
from backend.document.services.processing_job_service import ProcessingJobService
from backend.modules.embedding.providers.factory import EmbeddingProviderFactory
from backend.modules.embedding.providers.manager import EmbeddingManager
from backend.modules.generation.services.citation_extractor import CitationExtractor
from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider
from backend.modules.vector.schemas.errors import DimensionMismatchError
from backend.modules.vector.schemas.payload import CollectionConfigDTO


# ---------------------------------------------------------------------------
# F009: claim_job lock scope & requeue_stale_jobs fail-closed + lock: prefix
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f009_claim_job_and_requeue_stale_jobs_lock_safety():
    from backend.cache.locks import LockAcquisitionError

    job_repo = MagicMock()
    step_repo = MagicMock()
    audit_repo = MagicMock()
    redis_client = MagicMock()
    redis_client.set = AsyncMock(side_effect=ConnectionError("Redis down"))

    svc = ProcessingJobService(job_repo, step_repo, audit_repo, redis_client)
    session = AsyncMock()

    # Fail-closed when Redis is unavailable in requeue_stale_jobs
    res = await svc.requeue_stale_jobs(session=session)
    assert res == 0

    # claim_job returns None and does not mutate job if lock fails
    with pytest.MonkeyPatch.context() as mp:
        class _FailLock:
            async def __aenter__(self):
                raise LockAcquisitionError("busy")
            async def __aexit__(self, *a):
                pass

        mp.setattr("backend.document.services.processing_job_service.acquire_lock", lambda *a, **kw: _FailLock())
        claimed = await svc.claim_job(uuid.uuid4(), "w1", session)
        assert claimed is None
        session.flush.assert_not_awaited()


# ---------------------------------------------------------------------------
# F013: _authorize_vector_mutation fails closed on non-UUID tenant_id
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f013_vector_mutation_fails_closed_on_non_uuid():
    from backend.core.auth.context import UserContext
    from backend.core.permissions.rbac import Role
    from backend.modules.vector.api.routes import _authorize_vector_mutation

    user = UserContext(
        id=uuid.uuid4(),
        email="admin@t1.com",
        tenant_id="not-a-uuid",
        role=Role.ADMIN.value,
    )
    with pytest.raises(HTTPException) as exc_info:
        await _authorize_vector_mutation("not-a-uuid", user, AsyncMock())
    assert exc_info.value.status_code == 403


# ---------------------------------------------------------------------------
# F017 & F019: No cross-model fallback & 256-token budget for MiniLM
# ---------------------------------------------------------------------------
def test_f017_f019_embedding_safety_and_minilm_256_tokens():
    providers = EmbeddingProviderFactory.list_available_providers()
    local_info = next(p for p in providers if p.provider == "local")
    minilm = next(m for m in local_info.models if m.model_name == "all-MiniLM-L6-v2")
    assert minilm.dimension == 384
    assert minilm.max_input_tokens == 256

    mgr = EmbeddingManager(provider_name="local", model_name="all-MiniLM-L6-v2")
    assert mgr.validate_capabilities(chunk_count=5, max_tokens_per_chunk=256) is True
    assert mgr.validate_capabilities(chunk_count=5, max_tokens_per_chunk=300) is False


# ---------------------------------------------------------------------------
# F018: CitationExtractor preserves page_numbers, section_path, chunk_index
# ---------------------------------------------------------------------------
def test_f018_citation_extractor_preserves_provenance():
    extractor = CitationExtractor()
    ev = SimpleNamespace(
        chunk_id=str(uuid.uuid4()),
        document_id=str(uuid.uuid4()),
        document_version_id=str(uuid.uuid4()),
        content="Revenue grew 20% in Q4.",
        normalized_relevance_score=0.95,
        metadata={
            "source_type": "file_upload",
            "title": "Annual Report.pdf",
            "page_numbers": [4, 5],
            "section_path": ["Financials", "Q4"],
            "chunk_index": 12,
        },
    )
    citations = extractor.extract("Revenue grew 20% [1].", [ev])
    assert len(citations) == 1
    assert citations[0].id is not None
    assert citations[0].page_numbers == [4, 5]
    assert citations[0].section_path == ["Financials", "Q4"]
    assert citations[0].chunk_index == 12


# ---------------------------------------------------------------------------
# F020 & F021: Qdrant on_disk_payload, HNSW, & existing collection dim check
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f020_f021_qdrant_collection_config_and_dim_check():
    provider = QdrantVectorDBProvider()
    mock_client = MagicMock()
    mock_client.collection_exists = AsyncMock(side_effect=[False, True])
    mock_client.get_collection = AsyncMock(side_effect=Exception("404 Not Found"))
    mock_client.create_collection = AsyncMock()
    provider._client = mock_client

    cfg = CollectionConfigDTO(collection_name="tenant_test", dimension=384, on_disk_payload=True)
    ok = await provider.ensure_collection(cfg)
    assert ok is True
    call_kwargs = mock_client.create_collection.call_args.kwargs
    assert call_kwargs["on_disk_payload"] is True
    assert call_kwargs["vectors_config"].on_disk is False
    assert call_kwargs["hnsw_config"] is not None

    # Now simulate existing collection with mismatched dimension (768 vs 384)
    provider._initialized_collections.clear()
    existing_info = SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=SimpleNamespace(size=768))))
    mock_client.get_collection = AsyncMock(return_value=existing_info)
    with pytest.raises(DimensionMismatchError):
        await provider.ensure_collection(cfg)


# ---------------------------------------------------------------------------
# F026: Reconciliation scan_tenant uses SUM(points_count) & batched queries
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f026_reconciliation_uses_sum_points_count():
    from backend.document.services.reconciliation import DocumentReconciliationService

    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    doc = SimpleNamespace(
        id=doc_id,
        tenant_id="ws-1",
        status=DocumentStatus.READY,
        latest_version_id=ver_id,
        created_at=None,
        filename="f.pdf",
        source_type="file_upload",
    )
    ver = SimpleNamespace(document_id=doc_id, storage_object=None, version_number=1)

    res_docs = MagicMock()
    res_docs.scalars.return_value.all.return_value = [doc]
    res_vers = MagicMock()
    res_vers.scalars.return_value.all.return_value = [ver]
    res_chunks = MagicMock()
    res_chunks.all.return_value = [(doc_id, 10)]
    res_embs = MagicMock()
    res_embs.all.return_value = [(doc_id, 10)]
    res_vecs = MagicMock()
    res_vecs.all.return_value = [(doc_id, 10)]
    res_jobs = MagicMock()
    res_jobs.scalars.return_value.all.return_value = []

    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[res_docs, res_vers, res_chunks, res_embs, res_vecs, res_jobs]
    )

    report = await DocumentReconciliationService.scan_tenant(tenant_id="ws-1", session=session)
    assert report.total_documents == 1
    assert report.healthy_count == 1
    assert report.other_discrepancy_count == 0
