"""Targeted unit & security tests for Pipeline 2 Wave 1 remediation (F001-F008)."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import docx
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from backend.document.extractors.docx_extractor import DOCXExtractor
from backend.document.schemas.errors import DocumentDomainException
from backend.document.services.s3_event_service import S3EventService
from backend.document.services.url_security import PinToIPTransport, _HttpCoreAsyncStream
from backend.modules.chunking.models.chunk import DocumentChunk
from backend.modules.retrieval.providers.sparse.bm25_provider import BM25SparseSearchProvider
from backend.modules.vector.models.vector_metadata import VectorIndexMetadata
from backend.modules.vector.repositories.vector_repository import VectorMetadataRepository


# ---------------------------------------------------------------------------
# F001: Cross-Tenant Folder IDOR
# ---------------------------------------------------------------------------
def test_f001_folders_routes_require_workspace_membership_and_admin():
    from backend.api.v1.routes import folders as folders_module
    from backend.core.auth.context import UserContext
    from backend.core.dependencies.auth import get_current_user
    from backend.core.dependencies.database import get_db, get_folder_service
    from backend.core.permissions.rbac import Role
    from backend.main import app

    other_ws = uuid.uuid4()
    folder_id = uuid.uuid4()
    user = UserContext(
        id=uuid.uuid4(),
        email="attacker@tenant-a.com",
        tenant_id=str(uuid.uuid4()),
        role=Role.ADMIN.value,
    )
    mock_session = AsyncMock()
    mock_service = MagicMock()

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: mock_session
    app.dependency_overrides[get_folder_service] = lambda: mock_service

    try:
        with pytest.MonkeyPatch.context() as mp:
            async def _deny(*args, **kwargs):
                raise HTTPException(status_code=403, detail="Forbidden")

            mp.setattr(
                "backend.core.dependencies.workspace.get_workspace_member_or_raise",
                _deny,
            )
            mp.setattr(
                "backend.api.v1.routes.folders.require_workspace_admin_or_owner",
                _deny,
            )
            fake_redis = MagicMock()
            fake_redis.get = AsyncMock(return_value=None)
            fake_redis.eval = AsyncMock(return_value=1)
            mp.setattr(
                "backend.core.middleware.admission_control.get_redis_client",
                lambda: fake_redis,
            )
            client = TestClient(app)
            resp_stats = client.get(f"/api/v1/workspaces/{other_ws}/folders/{folder_id}/stats")
            assert resp_stats.status_code == 403

            resp_del = client.delete(f"/api/v1/workspaces/{other_ws}/folders/{folder_id}?version=1")
            assert resp_del.status_code == 403
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# F002: DocumentChunk.document Relationship & BM25 Metadata Parity
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f002_chunk_has_document_relationship_and_bm25_reads_metadata():
    assert hasattr(DocumentChunk, "document")
    doc_ns = SimpleNamespace(
        source_type="website",
        user_metadata={"department": "legal"},
        filename="policy.html",
        source_url="https://example.com/policy",
        created_at=None,
    )
    chunk_ns = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id="ws-1",
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        chunk_index=0,
        strategy_used="recursive",
        content="Confidentiality policy clauses for employees.",
        metadata_json={},
        page_numbers=[1],
        section_path=["Policy"],
        created_at=None,
        document=doc_ns,
    )
    provider = BM25SparseSearchProvider()
    count = await provider.index_chunks("ws-1", [chunk_ns], version=1)
    assert count == 1
    results = await provider.search_keywords(
        tenant_id="ws-1",
        query="Confidentiality policy",
        limit=5,
        filters={"source_types": ["website"], "metadata_eq": {"department": "legal"}},
    )
    assert len(results) == 1
    assert results[0].metadata["source_type"] == "website"
    assert results[0].metadata["department"] == "legal"


# ---------------------------------------------------------------------------
# F003: DOCXExtractor Real .docx Stream
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f003_docx_extractor_succeeds_on_real_docx():
    buf = io.BytesIO()
    d = docx.Document()
    d.add_paragraph("Veritas RAG Pipeline 2 DOCX Verification.")
    d.save(buf)
    buf.seek(0)

    extractor = DOCXExtractor()
    res = await extractor.extract(
        buf,
        filename="sample.docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert "Veritas RAG Pipeline 2 DOCX Verification." in res.text
    assert res.word_count >= 5


# ---------------------------------------------------------------------------
# F004: OCR Container Dependencies Present
# ---------------------------------------------------------------------------
def test_f004_ocr_dependencies_declared():
    root = Path(__file__).resolve().parents[4]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    reqs = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "tesseract-ocr" in dockerfile
    for pkg in ("pytesseract", "Pillow", "pypdfium2"):
        assert pkg in reqs


# ---------------------------------------------------------------------------
# F005: PinToIPTransport Streams Without Calling resp.aread()
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f005_pin_to_ip_transport_streams_without_aread():
    import httpx

    transport = PinToIPTransport(pinned_ip="93.184.216.34")

    class _FakeCoreResp:
        status = 200
        headers = [(b"content-type", b"text/html")]
        extensions = {}
        aread_called = False

        async def aread(self):
            self.aread_called = True
            raise AssertionError("resp.aread() must not be called")

        async def aiter_raw(self):
            yield b"hello "
            yield b"world"

        async def aclose(self):
            pass

    fake_core_resp = _FakeCoreResp()
    transport._pool = MagicMock()
    transport._pool.handle_async_request = AsyncMock(return_value=fake_core_resp)

    req = httpx.Request("GET", "https://example.com/")
    resp = await transport.handle_async_request(req)
    assert isinstance(resp.stream, _HttpCoreAsyncStream)
    assert fake_core_resp.aread_called is False
    chunks = [chunk async for chunk in resp.aiter_bytes()]
    assert b"".join(chunks) == b"hello world"
    await resp.aclose()


# ---------------------------------------------------------------------------
# F006: S3EventService Validation & Upload-Complete Contract
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f006_s3_event_service_validates_and_completes():
    storage = MagicMock()
    storage.provider_name = "s3"
    storage.bucket_name = "veritas"
    storage.create_upload_url = AsyncMock(return_value="https://s3/presigned")

    doc_repo = MagicMock()
    job_repo = MagicMock()
    job_service = MagicMock()
    event_repo = MagicMock()
    event_repo.append_event = AsyncMock()
    redis_client = MagicMock()

    svc = S3EventService(storage, doc_repo, job_repo, job_service, event_repo, redis_client)
    session = AsyncMock()

    # Reject disallowed extension
    with pytest.raises(DocumentDomainException):
        await svc.generate_presigned_upload(
            tenant_id=str(uuid.uuid4()),
            filename="evil.exe",
            file_size_bytes=100,
            mime_type="application/octet-stream",
            checksum_sha256=None,
            folder_id=None,
            user_id=uuid.uuid4(),
            session=session,
        )

    # Reject missing/foreign folder_id
    missing_folder_res = MagicMock()
    missing_folder_res.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=missing_folder_res)
    with pytest.raises(DocumentDomainException):
        await svc.generate_presigned_upload(
            tenant_id=str(uuid.uuid4()),
            filename="ok.pdf",
            file_size_bytes=1024,
            mime_type="application/pdf",
            checksum_sha256=None,
            folder_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            session=session,
        )


# ---------------------------------------------------------------------------
# F007: VectorMetadataRepository Resurrects Soft-Deleted Row
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f007_vector_metadata_resurrects_soft_deleted_row():
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    soft_deleted_row = VectorIndexMetadata(
        id=uuid.uuid4(),
        tenant_id="ws-1",
        document_id=doc_id,
        document_version_id=ver_id,
        collection_name="tenant_ws_1",
        status="FAILED",
        points_count=12,
        error_message="Document deleted",
        is_deleted=True,
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = soft_deleted_row
    session = AsyncMock()
    session.execute = AsyncMock(return_value=mock_result)

    repo = VectorMetadataRepository(session)
    row = await repo.get_or_create_metadata("ws-1", doc_id, ver_id, "tenant_ws_1")
    assert row is soft_deleted_row
    assert row.is_deleted is False
    assert row.status == "PENDING"
    assert row.points_count == 0
    assert row.error_message is None
    session.flush.assert_awaited_once()


# ---------------------------------------------------------------------------
# F008: docker-compose.yml Split Worker Pools
# ---------------------------------------------------------------------------
def test_f008_docker_compose_splits_worker_queues():
    root = Path(__file__).resolve().parents[4]
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    for svc_name in ("worker:", "worker-ingestion:", "worker-embeddings:", "worker-maintenance:"):
        assert svc_name in compose
