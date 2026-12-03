"""Focused regression tests for Stage B remediation (DB-001..004, P2-AUD-001, SEC-AUD-01..02, P3-AUD-001..004, INT-001..003)."""

from datetime import datetime, timezone
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, status
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user, get_optional_user
from backend.core.dependencies.database import get_db
from backend.core.exceptions.auth import AuthenticationException, InsufficientRoleException
from backend.core.permissions.rbac import Role
import backend.document.models.document  # noqa: F401 - register Document mapper for standalone runs
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember
from backend.modules.embedding.models.chunk_embedding import ChunkEmbedding
from backend.modules.embedding.repositories.embedding_repository import EmbeddingRepository
from backend.modules.retrieval.api.dependencies import (
    get_retrieval_orchestrator,
    get_retrieval_repository,
    get_sparse_index_manager,
)
from backend.modules.retrieval.api.routes import router as retrieval_router
from backend.modules.retrieval.providers.sparse.bm25_provider import _TenantBM25Index
from backend.modules.retrieval.schemas.retrieval_dto import CandidatePointDTO, SearchRequestDTO


# ==============================================================================
# DB-001: EmbeddingRepository PostgreSQL bulk upsert matches ChunkEmbedding ORM
# ==============================================================================


@pytest.mark.asyncio
async def test_db001_embedding_repo_postgres_bulk_upsert_compiles_cleanly():
    mock_session = AsyncMock()
    mock_session.bind = MagicMock()
    mock_session.bind.dialect = postgresql.dialect()
    executed_stmts = []

    async def _capture_execute(stmt):
        executed_stmts.append(stmt)
        return MagicMock()

    mock_session.execute.side_effect = _capture_execute

    repo = EmbeddingRepository(mock_session)
    rec = ChunkEmbedding(
        id=uuid.uuid4(),
        tenant_id=str(uuid.uuid4()),
        document_version_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        content_hash="abc123",
        provider="local",
        model_name="all-MiniLM-L6-v2",
        dimension=384,
        embedding_vector=[0.1] * 384,
    )
    count = await repo.bulk_insert_chunk_embeddings([rec])
    assert count == 1
    assert len(executed_stmts) == 1
    sql_str = str(executed_stmts[0].compile(dialect=postgresql.dialect()))
    assert "INSERT INTO chunk_embeddings" in sql_str
    assert "document_id" not in sql_str
    assert "token_count" not in sql_str


# ==============================================================================
# P2-AUD-001: SSRFSafeUrlValidator.resolve_all_ips has asyncio imported
# ==============================================================================


@pytest.mark.asyncio
async def test_p2_aud_001_resolve_all_ips_uses_asyncio_gather():
    import ipaddress
    from backend.document.services.url_security import SSRFSafeUrlValidator

    fake_a = [MagicMock(address="93.184.216.34")]
    fake_aaaa = []
    with patch("dns.asyncresolver.Resolver") as mock_resolver_cls:
        resolver_inst = mock_resolver_cls.return_value
        resolver_inst.resolve = AsyncMock(side_effect=[fake_a, fake_aaaa])
        ips = await SSRFSafeUrlValidator.resolve_all_ips("example.com")
    assert ipaddress.ip_address("93.184.216.34") in ips


# ==============================================================================
# SEC-AUD-01 & SEC-AUD-02: Retrieval API routes enforce RBAC + live membership
# ==============================================================================


