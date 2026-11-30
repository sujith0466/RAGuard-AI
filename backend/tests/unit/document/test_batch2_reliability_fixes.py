"""Targeted unit tests for Batch 2 Document Processing Reliability fixes (F2.1, F2.2, F2.4, F2.5, F2.7)."""

import inspect
import os
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from backend.core.events.types import EventType
from backend.document.ocr.pipeline import OCRPipeline
from backend.document.ocr.tesseract import TesseractOCREngine
from backend.document.services.document_service import DocumentService
from backend.document.storage.cloud import S3StorageProvider
from backend.document.storage.preflight import StoragePreflightValidator
from backend.document.workers.ingestion import process_document_job
from backend.modules.chunking.services.chunk_service import ChunkingService
from backend.modules.embedding.models.embedding_job import EmbeddingJob
from backend.modules.embedding.providers.base import EmbeddingBatchResult
from backend.modules.embedding.services.embedding_service import EmbeddingService


def test_f2_7_ocr_pipeline_default_skips_docling_stub():
    pipeline = OCRPipeline()
    assert len(pipeline.engines) == 1
    assert isinstance(pipeline.engines[0], TesseractOCREngine)


@pytest.mark.asyncio
async def test_f2_2_storage_provider_factory_used_across_services(monkeypatch):
    monkeypatch.setenv("STORAGE_PROVIDER", "s3")
    monkeypatch.setenv("S3_BUCKET_NAME", "test-bucket")

    with patch("backend.document.storage.cloud.aioboto3", MagicMock()), \
         patch("backend.document.storage.cloud.Config", MagicMock()):
        doc_svc = DocumentService()
        chunk_svc = ChunkingService()
        assert isinstance(doc_svc.storage, S3StorageProvider)
        assert isinstance(chunk_svc.storage, S3StorageProvider)

    storage_obj = MagicMock(
        provider="s3",
        bucket_or_container="test-bucket",
        object_key="documents/t1/doc1/v1/original/a.pdf",
        file_size_bytes=123,
    )
    res = StoragePreflightValidator.validate(storage_obj)
    assert res.is_valid is True
    assert res.storage_provider == "s3"


def test_f2_4_process_document_job_signature_accepts_single_job_id():
    sig = inspect.signature(process_document_job)
    params = list(sig.parameters.keys())
    assert params == ["job_id"]


@pytest.mark.asyncio
async def test_f2_1_and_f2_5_embedding_commits_before_publish_and_per_batch():
    job_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())

    job = EmbeddingJob(
        id=job_id,
        tenant_id=tenant_id,
        document_id=doc_id,
        document_version_id=ver_id,
        provider="local",
        model_name="all-MiniLM-L6-v2",
        status="PENDING",
        total_chunks=2,
        processed_chunks=0,
        failed_chunks=0,
        total_tokens_consumed=0,
    )

    chunk1 = MagicMock(id=uuid.uuid4(), content="hello", content_hash="h1")
    chunk2 = MagicMock(id=uuid.uuid4(), content="world", content_hash="h2")

    call_order = []
    mock_session = MagicMock()

    async def record_commit():
        call_order.append("commit")

    mock_session.commit = AsyncMock(side_effect=record_commit)

    mock_repo = MagicMock()
    mock_repo.session = mock_session
    mock_repo.get_job_by_id_and_tenant = AsyncMock(return_value=job)
    mock_repo.update_job_progress = AsyncMock(return_value=job)
    mock_repo.get_unembedded_chunks = AsyncMock(side_effect=[[chunk1], [chunk2], []])
    mock_repo.get_existing_embeddings_by_hashes = AsyncMock(return_value={})
    mock_repo.bulk_insert_chunk_embeddings = AsyncMock()
    mock_repo.mark_chunks_as_embedded = AsyncMock()

    mock_dispatcher = MagicMock()

    async def record_publish(evt):
        call_order.append(f"publish:{evt.event_type}")

    mock_dispatcher.publish = AsyncMock(side_effect=record_publish)

    mock_manager = MagicMock()
    mock_manager.dimension = 384
    mock_manager.vectorize_batch = AsyncMock(
        return_value=EmbeddingBatchResult(embeddings=[[0.1] * 384], tokens_consumed=5, provider_metadata={})
    )

    service = EmbeddingService(repository=mock_repo, event_dispatcher=mock_dispatcher)

    with patch("backend.modules.embedding.services.embedding_service.EmbeddingManager", return_value=mock_manager), \
         patch("backend.cache.locks.acquire_lock") as mock_lock, \
         patch("backend.cache.rate_limit.RateLimiter.check_limit", new_callable=AsyncMock), \
         patch("backend.modules.analytics.services.quota.QuotaGovernor.check_quota", new_callable=AsyncMock, return_value=(False, 0, 1000, True)), \
         patch("backend.modules.analytics.services.quota.QuotaGovernor.record_token_usage", new_callable=AsyncMock):
        mock_lock.return_value.__aenter__ = AsyncMock()
        mock_lock.return_value.__aexit__ = AsyncMock()
        await service.process_embedding_batch(job_id=job_id, tenant_id=tenant_id, batch_size=1)

    # Verify per-batch commits + final commit strictly before EMBEDDING_COMPLETED publish
    assert f"publish:{EventType.EMBEDDING_COMPLETED}" in call_order
    pub_idx = call_order.index(f"publish:{EventType.EMBEDDING_COMPLETED}")
    assert call_order[pub_idx - 1] == "commit"
    assert call_order.count("commit") == 3


