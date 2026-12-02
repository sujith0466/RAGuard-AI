"""Targeted unit tests for Pipeline 3 Master Implementation Plan (P3-A..P3-E)."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from backend.core.config import get_settings
from backend.modules.embedding.providers.openai_provider import OpenAIEmbeddingProvider
from backend.modules.retrieval.api.dependencies import get_sparse_index_manager
from backend.modules.retrieval.providers.reranker.cohere_reranker import CohereRerankerProvider
from backend.modules.retrieval.providers.reranker.local_reranker import LocalCrossEncoderProvider
from backend.modules.retrieval.providers.sparse.bm25_provider import BM25SparseSearchProvider
from backend.modules.retrieval.schemas.filter_dsl import FilterDSL
from backend.modules.retrieval.schemas.retrieval_dto import (
    CandidatePointDTO,
    RankedEvidenceDTO,
    SearchRequestDTO,
)
from backend.modules.retrieval.services.bm25_manager import SparseIndexManager
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider
from backend.modules.vector.schemas.payload import CollectionConfigDTO
from backend.modules.vector.services.vector_service import VectorStorageService


def _make_chunk(tenant_id: str, doc_id: uuid.UUID, content: str):
    c = MagicMock()
    c.id = uuid.uuid4()
    c.document_id = doc_id
    c.document_version_id = uuid.uuid4()
    c.tenant_id = tenant_id
    c.content = content
    c.chunk_index = 0
    c.strategy_used = "recursive"
    c.token_count = len(content.split())
    c.document = None
    c.metadata_json = None
    c.page_numbers = None
    c.section_path = None
    c.created_at = None
    return c


@pytest.mark.asyncio
async def test_p3_f01_sandbox_fails_closed_and_filters_raw_lists():
    doc_active = uuid.uuid4()
    doc_deleted = uuid.uuid4()
    ver_active = uuid.uuid4()
    ver_deleted = uuid.uuid4()
    c_active = uuid.uuid4()
    c_deleted = uuid.uuid4()

    mock_emb = MagicMock()
    mock_emb.embed_query = AsyncMock(return_value=[0.1] * 384)

    mock_vec = MagicMock()
    mock_vec.search_points = AsyncMock(
        return_value=[
            {
                "point_id": str(c_active),
                "score": 0.9,
                "payload": {
                    "chunk_id": str(c_active),
                    "document_id": str(doc_active),
                    "document_version_id": str(ver_active),
                    "tenant_id": "t1",
                    "content": "active dense content",
                },
            },
            {
                "point_id": str(c_deleted),
                "score": 0.85,
                "payload": {
                    "chunk_id": str(c_deleted),
                    "document_id": str(doc_deleted),
                    "document_version_id": str(ver_deleted),
                    "tenant_id": "t1",
                    "content": "deleted dense content",
                },
            },
        ]
    )

    mock_sparse = MagicMock()
    mock_sparse.search_keywords = AsyncMock(
        return_value=[
            CandidatePointDTO(
                chunk_id=c_deleted,
                document_id=doc_deleted,
                document_version_id=ver_deleted,
                tenant_id="t1",
                content="deleted sparse content",
                score=2.0,
                source="sparse",
                rank=1,
            ),
            CandidatePointDTO(
                chunk_id=c_active,
                document_id=doc_active,
                document_version_id=ver_active,
                tenant_id="t1",
                content="active sparse content",
                score=1.5,
                source="sparse",
                rank=2,
            ),
        ]
    )

    mock_rerank = MagicMock()
    mock_rerank.score_is_logit = True
    mock_rerank.rerank = AsyncMock(side_effect=lambda query, candidates, top_k: candidates[:top_k])

    mock_repo = MagicMock()
    mock_repo.log_query_execution = AsyncMock()
    mock_repo.validate_active_candidates = AsyncMock(
        return_value={(c_active, doc_active, ver_active)}
    )

    orch = RetrievalOrchestrator(
        embedding_provider=mock_emb,
        vector_provider=mock_vec,
        sparse_provider=mock_sparse,
        reranker_provider=mock_rerank,
        repository=mock_repo,
    )

    res = await orch.execute_sandbox_search(SearchRequestDTO(query="test", top_k=5), tenant_id="t1")
    assert [r.chunk_id for r in res.dense_results] == [c_active]
    assert [r.chunk_id for r in res.sparse_results] == [c_active]
    assert [r.chunk_id for r in res.rrf_merged_results] == [c_active]
    assert [r.chunk_id for r in res.final_reranked_results] == [c_active]

    # DB failure must fail closed
    mock_repo.validate_active_candidates = AsyncMock(side_effect=RuntimeError("db down"))
    res_err = await orch.execute_sandbox_search(SearchRequestDTO(query="test", top_k=5), tenant_id="t1")
    assert res_err.dense_results == []
    assert res_err.sparse_results == []
    assert res_err.rrf_merged_results == []
    assert res_err.final_reranked_results == []


@pytest.mark.asyncio
async def test_opt1_dense_stage_executes_single_qdrant_call():
    mock_emb = MagicMock()
    mock_emb.embed_query = AsyncMock(return_value=[0.1] * 384)

    mock_vec = MagicMock()
    # Return exactly limit (10) hits — previously triggered a 2nd offset call
    mock_vec.search_points = AsyncMock(
        return_value=[
            {
                "point_id": str(uuid.uuid4()),
                "score": 0.9,
                "payload": {
                    "document_id": str(uuid.uuid4()),
                    "document_version_id": str(uuid.uuid4()),
                    "tenant_id": "t1",
                    "content": f"chunk {i}",
                },
            }
            for i in range(10)
        ]
    )

    orch = RetrievalOrchestrator(
        embedding_provider=mock_emb,
        vector_provider=mock_vec,
        sparse_provider=MagicMock(),
        reranker_provider=MagicMock(),
    )
    candidates, _ = await orch._execute_dense_stage("test", "t1", "col", limit=10, filters=None)
    assert len(candidates) == 10
    assert mock_vec.search_points.await_count == 1


@pytest.mark.asyncio
async def test_p3_f02_and_opt4_bm25_inverted_index_and_document_ids_filter():
    provider = BM25SparseSearchProvider()
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()
    chunks = [
        _make_chunk("t1", doc_a, "enterprise security audit policy"),
        _make_chunk("t1", doc_b, "enterprise security compliance guide"),
    ]
    await provider.index_chunks("t1", chunks, version=1)

    all_hits = await provider.search_keywords("t1", "enterprise security", limit=10)
    assert len(all_hits) == 2

    filtered_hits = await provider.search_keywords("t1", "enterprise security", limit=10, document_ids={doc_a})
    assert len(filtered_hits) == 1
    assert filtered_hits[0].document_id == doc_a


@pytest.mark.asyncio
async def test_p3_f03_openai_passes_dimensions_for_embedding_3_large():
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.is_error = False
    mock_response.json.return_value = {
        "data": [{"index": 0, "embedding": [0.01] * 1536}],
        "usage": {"total_tokens": 5},
    }
    mock_client = MagicMock()
    mock_client.post = AsyncMock(return_value=mock_response)

    prov = OpenAIEmbeddingProvider(model_name="text-embedding-3-large", api_key="sk-test", http_client=mock_client)
    res = await prov.embed_documents(["hello world"])
    assert len(res.embeddings[0]) == 1536
    sent_payload = mock_client.post.call_args.kwargs["json"]
    assert sent_payload["dimensions"] == 1536


@pytest.mark.asyncio
async def test_p3_f04_singleton_sparse_index_manager_prevents_stampede():
    m1 = get_sparse_index_manager()
    m2 = get_sparse_index_manager()
    assert m1 is m2

    provider = BM25SparseSearchProvider()
    fake_redis = MagicMock()
    fake_redis.get = AsyncMock(return_value="1")
    fake_redis.set = AsyncMock(return_value=True)
    mgr = SparseIndexManager(sparse_provider=provider, redis=fake_redis)

    rebuild_calls = 0

    async def fake_rebuild(tenant_id: str) -> int:
        nonlocal rebuild_calls
        rebuild_calls += 1
        await asyncio.sleep(0.02)
        await provider.index_chunks(tenant_id, [_make_chunk(tenant_id, uuid.uuid4(), "hello")], version=1)
        return 1

    mgr.rebuild_index = fake_rebuild  # type: ignore[method-assign]
    await asyncio.gather(*(mgr.ensure_index("t-stampede") for _ in range(10)))
    assert rebuild_calls == 1


@pytest.mark.asyncio
async def test_p3_f06_and_opt5_reranker_score_calibration_and_default_cap():
    assert get_settings().retrieval.rerank_candidate_cap == 30

    cohere_reranker = CohereRerankerProvider(api_key="test", client=MagicMock())
    assert cohere_reranker.score_is_logit is False
    local_reranker = LocalCrossEncoderProvider()
    assert local_reranker.score_is_logit is True

    orch = RetrievalOrchestrator(
        embedding_provider=MagicMock(),
        vector_provider=MagicMock(),
        sparse_provider=MagicMock(),
        reranker_provider=cohere_reranker,
    )
    ev = RankedEvidenceDTO(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        tenant_id="t1",
        content="text",
        rrf_score=0.016,
        raw_rerank_score=0.95,
        final_rank=1,
    )
    orch._normalize_rerank_scores([ev])
    assert ev.normalized_relevance_score == 0.95


@pytest.mark.asyncio
async def test_opt2_and_opt6_qdrant_init_cache_and_set_payload():
    mock_client = MagicMock()
    mock_client.collection_exists = AsyncMock(return_value=True)
    mock_client.create_payload_index = AsyncMock()
    mock_client.set_payload = AsyncMock(return_value=MagicMock(operation_id=1))

    provider = QdrantVectorDBProvider(client=mock_client)
    cfg = CollectionConfigDTO(collection_name="raguard_knowledge_t1", dimension=384)

    await provider.ensure_collection(cfg)
    await provider.ensure_collection(cfg)
    assert mock_client.collection_exists.await_count == 1

    await provider.create_payload_indexes("raguard_knowledge_t1", ["tenant_id", "created_at"])
    await provider.create_payload_indexes("raguard_knowledge_t1", ["tenant_id", "created_at"])
    assert mock_client.create_payload_index.await_count == 2

    # Reserved keys in metadata_eq are ignored
    conds = provider._build_filter_conditions({"metadata_eq": {"tenant_id": "evil", "dept": "legal"}})
    assert [c.key for c in conds] == ["dept"]

    # OPT-6 sync_metadata uses set_payload_by_filter
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = ["raguard_knowledge_t1"]
    mock_session.execute = AsyncMock(return_value=mock_result)

    svc = VectorStorageService(session=mock_session, provider=provider, dispatcher=MagicMock())
    doc = MagicMock(
        id=uuid.uuid4(),
        tenant_id="t1",
        latest_version_id=uuid.uuid4(),
        user_metadata={"dept": "legal", "tenant_id": "forged"},
    )
    await svc.sync_metadata(doc)
    mock_client.set_payload.assert_awaited_once()
    assert mock_client.set_payload.call_args.kwargs["payload"] == {"dept": "legal"}


@pytest.mark.asyncio
async def test_p3_n02_collection_not_found_returns_empty_without_ret004():
    from backend.modules.vector.schemas.errors import CollectionNotFoundError

    mock_emb = MagicMock()
    mock_emb.embed_query = AsyncMock(return_value=[0.1] * 384)
    mock_vec = MagicMock()
    mock_vec.search_points = AsyncMock(
        side_effect=CollectionNotFoundError("Collection 'raguard_knowledge_t1' not found during point search.")
    )

    orch = RetrievalOrchestrator(
        embedding_provider=mock_emb,
        vector_provider=mock_vec,
        sparse_provider=MagicMock(),
        reranker_provider=MagicMock(),
    )
    candidates, _ = await orch._execute_dense_stage("test", "t1", "raguard_knowledge_t1", limit=10, filters=None)
    assert candidates == []


def test_p3_n03_and_p3_n12_rbac_circuit_breaker_bm25_and_vector_routes():
    from fastapi.testclient import TestClient
    from backend.core.auth.context import UserContext
    from backend.core.dependencies.auth import get_current_user, get_optional_user
    from backend.core.dependencies.database import get_db
    from backend.core.permissions.rbac import Role
    from backend.main import create_app

    app = create_app()
    viewer = UserContext(
        id=uuid.uuid4(),
        email="viewer@example.com",
        role=Role.VIEWER,
        tenant_id=str(uuid.uuid4()),
        is_active=True,
        is_verified=True,
    )
    admin = UserContext(
        id=uuid.uuid4(),
        email="admin@example.com",
        role=Role.ADMIN,
        tenant_id=str(uuid.uuid4()),
        is_active=True,
        is_verified=True,
    )
    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=None)
    mock_redis.incr = AsyncMock(return_value=1)
    mock_redis.decr = AsyncMock(return_value=0)
    mock_redis.expire = AsyncMock(return_value=True)

    app.dependency_overrides[get_db] = lambda: AsyncMock()
    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=mock_redis):
        client = TestClient(app)

        # VIEWER blocked on circuit breaker, bm25/reindex, and vectors/delete
        app.dependency_overrides[get_current_user] = lambda: viewer
        app.dependency_overrides[get_optional_user] = lambda: viewer
        assert client.get("/api/v1/reliability/circuit-breakers/qdrant_hybrid").status_code == 403
        assert client.post("/api/v1/reliability/circuit-breakers/openrouter/reset").status_code == 403
        assert client.post("/api/v1/retrieval/bm25/reindex").status_code == 403
        assert client.delete(f"/api/v1/vectors/document/{uuid.uuid4()}").status_code == 403

        # Tenant ADMIN blocked from resetting global system provider circuit breaker
        app.dependency_overrides[get_current_user] = lambda: admin
        app.dependency_overrides[get_optional_user] = lambda: admin
        with patch("backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=MagicMock(role="ADMIN", status="ACTIVE")):
            assert client.post("/api/v1/reliability/circuit-breakers/openrouter/reset").status_code == 403

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_p3_n04_and_p3_n06_bm25_event_ordering_and_atomic_nx():
    from backend.core.events.dispatcher import EventDispatcher
    from backend.core.events.types import EventType
    from backend.modules.retrieval.events.handlers import handle_document_changed, register_retrieval_event_handlers

    with patch("backend.modules.retrieval.events.handlers.get_dispatcher") as mock_get_disp:
        disp = EventDispatcher()
        mock_get_disp.return_value = disp
        register_retrieval_event_handlers()
        assert handle_document_changed not in disp._handlers.get(EventType.VECTORS_INDEXED, [])
        assert handle_document_changed in disp._handlers.get(EventType.DOCUMENT_DELETED, [])

    provider = BM25SparseSearchProvider()
    mock_redis = MagicMock()
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.get = AsyncMock(return_value="3")
    mgr = SparseIndexManager(sparse_provider=provider, redis=mock_redis)
    with patch.object(mgr, "_make_chunk_repository") as mock_make_repo, \
         patch("backend.database.engine.get_session_factory") as mock_factory:
        mock_repo = AsyncMock()
        mock_repo.get_tenant_chunks.return_value = []
        mock_make_repo.return_value = mock_repo
        mock_factory.return_value = MagicMock(__aenter__=AsyncMock(return_value=AsyncMock()), __aexit__=AsyncMock(return_value=None))
        await mgr.rebuild_index("t-nx")
    mock_redis.set.assert_awaited_once_with("raguard:bm25:version:t-nx", 1, nx=True)
    assert provider._indices["t-nx"].version == 3


def test_p3_n05_reconcile_superseded_vectors_task_commits():
    from backend.modules.vector.workers.tasks import reconcile_superseded_vectors_task

    mock_session = AsyncMock()
    mock_session_cm = MagicMock(__aenter__=AsyncMock(return_value=mock_session), __aexit__=AsyncMock(return_value=None))
    with patch("backend.modules.vector.workers.tasks.get_session_factory", return_value=MagicMock(return_value=mock_session_cm)), \
         patch("backend.modules.vector.workers.tasks.VectorStorageService") as mock_svc_cls:
        mock_svc_cls.return_value.reconcile_superseded_vectors = AsyncMock(return_value=2)
        res = reconcile_superseded_vectors_task.run(tenant_id="t1")
    assert res["reconciled_ops"] == 2
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_p3_n08_and_p3_n13_sparse_filter_parity_and_bm25_dedup_avgdl():
    provider = BM25SparseSearchProvider()
    doc_pdf = uuid.uuid4()
    doc_html = uuid.uuid4()

    c1 = _make_chunk("t1", doc_pdf, "enterprise security policy")
    c1.metadata_json = {"source_type": "pdf", "created_at": "2026-06-01T00:00:00+00:00", "dept": "legal"}
    c2 = _make_chunk("t1", doc_html, "enterprise security policy")
    c2.metadata_json = {"source_type": "html", "created_at": "2025-01-01T00:00:00+00:00", "dept": "eng"}

    await provider.index_chunks("t1", [c1, c2], version=1)

    # Duplicate query terms should not double-count score
    s_single = await provider.search_keywords("t1", "enterprise", limit=10)
    s_dup = await provider.search_keywords("t1", "enterprise enterprise enterprise", limit=10)
    assert s_single[0].score == s_dup[0].score

    # Empty document_ids=[] returns 0 results
    assert await provider.search_keywords("t1", "enterprise", limit=10, document_ids=set()) == []

    # source_types, date_range, metadata_eq, metadata_contains parity
    hits = await provider.search_keywords(
        "t1",
        "enterprise",
        limit=10,
        filters={
            "source_types": ["pdf"],
            "date_range": {"start": datetime(2026, 1, 1, tzinfo=UTC), "end": datetime(2026, 12, 31, tzinfo=UTC)},
            "metadata_eq": {"dept": "legal"},
            "metadata_contains": {"dept": "leg"},
        },
    )
    assert [h.document_id for h in hits] == [doc_pdf]

    # O(1) avgdl preserved on remove
    idx = provider._indices["t1"]
    assert idx._total_doc_length == 6
    idx.remove_document(c2.id)
    assert idx._total_doc_length == 3
    assert idx.avgdl == 3.0


@pytest.mark.asyncio
async def test_p3_n10_and_p3_n15_single_candidate_rerank_and_extreme_logit_clamp():
    local_reranker = LocalCrossEncoderProvider()
    ev = RankedEvidenceDTO(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        tenant_id="t1",
        content="single chunk",
        rrf_score=0.016393,
        final_rank=1,
    )
    out = await local_reranker.rerank("query", [ev], top_k=5)
    assert out[0].raw_rerank_score is None

    orch = RetrievalOrchestrator(
        embedding_provider=MagicMock(),
        vector_provider=MagicMock(),
        sparse_provider=MagicMock(),
        reranker_provider=local_reranker,
    )
    orch._normalize_rerank_scores(out)
    assert out[0].normalized_relevance_score == 0.016393

    # Extreme negative logit must not raise OverflowError
    ev_neg = ev.model_copy(update={"raw_rerank_score": -10000.0})
    orch._normalize_rerank_scores([ev_neg])
    assert ev_neg.normalized_relevance_score == 0.0


@pytest.mark.asyncio
async def test_p3_n14_and_p3_n15_sync_metadata_deletes_stale_keys_and_reserves_chunk_id():
    from backend.modules.vector.services.vector_service import RESERVED_PAYLOAD_FIELDS

    assert "chunk_id" in RESERVED_PAYLOAD_FIELDS

    mock_client = MagicMock()
    mock_client.scroll = AsyncMock(
        return_value=([MagicMock(payload={"tenant_id": "t1", "old_key": "stale", "keep": "old"})], None)
    )
    mock_client.delete_payload = AsyncMock(return_value=MagicMock(operation_id=1))
    mock_client.set_payload = AsyncMock(return_value=MagicMock(operation_id=1))

    provider = QdrantVectorDBProvider(client=mock_client)
    mock_session = AsyncMock()
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = ["raguard_knowledge_t1"]
    mock_session.execute = AsyncMock(return_value=mock_res)

    svc = VectorStorageService(session=mock_session, provider=provider, dispatcher=MagicMock())
    doc = MagicMock(
        id=uuid.uuid4(),
        tenant_id="t1",
        latest_version_id=uuid.uuid4(),
        user_metadata={"keep": "new", "chunk_id": "spoofed"},
    )
    await svc.sync_metadata(doc)
    mock_client.delete_payload.assert_awaited_once()
    assert mock_client.delete_payload.call_args.kwargs["keys"] == ["old_key"]
    assert mock_client.set_payload.call_args.kwargs["payload"] == {"keep": "new"}


@pytest.mark.asyncio
async def test_p3_n16_p3_n17_p3_n18_resilience_timeout_and_sanitized_errors():
    from backend.ai.wrapper.namespace import NamespaceResolver
    from backend.modules.reliability.fallbacks.router import FallbackRouter
    from backend.modules.reliability.schemas.errors import FallbackProviderUnavailableError
    from backend.modules.retrieval.schemas.errors import RerankerTimeoutError

    # P3-N16: Reranker timeout enforced
    slow_model = MagicMock()
    def _slow_predict(_pairs):
        import time
        time.sleep(0.2)
        return [0.5, 0.4]
    slow_model.predict = _slow_predict
    slow_reranker = LocalCrossEncoderProvider(model=slow_model, timeout_seconds=0.05)
    cands = [
        RankedEvidenceDTO(chunk_id=uuid.uuid4(), document_id=uuid.uuid4(), document_version_id=uuid.uuid4(), tenant_id="t1", content="a", rrf_score=0.1, final_rank=1),
        RankedEvidenceDTO(chunk_id=uuid.uuid4(), document_id=uuid.uuid4(), document_version_id=uuid.uuid4(), tenant_id="t1", content="b", rrf_score=0.1, final_rank=2),
    ]
    with pytest.raises(RerankerTimeoutError):
        await slow_reranker.rerank("q", cands, top_k=2)

    # P3-N17: NamespaceResolver survives Redis outage and does not cache 404
    from qdrant_client.http.exceptions import UnexpectedResponse
    with patch("backend.ai.wrapper.namespace.get_redis_client") as mock_r, \
         patch("backend.ai.wrapper.namespace.get_qdrant_client") as mock_q:
        mock_r.return_value.get = AsyncMock(side_effect=ConnectionError("redis down"))
        mock_r.return_value.set = AsyncMock(side_effect=ConnectionError("redis down"))
        mock_q.return_value.get_collection = AsyncMock(
            side_effect=UnexpectedResponse(status_code=404, reason_phrase="Not Found", content=b"", headers={})
        )
        resolver = NamespaceResolver()
        t_id = uuid.uuid4()
        binding = await resolver.resolve(uuid.uuid4(), t_id)
        assert binding.collection_name == f"raguard_knowledge_{t_id}"
        mock_r.return_value.set.assert_not_awaited()

    # P3-N18: FallbackRouter error message does not leak internal exception details
    bad_sparse = MagicMock()
    bad_sparse.search_keywords = AsyncMock(side_effect=RuntimeError("internal-secret-host:6333"))
    router = FallbackRouter(sparse_provider=bad_sparse, repository=MagicMock())
    with pytest.raises(FallbackProviderUnavailableError) as exc_info:
        await router.route_fallback("q", "t1", "open", "corr-1")
    assert "internal-secret-host" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_p3_n01_and_p3_n09_real_sqlite_folder_hard_delete_and_soft_delete_exclusion():
    from sqlalchemy import create_engine
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import Session, sessionmaker

    @compiles(JSONB, "sqlite")
    def _compile_jsonb_sqlite(_type, _compiler, **_kw):
        return "JSON"

    from backend.document.models.document import Document, DocumentVersion
    from backend.document.models.status import DocumentStatus
    from backend.document.models.storage_object import StorageObject
    from backend.models.base import Base
    from backend.models.entities.audit_log import AuditLog
    from backend.models.entities.folder import Folder
    from backend.models.entities.user import User
    from backend.models.entities.workspace import Workspace
    from backend.modules.chunking.models.chunk import DocumentChunk
    from backend.modules.chunking.repositories.chunk_repository import DocumentChunkRepository
    from backend.modules.retrieval.repositories.retrieval_repository import RetrievalRepository
    from backend.modules.vector.models.vector_metadata import VectorIndexMetadata

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Workspace.__table__,
            Folder.__table__,
            StorageObject.__table__,
            Document.__table__,
            DocumentVersion.__table__,
            DocumentChunk.__table__,
            VectorIndexMetadata.__table__,
            AuditLog.__table__,
        ],
    )
    sync_maker = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)

    class _AsyncSessionAdapter:
        def __init__(self, sess: Session) -> None:
            self._s = sess
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            self._s.close()
        def add(self, obj):
            self._s.add(obj)
        async def get(self, model, ident):
            return self._s.get(model, ident)
        async def execute(self, stmt, *args, **kwargs):
            return self._s.execute(stmt, *args, **kwargs)
        async def delete(self, obj):
            self._s.delete(obj)
        async def flush(self):
            self._s.flush()
        async def commit(self):
            self._s.commit()
        async def rollback(self):
            self._s.rollback()
        def begin(self):
            return self
        def begin_nested(self):
            return self

    def session_factory():
        return _AsyncSessionAdapter(sync_maker())

    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    parent_f = uuid.uuid4()
    child_f = uuid.uuid4()
    soft_f = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    so_id = uuid.uuid4()

    try:
        async with session_factory() as session:
            session.add(User(id=user_id, email="u@test.com", hashed_password="x", role="ADMIN"))
            session.add(Workspace(id=ws_id, name="WS", slug="ws-1", public_id="ws-pub-1", storage_prefix="ws/1", qdrant_namespace=f"raguard_knowledge_{ws_id}"))
            session.add(Folder(id=parent_f, workspace_id=ws_id, name="Parent", slug="parent", path=str(parent_f), created_by_user_id=user_id))
            session.add(Folder(id=child_f, workspace_id=ws_id, parent_id=parent_f, name="Child", slug="child", path=f"{parent_f}/{child_f}", created_by_user_id=user_id))
            session.add(Folder(id=soft_f, workspace_id=ws_id, name="Soft", slug="soft", path=str(soft_f), is_deleted=True, created_by_user_id=user_id))
            session.add(StorageObject(id=so_id, bucket_or_container="b", object_key="k", file_size_bytes=10, mime_type="text/plain", checksum_sha256="a"*64))
            session.add(Document(id=doc_id, tenant_id=str(ws_id), filename="a.pdf", original_filename="a.pdf", status=DocumentStatus.READY.value, folder_id=child_f, latest_version_id=ver_id))
            session.add(DocumentVersion(id=ver_id, document_id=doc_id, version_number=1, storage_object_id=so_id, content_hash="d"*64, is_active_vector=True))
            session.add(DocumentChunk(id=chunk_id, tenant_id=str(ws_id), document_id=doc_id, document_version_id=ver_id, chunk_index=0, content="hello", content_hash="b"*64, strategy_used="fixed", token_count=1, character_count=5))

            doc_soft = uuid.uuid4()
            ver_soft = uuid.uuid4()
            chunk_soft = uuid.uuid4()
            session.add(Document(id=doc_soft, tenant_id=str(ws_id), filename="s.pdf", original_filename="s.pdf", status=DocumentStatus.READY.value, folder_id=soft_f, latest_version_id=ver_soft))
            session.add(DocumentVersion(id=ver_soft, document_id=doc_soft, version_number=1, storage_object_id=so_id, content_hash="e"*64, is_active_vector=True))
            session.add(DocumentChunk(id=chunk_soft, tenant_id=str(ws_id), document_id=doc_soft, document_version_id=ver_soft, chunk_index=0, content="soft", content_hash="c"*64, strategy_used="fixed", token_count=1, character_count=4))
            await session.commit()

            # P3-N09: soft-deleted folder docs excluded from Stage 2.5 and get_tenant_chunks
            ret_repo = RetrievalRepository(session)
            valid = await ret_repo.validate_active_candidates({(chunk_id, doc_id, ver_id), (chunk_soft, doc_soft, ver_soft)}, str(ws_id))
            assert valid == {(chunk_id, doc_id, ver_id)}
            tenant_chunks = await DocumentChunkRepository(session).get_tenant_chunks(str(ws_id))
            assert [c.id for c in tenant_chunks] == [chunk_id]

        # P3-N01: execute real _hard_delete_folder_subtree (no mocking of _hard_delete_folder_subtree)
        from backend.tasks.folders import _hard_delete_folder_subtree
        fake_self = MagicMock()
        fake_self.request.id = "task-1"
        fake_self.request.retries = 0
        fake_self.max_retries = 3
        fake_redis = AsyncMock()
        fake_redis.set = AsyncMock(return_value=True)
        fake_redis.delete = AsyncMock()

        with patch("backend.tasks.folders.SessionLocal", session_factory), \
             patch("backend.tasks.folders.get_redis_client", return_value=fake_redis), \
             patch("backend.modules.vector.services.vector_service.VectorStorageService.delete_document_points", new_callable=AsyncMock, return_value=1) as mock_del_pts, \
             patch("backend.modules.retrieval.api.dependencies.get_sparse_index_manager") as mock_mgr, \
             patch("backend.tasks.folders.EventDispatcher") as mock_disp:
            mock_mgr.return_value.invalidate_index = AsyncMock()
            mock_disp.return_value.publish = AsyncMock()
            # Mark parent_f soft-deleted before hard-delete purge (matching F5.4 lifecycle)
            async with session_factory() as prep_sess:
                pf = await prep_sess.get(Folder, parent_f)
                pf.is_deleted = True
                await prep_sess.commit()
            await _hard_delete_folder_subtree(fake_self, str(parent_f), str(ws_id))

        mock_del_pts.assert_awaited_once()
        mock_mgr.return_value.invalidate_index.assert_awaited_once_with(str(ws_id))
        async with session_factory() as verify_sess:
            assert await verify_sess.get(Document, doc_id) is None
            assert await verify_sess.get(Folder, parent_f) is None
    finally:
        engine.dispose()


def test_p3_cache_01_singleton_survives_closed_event_loops():
    """Reproduce Celery multi-event-loop lifecycle: singleton SparseIndexManager must not pin a closed-loop Redis client."""
    from backend.cache import client as cache_client

    # Reset cache_client per-loop state to ensure a clean test
    cache_client._state.clients.clear()
    cache_client._state.pools.clear()
    cache_client._state.fallback_client = None

    sparse_prov = BM25SparseSearchProvider()
    mgr = SparseIndexManager(sparse_provider=sparse_prov)

    seen_clients = []

    async def _run_task(tid: str):
        client = mgr.redis
        seen_clients.append(client)
        assert client is cache_client.get_redis_client()
        # Simulate version key read/write on mock-free client identity check
        return id(client)

    id1 = asyncio.run(_run_task("t-loop-1"))
    id2 = asyncio.run(_run_task("t-loop-2"))
    assert id1 != id2, "Each new asyncio.run() event loop must resolve its own loop-bound Redis client"
    assert len(seen_clients) == 2

    # Explicitly injected Redis client must still be respected
    injected = MagicMock()
    mgr_injected = SparseIndexManager(sparse_provider=sparse_prov, redis=injected)
    assert mgr_injected.redis is injected


@pytest.mark.asyncio
async def test_p3_sec_01_validate_active_candidates_excludes_soft_deleted_chunks():
    """Soft-deleted DocumentChunk must be rejected by validate_active_candidates even when parent Document/Version/Folder are active."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from backend.document.models.document import Document, DocumentVersion
    from backend.document.models.status import DocumentStatus
    from backend.models.base import Base
    from backend.models.entities.folder import Folder
    from backend.document.models.storage_object import StorageObject
    from backend.models.entities.user import User
    from backend.models.entities.workspace import Workspace
    from backend.modules.chunking.models.chunk import DocumentChunk
    from backend.modules.retrieval.repositories.retrieval_repository import RetrievalRepository

    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_pragma(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Workspace.__table__,
            Folder.__table__,
            StorageObject.__table__,
            Document.__table__,
            DocumentVersion.__table__,
            DocumentChunk.__table__,
        ],
    )

    class _SyncSessionAsyncAdapter:
        def __init__(self, sync_sess):
            self._s = sync_sess

        def add(self, obj):
            self._s.add(obj)

        async def flush(self):
            self._s.flush()

        async def commit(self):
            self._s.commit()

        async def execute(self, stmt, *args, **kwargs):
            return self._s.execute(stmt, *args, **kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self._s.close()

    from sqlalchemy.orm import sessionmaker
    SyncMaker = sessionmaker(bind=engine)
    ws_id = uuid.uuid4()
    other_ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    so_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    c_active = uuid.uuid4()
    c_soft_deleted = uuid.uuid4()

    try:
        async with _SyncSessionAsyncAdapter(SyncMaker()) as sess:
            sess.add(User(id=user_id, email="sec01@test.local", hashed_password="x", role="ADMIN"))
            sess.add(Workspace(id=ws_id, name="WS1", slug="ws1-sec01", public_id="p-sec01", storage_prefix="s1", qdrant_namespace="q1"))
            sess.add(StorageObject(id=so_id, bucket_or_container="b", object_key="k", file_size_bytes=10, mime_type="text/plain", checksum_sha256="a"*64))
            await sess.flush()
            sess.add(Document(id=doc_id, tenant_id=str(ws_id), filename="a.pdf", original_filename="a.pdf", status=DocumentStatus.READY.value, latest_version_id=ver_id))
            await sess.flush()
            sess.add(DocumentVersion(id=ver_id, document_id=doc_id, version_number=1, storage_object_id=so_id, content_hash="b"*64, is_active_vector=True))
            await sess.flush()
            sess.add(DocumentChunk(id=c_active, tenant_id=str(ws_id), document_id=doc_id, document_version_id=ver_id, chunk_index=0, content="active", content_hash="c"*64, strategy_used="fixed", token_count=1, character_count=6, is_deleted=False))
            sess.add(DocumentChunk(id=c_soft_deleted, tenant_id=str(ws_id), document_id=doc_id, document_version_id=ver_id, chunk_index=1, content="deleted", content_hash="d"*64, strategy_used="fixed", token_count=1, character_count=7, is_deleted=True))
            await sess.commit()

            repo = RetrievalRepository(sess)
            valid = await repo.validate_active_candidates(
                {(c_active, doc_id, ver_id), (c_soft_deleted, doc_id, ver_id)},
                str(ws_id),
            )
            assert valid == {(c_active, doc_id, ver_id)}
            # Cross-tenant check must reject even active chunk
            cross = await repo.validate_active_candidates({(c_active, doc_id, ver_id)}, str(other_ws_id))
            assert cross == set()
    finally:
        engine.dispose()