def _build_retrieval_app() -> FastAPI:
    app = FastAPI()

    @app.exception_handler(InsufficientRoleException)
    async def _role_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})

    @app.exception_handler(AuthenticationException)
    async def _auth_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(exc)})

    app.dependency_overrides[get_db] = lambda: AsyncMock()

    mock_orch = MagicMock()
    mock_orch.execute_hybrid_search = AsyncMock(
        return_value={
            "query_text": "q",
            "tenant_id": str(uuid.uuid4()),
            "correlation_id": "c1",
            "top_k_requested": 5,
            "dense_candidates_count": 0,
            "sparse_candidates_count": 0,
            "unique_candidates_merged": 0,
            "final_evidence": [],
            "stage_latencies": {"total_ms": 1.0},
        }
    )
    mock_orch.execute_sandbox_search = AsyncMock(
        return_value={
            "query_text": "q",
            "tenant_id": str(uuid.uuid4()),
            "correlation_id": "c1",
            "dense_results": [],
            "sparse_results": [],
            "rrf_merged_results": [],
            "final_reranked_results": [],
            "stage_latencies": {"total_ms": 1.0},
        }
    )
    app.dependency_overrides[get_retrieval_orchestrator] = lambda: mock_orch

    mock_repo = MagicMock()
    mock_repo.get_tenant_metrics = AsyncMock(
        return_value={
            "tenant_id": str(uuid.uuid4()),
            "total_queries": 0,
            "p95_latency_ms": 0.0,
            "avg_dense_candidates": 0.0,
            "avg_sparse_candidates": 0.0,
        }
    )
    mock_repo.get_query_history = AsyncMock(return_value=[])
    app.dependency_overrides[get_retrieval_repository] = lambda: mock_repo

    mock_bm25 = MagicMock()
    mock_bm25.rebuild_index = AsyncMock(return_value=0)
    mock_bm25.get_status = MagicMock(return_value={"status": "ready"})
    app.dependency_overrides[get_sparse_index_manager] = lambda: mock_bm25

    app.include_router(retrieval_router, prefix="/api/v1")
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,payload,is_admin_route",
    [
        ("POST", "/api/v1/retrieval/search", {"query": "test"}, False),
        ("POST", "/api/v1/retrieval/sandbox", {"query": "test"}, False),
        ("GET", "/api/v1/retrieval/metrics", None, False),
        ("GET", "/api/v1/retrieval/history", None, False),
        ("POST", "/api/v1/retrieval/bm25/reindex", None, True),
        ("GET", "/api/v1/retrieval/bm25/status", None, True),
    ],
)
async def test_sec_aud_01_02_retrieval_routes_enforce_auth_role_and_membership(method, path, payload, is_admin_route):
    app = _build_retrieval_app()
    ws_id = uuid.uuid4()
    kwargs = {"json": payload} if payload else {}

    with patch("backend.cache.rate_limit.RateLimiter.check_limit", new_callable=AsyncMock, return_value={"current": 1, "limit": 60, "remaining": 59, "reset_seconds": 60}):
        # 1. Unauthenticated -> 401
        def _unauth():
            raise AuthenticationException("Not authenticated")

        app.dependency_overrides[get_current_user] = _unauth
        app.dependency_overrides[get_optional_user] = lambda: None
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.request(method, path, **kwargs)).status_code == 401

        # 2. Malformed tenant_id -> 403 (fail-closed)
        bad_user = UserContext(id=uuid.uuid4(), email="u@test.com", role=Role.ADMIN.value, workspace_id=None, tenant_id="bad-tenant")
        app.dependency_overrides[get_current_user] = lambda: bad_user
        app.dependency_overrides[get_optional_user] = lambda: bad_user
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.request(method, path, **kwargs)).status_code == 403

        # 3. Revoked / non-member -> 403
        revoked = UserContext(id=uuid.uuid4(), email="u@test.com", role=Role.ADMIN.value, workspace_id=ws_id, tenant_id=str(ws_id))
        app.dependency_overrides[get_current_user] = lambda: revoked
        app.dependency_overrides[get_optional_user] = lambda: revoked
        with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=None):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.request(method, path, **kwargs)).status_code == 403

        # 4. Non-admin VIEWER on admin routes -> 403; on read routes -> 200
        viewer = UserContext(id=uuid.uuid4(), email="v@test.com", role=Role.VIEWER.value, workspace_id=ws_id, tenant_id=str(ws_id))
        app.dependency_overrides[get_current_user] = lambda: viewer
        app.dependency_overrides[get_optional_user] = lambda: viewer
        viewer_member = WorkspaceMember(id=uuid.uuid4(), workspace_id=ws_id, user_id=viewer.id, role="VIEWER", status=MemberStatus.ACTIVE.value, is_deleted=False)
        with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=viewer_member):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                resp = await client.request(method, path, **kwargs)
                assert resp.status_code == (403 if is_admin_route else 200)


# ==============================================================================
# DB-004: rls_session uses parameterized set_config
# ==============================================================================


@pytest.mark.asyncio
async def test_db004_rls_session_uses_parameterized_set_config():
    from backend.database.session import rls_session

    mock_session = AsyncMock()
    mock_factory = MagicMock()
    mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_factory.return_value.__aexit__ = AsyncMock(return_value=None)

    tenant_val = "ws-123'; DROP TABLE users;--"
    with patch("backend.database.session.get_session_factory", return_value=mock_factory):
        async with rls_session(tenant_val) as sess:
            assert sess is mock_session

    sql_arg, params_arg = mock_session.execute.call_args.args
    assert "set_config('app.current_tenant_id', :tenant_id, true)" in str(sql_arg)
    assert params_arg == {"tenant_id": tenant_val}