@pytest.mark.asyncio
async def test_retry_job_raises_503_on_celery_dispatch_failure():
    from fastapi import HTTPException
    from backend.document.api.v1.jobs import retry_job, RetryJobRequest
    from backend.core.auth.context import UserContext

    job_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    mock_job = MagicMock(id=job_id, status="FAILED", dispatch_state="PENDING_DISPATCH", dispatched_at=None)
    mock_session = AsyncMock()
    user = UserContext(id=uuid.uuid4(), tenant_id=str(ws_id), role="admin", email="a@b.com")

    with patch("backend.document.api.v1.jobs.require_workspace_admin_or_owner", new=AsyncMock()), \
         patch("backend.document.api.v1.jobs.JobRepository") as mock_job_repo_cls, \
         patch("backend.document.api.v1.jobs.FailedJobRepository") as mock_failed_cls, \
         patch("backend.document.api.v1.jobs.JobAuditRepository") as mock_audit_cls, \
         patch("backend.document.workers.ingestion.process_document_job") as mock_task:
        mock_job_repo = AsyncMock()
        mock_job_repo.get_by_id = AsyncMock(return_value=mock_job)
        mock_job_repo.reset_job_for_retry = AsyncMock(return_value=mock_job)
        mock_job_repo_cls.return_value = mock_job_repo
        mock_failed_cls.return_value = AsyncMock()
        mock_audit_cls.return_value = AsyncMock()
        mock_task.apply_async.side_effect = RuntimeError("broker down")

        with pytest.raises(HTTPException) as exc_info:
            await retry_job(
                workspace_id=ws_id,
                job_id=job_id,
                request=RetryJobRequest(),
                current_user=user,
                session=mock_session,
            )
    assert exc_info.value.status_code == 503
    assert mock_job.dispatch_state == "FAILED_DISPATCH"
    assert mock_session.commit.await_count == 2


@pytest.mark.asyncio
async def test_retry_job_succeeds_and_marks_dispatched():
    from backend.document.api.v1.jobs import retry_job, RetryJobRequest
    from backend.core.auth.context import UserContext

    job_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    mock_job = MagicMock(id=job_id, status="FAILED", dispatch_state="FAILED_DISPATCH", dispatched_at=None)
    mock_session = AsyncMock()
    user = UserContext(id=uuid.uuid4(), tenant_id=str(ws_id), role="admin", email="a@b.com")

    with patch("backend.document.api.v1.jobs.require_workspace_admin_or_owner", new=AsyncMock()), \
         patch("backend.document.api.v1.jobs.JobRepository") as mock_job_repo_cls, \
         patch("backend.document.api.v1.jobs.FailedJobRepository") as mock_failed_cls, \
         patch("backend.document.api.v1.jobs.JobAuditRepository") as mock_audit_cls, \
         patch("backend.document.workers.ingestion.process_document_job") as mock_task:
        mock_job_repo = AsyncMock()
        mock_job_repo.get_by_id = AsyncMock(return_value=mock_job)
        mock_job_repo.reset_job_for_retry = AsyncMock(return_value=mock_job)
        mock_job_repo_cls.return_value = mock_job_repo
        mock_failed_cls.return_value = AsyncMock()
        mock_audit_cls.return_value = AsyncMock()
        mock_task.apply_async.return_value = MagicMock(id="celery-task-1")

        res = await retry_job(
            workspace_id=ws_id,
            job_id=job_id,
            request=RetryJobRequest(),
            current_user=user,
            session=mock_session,
        )
    assert res["job_id"] == str(job_id)
    assert mock_job.dispatch_state == "DISPATCHED"
    assert mock_job.celery_task_id == "celery-task-1"


