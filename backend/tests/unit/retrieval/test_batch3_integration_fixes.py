"""Targeted unit tests for Batch 3 Embedding Alignment & Retrieval Integration fixes."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient
from qdrant_client.http import models as qdrant_models
import pytest

from backend.core.auth.context import UserContext
from backend.core.config import get_settings
from backend.core.dependencies.auth import get_current_user
from backend.core.dependencies.database import get_db
from backend.core.permissions.rbac import Role
from backend.main import create_app
from backend.modules.embedding.providers.local_provider import LocalEmbeddingProvider
from backend.modules.embedding.providers.manager import EmbeddingManager
from backend.modules.reliability.fallbacks.router import FallbackRouter
from backend.modules.reliability.fallbacks.zero_result import ZeroResultRecoverer
from backend.modules.retrieval.api.dependencies import get_retrieval_orchestrator
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider


def test_f1_2_and_f3_1_canonical_local_384_embedding_and_singleton(monkeypatch):
    monkeypatch.delenv("DEFAULT_EMBEDDING_PROVIDER", raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.embeddings.default_provider == "local"
    assert settings.embeddings.local_model == "all-MiniLM-L6-v2"

    with patch("backend.modules.retrieval.api.dependencies.LocalCrossEncoderProvider", return_value=MagicMock()):
        orch1 = get_retrieval_orchestrator(repository=MagicMock(), index_manager=MagicMock())
        orch2 = get_retrieval_orchestrator(repository=MagicMock(), index_manager=MagicMock())
        assert isinstance(orch1.embedding_provider, LocalEmbeddingProvider)
        assert orch1.embedding_provider.dimension == 384
        assert orch1.embedding_provider is orch2.embedding_provider


def test_f2_3_embedding_manager_blocks_cross_dimension_fallback(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    get_settings.cache_clear()
    mgr = EmbeddingManager(provider_name="local", model_name="all-MiniLM-L6-v2")
    assert mgr.dimension == 384
    # Verify OpenAI (1536d) is never added as fallback for local (384d)
    # by simulating local provider failure -> raises instead of falling back to 1536d
    with patch.object(mgr.provider, "embed_documents", new_callable=AsyncMock) as mock_emb:
        from backend.modules.embedding.schemas.errors import ProviderTimeoutError
        mock_emb.side_effect = ProviderTimeoutError("timeout")
        import asyncio
        with pytest.raises(ProviderTimeoutError):
            asyncio.run(mgr.vectorize_batch(["hello"]))


@pytest.mark.asyncio
async def test_f3_2_sparse_stage_checks_ensure_index_even_when_warm():
    mock_sparse = MagicMock()
    mock_sparse.search_keywords = AsyncMock(return_value=[])
    mock_idx_mgr = MagicMock()
    mock_idx_mgr.ensure_index = AsyncMock()

    orch = RetrievalOrchestrator(
        embedding_provider=MagicMock(),
        vector_provider=MagicMock(),
        sparse_provider=mock_sparse,
        reranker_provider=MagicMock(),
        index_manager=mock_idx_mgr,
    )
    await orch._execute_sparse_stage("test query", "tenant-1", 10)
    mock_idx_mgr.ensure_index.assert_awaited_once_with("tenant-1")


@pytest.mark.asyncio
async def test_f3_3_fallback_router_and_zero_result_validate_active_candidates():
    doc_active = uuid.uuid4()
    doc_deleted = uuid.uuid4()
    ver_active = uuid.uuid4()
    ver_deleted = uuid.uuid4()
    c_active = uuid.uuid4()
    c_deleted = uuid.uuid4()

    cand_active = MagicMock(
        document_id=doc_active,
        document_version_id=ver_active,
        chunk_id=c_active,
        tenant_id="t1",
        content="valid",
        score=0.9,
        metadata={},
    )
    cand_deleted = MagicMock(
        document_id=doc_deleted,
        document_version_id=ver_deleted,
        chunk_id=c_deleted,
        tenant_id="t1",
        content="deleted",
        score=0.8,
        metadata={},
    )

    mock_sparse = MagicMock()
    mock_sparse.search_keywords = AsyncMock(return_value=[cand_active, cand_deleted])
    mock_repo = MagicMock()
    mock_repo.validate_active_candidates = AsyncMock(
        return_value={(c_active, doc_active, ver_active)}
    )
    mock_idx_mgr = MagicMock()
    mock_idx_mgr.ensure_index = AsyncMock()

    router = FallbackRouter(sparse_provider=mock_sparse, repository=mock_repo, index_manager=mock_idx_mgr)
    res = await router.route_fallback(query="test", tenant_id="t1", reason="open", correlation_id="c1")
    assert len(res.candidates) == 1
    assert res.candidates[0].document_id == str(doc_active)

    zrr = ZeroResultRecoverer(sparse_provider=mock_sparse, repository=mock_repo, index_manager=mock_idx_mgr)
    zres = await zrr.recover_empty_results(query="veritas test", tenant_id="t1", correlation_id="c2")
    assert len(zres.candidates) == 1
    assert zres.candidates[0].document_id == str(doc_active)


@pytest.mark.asyncio
async def test_f3_5_qdrant_provider_translates_filter_dsl_correctly():
    mock_client = MagicMock()
    mock_client.search = AsyncMock(return_value=[])
    provider = QdrantVectorDBProvider(client=mock_client)

    doc_id = uuid.uuid4()
    await provider.search_points(
        collection_name="raguard_knowledge_t1",
        query_vector=[0.1] * 384,
        filter_conditions={
            "tenant_id": "t1",
            "document_ids": [doc_id],
            "source_types": ["pdf", "markdown"],
            "metadata_eq": {"dept": "eng"},
            "date_range": {"start": datetime(2026, 1, 1, tzinfo=UTC), "end": datetime(2026, 12, 31, tzinfo=UTC)},
        },
        limit=5,
    )
    query_filter = mock_client.search.call_args.kwargs["query_filter"]
    assert isinstance(query_filter, qdrant_models.Filter)
    keys = {c.key: c for c in query_filter.must}
    assert isinstance(keys["document_id"].match, qdrant_models.MatchAny)
    assert keys["document_id"].match.any == [str(doc_id)]
    assert isinstance(keys["source_type"].match, qdrant_models.MatchAny)
    assert keys["dept"].match.value == "eng"
    assert isinstance(keys["created_at"].range, qdrant_models.DatetimeRange)


def test_f3_4_reindex_endpoint_returns_501_after_auth():
    app = create_app()
    user = UserContext(id=uuid.uuid4(), email="a@b.com", role=Role.ADMIN, tenant_id="t1", is_active=True, is_verified=True)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: AsyncMock()

    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=None)
    mock_redis.incr = AsyncMock(return_value=1)
    mock_redis.decr = AsyncMock(return_value=0)
    mock_redis.expire = AsyncMock(return_value=True)

    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=mock_redis), \
         patch("backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=MagicMock(role="ADMIN", status="ACTIVE")):
        client = TestClient(app)
        resp = client.post(
            f"/api/v1/workspaces/{uuid.uuid4()}/knowledge-base/reindex",
            json={"target_model": "all-MiniLM-L6-v2"},
        )
    app.dependency_overrides.clear()
    assert resp.status_code == 501


def test_closure_embedding_factory_defaults_to_local_384(monkeypatch):
    monkeypatch.delenv("DEFAULT_EMBEDDING_PROVIDER", raising=False)
    get_settings.cache_clear()
    from backend.modules.embedding.providers.factory import EmbeddingProviderFactory

    prov = EmbeddingProviderFactory.get_provider(provider_name=None, model_name=None)
    assert prov.provider_name == "local"
    assert prov.model_name == "all-MiniLM-L6-v2"
    assert prov.dimension == 384


def test_closure_reliability_gateway_wires_repository_and_index_manager():
    from backend.modules.reliability.api.dependencies import get_reliability_gateway

    mock_repo = MagicMock()
    mock_idx_mgr = MagicMock()
    mock_orch = MagicMock(repository=mock_repo, index_manager=mock_idx_mgr)
    gw = get_reliability_gateway(orchestrator=mock_orch, repository=MagicMock())
    assert gw.fallback_router.repository is mock_repo
    assert gw.fallback_router.index_manager is mock_idx_mgr
    assert gw.zero_result_recoverer.repository is mock_repo
    assert gw.zero_result_recoverer.index_manager is mock_idx_mgr


def test_local_embedding_provider_rejects_unknown_model():
    from backend.modules.embedding.providers.local_provider import LocalEmbeddingProvider

    with pytest.raises(ValueError, match="Unsupported local embedding model"):
        LocalEmbeddingProvider(model_name="unknown/model-xyz", offline=True)