# ==============================================================================
# P3-AUD-002: BM25 naive/aware datetime comparison & Qdrant empty list filter
# ==============================================================================


def test_p3_aud_002_bm25_matches_filters_normalizes_naive_and_aware_datetimes():
    doc_info = {"metadata": {"source_type": "pdf", "created_at": datetime(2026, 5, 1, 12, 0, 0)}}
    filters = {
        "date_range": {
            "start": datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
            "end": datetime(2026, 5, 2, 0, 0, 0, tzinfo=timezone.utc),
        }
    }
    assert _TenantBM25Index._matches_filters(doc_info, filters) is True


def test_p3_aud_002_qdrant_empty_allowlist_produces_unsatisfiable_condition():
    from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider

    conds = QdrantVectorDBProvider._build_filter_conditions("t1", {"document_ids": []})
    assert conds
    assert any(c.match.value == "__never_match_empty_filter__" for c in conds if hasattr(c.match, "value"))


# ==============================================================================
# P3-AUD-001: Valid active near-duplicate chunk survives when stale chunk ranks higher
# ==============================================================================


@pytest.mark.asyncio
async def test_p3_aud_001_valid_chunk_not_evicted_by_stale_near_duplicate():
    from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator

    stale_id = uuid.uuid4()
    valid_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()

    stale_c = CandidatePointDTO(
        chunk_id=stale_id, document_id=doc_id, document_version_id=uuid.uuid4(),
        tenant_id="t1", content="Veritas RAG security architecture overview", score=0.95, source="dense", rank=1,
    )
    valid_c = CandidatePointDTO(
        chunk_id=valid_id, document_id=doc_id, document_version_id=ver_id,
        tenant_id="t1", content="Veritas RAG security architecture overview", score=0.80, source="dense", rank=2,
    )

    mock_repo = MagicMock()
    mock_repo.validate_active_candidates = AsyncMock(return_value={(valid_id, doc_id, ver_id)})
    mock_repo.log_query_execution = AsyncMock()
    mock_rerank = MagicMock()
    mock_rerank.rerank = AsyncMock(side_effect=lambda query, candidates, top_k: candidates[:top_k])

    orch = RetrievalOrchestrator(
        embedding_provider=MagicMock(),
        vector_provider=MagicMock(),
        sparse_provider=MagicMock(),
        reranker_provider=mock_rerank,
        repository=mock_repo,
    )
    with patch.object(orch, "_execute_dense_stage", new_callable=AsyncMock, return_value=([stale_c, valid_c], 1.0)), \
         patch.object(orch, "_execute_sparse_stage", new_callable=AsyncMock, return_value=([], 1.0)), \
         patch.object(orch, "_log_and_emit", new_callable=AsyncMock):
        res = await orch.execute_hybrid_search(SearchRequestDTO(query="security", top_k=5), tenant_id="t1", correlation_id="c1")

    assert len(res.final_evidence) == 1
    assert res.final_evidence[0].chunk_id == valid_id


# ==============================================================================
# INT-002 & DB-003: Pipeline listeners guard archived/deleted docs and None version
# ==============================================================================


@pytest.mark.asyncio
async def test_int002_and_db003_listeners_guard_archived_and_missing_version():
    from types import SimpleNamespace
    from backend.document.models.status import DocumentStatus
    from backend.tasks.listeners import handle_document_processed, handle_vector_sync_completed

    # 1. Archived document is skipped in handle_document_processed
    archived_doc = SimpleNamespace(
        id=uuid.uuid4(), tenant_id="t1", is_deleted=False, status=DocumentStatus.ARCHIVED, latest_version_id=uuid.uuid4()
    )
    mock_session = AsyncMock()
    mock_session.get = AsyncMock(return_value=archived_doc)
    mock_factory = MagicMock()
    mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_factory.return_value.__aexit__ = AsyncMock(return_value=None)

    ev = SimpleNamespace(event_id="e1", data={"document_id": str(archived_doc.id)}, payload=None, document_id=str(archived_doc.id))
    with patch("backend.database.engine.get_session_factory", return_value=mock_factory), \
         patch("backend.modules.chunking.workers.tasks.process_document_chunking_task.apply_async") as mock_delay:
        await handle_document_processed(ev)
    mock_delay.assert_not_called()

    # 2. Missing target_ver_id records MISSING_VERSION_ID instead of dispatching "None"
    no_ver_doc = SimpleNamespace(
        id=uuid.uuid4(), tenant_id="t1", is_deleted=False, status=DocumentStatus.PROCESSED, latest_version_id=None
    )
    mock_session.get = AsyncMock(return_value=no_ver_doc)
    with patch("backend.database.engine.get_session_factory", return_value=mock_factory), \
         patch("backend.modules.chunking.workers.tasks.process_document_chunking_task.apply_async") as mock_delay, \
         patch("backend.document.services.failure_service.PipelineFailureSynchronizer.record_pipeline_failure", new_callable=AsyncMock) as mock_rec:
        await handle_document_processed(ev)
    mock_delay.assert_not_called()
    assert mock_rec.await_args.kwargs["error_code"] == "MISSING_VERSION_ID"

    # 3. Archived document is skipped in handle_vector_sync_completed (not resurrected to READY)
    mock_exec_res = MagicMock()
    mock_exec_res.scalar_one_or_none.return_value = archived_doc
    mock_session.execute = AsyncMock(return_value=mock_exec_res)
    with patch("backend.database.engine.get_session_factory", return_value=mock_factory):
        await handle_vector_sync_completed(ev)
    assert archived_doc.status == DocumentStatus.ARCHIVED