@pytest.mark.asyncio
async def test_bulk_retry_dlq_jobs_raises_503_on_celery_dispatch_failure():
    from fastapi import HTTPException
    from backend.document.api.v1.jobs import bulk_retry_dlq_jobs, BulkRetryRequest
    from backend.core.auth.context import UserContext

    job_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    mock_job = MagicMock(id=job_id, status="DLQ", dispatch_state="PENDING_DISPATCH", dispatched_at=None)
    mock_session = AsyncMock()
    user = UserContext(id=uuid.uuid4(), tenant_id=str(ws_id), role="admin", email="a@b.com")

    with patch("backend.document.api.v1.jobs.require_workspace_admin_or_owner", new=AsyncMock()), \
         patch("backend.document.api.v1.jobs.JobRepository") as mock_job_repo_cls, \
         patch("backend.document.api.v1.jobs.FailedJobRepository") as mock_failed_cls, \
         patch("backend.document.api.v1.jobs.JobAuditRepository") as mock_audit_cls, \
         patch("backend.document.workers.ingestion.process_document_job") as mock_task:
        mock_job_repo = AsyncMock()
        mock_job_repo.get_by_id = AsyncMock(return_value=mock_job)
        mock_job_repo.reset_job_for_retry = AsyncMock(return_value=mock_job)
        mock_job_repo_cls.return_value = mock_job_repo
        mock_failed_cls.return_value = AsyncMock()
        mock_audit_cls.return_value = AsyncMock()
        mock_task.apply_async.side_effect = RuntimeError("broker down")

        with pytest.raises(HTTPException) as exc_info:
            await bulk_retry_dlq_jobs(
                workspace_id=ws_id,
                request=BulkRetryRequest(job_ids=[job_id]),
                current_user=user,
                session=mock_session,
            )
    assert exc_info.value.status_code == 503
    assert mock_job.dispatch_state == "FAILED_DISPATCH"


@pytest.mark.asyncio
async def test_s3_object_created_clears_dedup_key_on_dispatch_failure_and_recovers():
    from backend.document.services.s3_event_service import S3EventService
    from backend.document.schemas.errors import DocumentDomainException, DocumentErrorCode

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    object_key = f"documents/t1/{doc_id}/v1/original/test.pdf"
    mock_doc = MagicMock(id=doc_id, tenant_id="t1")
    mock_job = MagicMock(id=job_id, status="QUEUED", dispatch_state="PENDING_DISPATCH", dispatched_at=None)

    doc_repo = AsyncMock()
    doc_repo.get_by_id = AsyncMock(return_value=mock_doc)
    job_svc = AsyncMock()
    job_svc.enqueue_job = AsyncMock(return_value=mock_job)

    dedup_store: set[str] = set()
    mock_redis = AsyncMock()

    async def fake_set(key, val, nx=False, ex=None):
        if nx and key in dedup_store:
            return False
        dedup_store.add(key)
        return True

    async def fake_delete(key):
        dedup_store.discard(key)
        return 1

    mock_redis.set = AsyncMock(side_effect=fake_set)
    mock_redis.delete = AsyncMock(side_effect=fake_delete)

    svc = S3EventService(
        document_repo=doc_repo,
        job_repo=AsyncMock(),
        event_repo=AsyncMock(),
        job_service=job_svc,
        storage_provider=MagicMock(),
        redis_client=mock_redis,
    )

    with patch("backend.document.workers.ingestion.process_document_job") as mock_task:
        mock_task.apply_async.side_effect = [RuntimeError("broker down"), MagicMock(id="task-ok")]

        with pytest.raises(DocumentDomainException) as exc_info:
            await svc.handle_s3_object_created(
                bucket="b",
                object_key=object_key,
                etag="etag-1",
                size_bytes=123,
                session=AsyncMock(),
            )
        assert exc_info.value.code == DocumentErrorCode.SYS_002
        assert mock_job.dispatch_state == "FAILED_DISPATCH"
        assert f"s3_event:b:{object_key}:etag-1" not in dedup_store

        # Retry with same S3 event must recover instead of returning duplicate_ignored
        res = await svc.handle_s3_object_created(
            bucket="b",
            object_key=object_key,
            etag="etag-1",
            size_bytes=123,
            session=AsyncMock(),
        )
    assert res["status"] == "triggered"
    assert mock_job.dispatch_state == "DISPATCHED"


@pytest.mark.asyncio
async def test_s3_event_service_raises_on_celery_dispatch_failure():
    from backend.document.services.s3_event_service import S3EventService
    from backend.document.schemas.errors import DocumentDomainException, DocumentErrorCode

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    mock_doc = MagicMock(id=doc_id, tenant_id="t1")
    mock_job = MagicMock(id=job_id, status="QUEUED", dispatch_state="PENDING_DISPATCH", dispatched_at=None)
    doc_repo = AsyncMock()
    doc_repo.get_by_id = AsyncMock(return_value=mock_doc)
    job_svc = AsyncMock()
    job_svc.enqueue_job = AsyncMock(return_value=mock_job)
    svc = S3EventService(
        document_repo=doc_repo,
        job_repo=AsyncMock(),
        event_repo=AsyncMock(),
        job_service=job_svc,
        storage_provider=MagicMock(),
        redis_client=AsyncMock(),
    )

    with patch("backend.document.workers.ingestion.process_document_job") as mock_task:
        mock_task.apply_async.side_effect = RuntimeError("broker down")
        with pytest.raises(DocumentDomainException) as exc_info:
            await svc.handle_client_upload_complete(document_id=doc_id, tenant_id="t1", session=AsyncMock())
    assert exc_info.value.code == DocumentErrorCode.SYS_002
    assert mock_job.dispatch_state == "FAILED_DISPATCH"