# ==============================================================================
# INT-003: StreamingGroundedGenerationService flushes trailing citations_delta
# ==============================================================================


@pytest.mark.asyncio
async def test_int003_trailing_citation_buffer_emits_citations_delta():
    from backend.modules.generation.schemas.generation_dto import GenerationRequestDTOv2
    from backend.modules.generation.services.citation_extractor import CitationExtractor
    from backend.modules.generation.services.streaming_generation_service import StreamingGroundedGenerationService
    from backend.modules.retrieval.schemas.retrieval_dto import RankedEvidenceDTO

    async def _fake_stream(*args, **kwargs):
        yield "Answer ["
        yield "1]"

    mock_llm = MagicMock()
    mock_llm.stream = _fake_stream

    svc = StreamingGroundedGenerationService(citation_extractor=CitationExtractor(), llm_provider=mock_llm)
    chunk_dto = RankedEvidenceDTO(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        tenant_id="t1",
        content="Evidence text",
        rrf_score=0.9,
        final_rank=1,
        metadata={"filename": "doc.pdf"},
    )
    req = GenerationRequestDTOv2(
        query="q",
        tenant_id="t1",
        correlation_id="c1",
        evidence_chunks=[chunk_dto],
    )
    chunks = [c async for c in svc.generate_stream(req)]
    flushed = [c for c in chunks if not c.is_final and "1" in c.text_delta]
    assert len(flushed) == 1
    assert len(flushed[0].citations_delta) == 1
    assert flushed[0].citations_delta[0].citation_index == 1


# ==============================================================================
# BL-REL-01: Reliability router enforces RBAC, fail-closed UUID, live membership
# ==============================================================================


def _build_reliability_app() -> FastAPI:
    from backend.modules.reliability.api.dependencies import (
        get_reliability_gateway,
        get_reliability_repository,
    )
    from backend.modules.reliability.api.routes import router as reliability_router

    app = FastAPI()

    @app.exception_handler(InsufficientRoleException)
    async def _role_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})

    @app.exception_handler(AuthenticationException)
    async def _auth_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(exc)})

    app.dependency_overrides[get_db] = lambda: AsyncMock()

    mock_gw = MagicMock()
    mock_gw.circuit_breaker.is_system_target.return_value = False
    mock_gw.execute_reliable_search = AsyncMock(
        return_value={
            "query_text": "q",
            "tenant_id": str(uuid.uuid4()),
            "correlation_id": "c1",
            "final_evidence": [],
            "used_fallback": False,
            "fallback_reason": None,
            "sla_met": True,
            "total_duration_ms": 1.0,
            "circuit_state": "CLOSED",
        }
    )
    mock_gw.get_circuit_breaker_state = AsyncMock(
        return_value={
            "target": "qdrant_hybrid",
            "tenant_id": str(uuid.uuid4()),
            "state": "CLOSED",
            "failure_count": 0,
            "failure_threshold": 5,
            "cooldown_seconds": 30,
        }
    )
    mock_gw.force_reset_circuit_breaker = AsyncMock(return_value=True)
    app.dependency_overrides[get_reliability_gateway] = lambda: mock_gw

    mock_repo = MagicMock()
    mock_repo.get_tenant_sla_summary = AsyncMock(
        return_value={
            "tenant_id": str(uuid.uuid4()),
            "total_requests": 0,
            "sla_met_count": 0,
            "sla_compliance_rate": 1.0,
            "fallback_count": 0,
            "fallback_rate": 0.0,
            "p95_latency_ms": 0.0,
        }
    )
    app.dependency_overrides[get_reliability_repository] = lambda: mock_repo

    app.include_router(reliability_router, prefix="/api/v1")
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,payload,is_admin_route",
    [
        ("POST", "/api/v1/reliability/search", {"query": "test"}, False),
        ("GET", "/api/v1/reliability/sla-summary", None, False),
        ("GET", "/api/v1/reliability/circuit-breakers/qdrant_hybrid", None, True),
        ("POST", "/api/v1/reliability/circuit-breakers/qdrant_hybrid/reset", None, True),
    ],
)
async def test_bl_rel_01_reliability_routes_enforce_auth_role_and_membership(method, path, payload, is_admin_route):
    app = _build_reliability_app()
    ws_id = uuid.uuid4()
    kwargs = {"json": payload} if payload else {}

    # 1. Unauthenticated -> 401
    def _unauth():
        raise AuthenticationException("Not authenticated")

    app.dependency_overrides[get_current_user] = _unauth
    app.dependency_overrides[get_optional_user] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.request(method, path, **kwargs)).status_code == 401

    # 2. Platform diagnostic role -> 403
    diag = UserContext(id=uuid.uuid4(), email="d@test.com", role=Role.PLATFORM_SUPPORT.value, workspace_id=ws_id, tenant_id=str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: diag
    app.dependency_overrides[get_optional_user] = lambda: diag
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.request(method, path, **kwargs)).status_code == 403

    # 3. Malformed tenant UUID -> 403 (fail-closed)
    bad = UserContext(id=uuid.uuid4(), email="b@test.com", role=Role.ADMIN.value, workspace_id=None, tenant_id="not-a-uuid")
    app.dependency_overrides[get_current_user] = lambda: bad
    app.dependency_overrides[get_optional_user] = lambda: bad
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.request(method, path, **kwargs)).status_code == 403

    # 4. Missing / revoked membership -> 403
    revoked = UserContext(id=uuid.uuid4(), email="r@test.com", role=Role.ADMIN.value, workspace_id=ws_id, tenant_id=str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: revoked
    app.dependency_overrides[get_optional_user] = lambda: revoked
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=None):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.request(method, path, **kwargs)).status_code == 403

    # 5. Active VIEWER -> 403 on admin routes, 200 on read routes
    viewer = UserContext(id=uuid.uuid4(), email="v@test.com", role=Role.VIEWER.value, workspace_id=ws_id, tenant_id=str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: viewer
    app.dependency_overrides[get_optional_user] = lambda: viewer
    viewer_mem = WorkspaceMember(id=uuid.uuid4(), workspace_id=ws_id, user_id=viewer.id, role="VIEWER", status=MemberStatus.ACTIVE.value, is_deleted=False)
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=viewer_mem):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.request(method, path, **kwargs)).status_code == (403 if is_admin_route else 200)

    # 6. Active ADMIN -> 200 on all routes
    admin = UserContext(id=uuid.uuid4(), email="a@test.com", role=Role.ADMIN.value, workspace_id=ws_id, tenant_id=str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_optional_user] = lambda: admin
    admin_mem = WorkspaceMember(id=uuid.uuid4(), workspace_id=ws_id, user_id=admin.id, role="ADMIN", status=MemberStatus.ACTIVE.value, is_deleted=False)
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=admin_mem):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.request(method, path, **kwargs)).status_code == 200


# ==============================================================================
# P3 Empty source_types filter preservation in _execute_sparse_stage
# ==============================================================================


@pytest.mark.asyncio
async def test_p3_empty_source_types_preserved_in_sparse_stage():
    from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator

    mock_sparse = MagicMock()
    mock_sparse.search_keywords = AsyncMock(return_value=[])
    orch = RetrievalOrchestrator(
        embedding_provider=MagicMock(),
        vector_provider=MagicMock(),
        sparse_provider=mock_sparse,
        reranker_provider=MagicMock(),
    )

    # 1. Explicitly empty source_types=[] is preserved
    await orch._execute_sparse_stage("query", "t1", limit=10, filters={"source_types": []})
    assert mock_sparse.search_keywords.await_args.kwargs["filters"] == {"source_types": []}

    # 2. Non-empty source_types is preserved
    await orch._execute_sparse_stage("query", "t1", limit=10, filters={"source_types": ["pdf"]})
    assert mock_sparse.search_keywords.await_args.kwargs["filters"] == {"source_types": ["pdf"]}

    # 3. Missing source_types omits key
    await orch._execute_sparse_stage("query", "t1", limit=10, filters={})
    assert "filters" not in mock_sparse.search_keywords.await_args.kwargs
