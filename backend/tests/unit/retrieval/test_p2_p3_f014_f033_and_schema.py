"""Targeted tests for F014 (embedding compatibility), F033 (BM25/Qdrant filter parity), and F040-F049/schema."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from backend.document.extractors.text_extractor import PlainTextExtractor
from backend.document.models.document import Document, DocumentVersion
from backend.document.models.failed_job import FailedJobDiagnostics
from backend.document.validators.sanitization import sanitize_filename
from backend.modules.embedding.models.chunk_embedding import ChunkEmbedding
from backend.modules.embedding.providers.factory import EmbeddingProviderFactory
from backend.modules.embedding.schemas.errors import InvalidInputError
from backend.modules.embedding.services.embedding_service import EmbeddingService
from backend.modules.retrieval.providers.sparse.bm25_provider import BM25SparseSearchProvider
from backend.modules.retrieval.schemas.filter_dsl import FilterDSL
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
from backend.modules.vector.models.vector_metadata import VectorIndexMetadata
from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider


# ---------------------------------------------------------------------------
# F014: Embedding Model Compatibility (P2 Guard & P3 Per-Tenant Routing)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f014_p2_rejects_conflicting_dimension_override():
    repo = MagicMock()
    repo.get_unembedded_chunks = AsyncMock(return_value=[SimpleNamespace(id=uuid.uuid4())])
    dim_res = MagicMock()
    dim_res.scalar_one_or_none.return_value = 384
    repo.session = AsyncMock()
    repo.session.execute = AsyncMock(return_value=dim_res)

    svc = EmbeddingService(repository=repo)
    with pytest.raises(InvalidInputError, match="conflicts with existing tenant embeddings"):
        await svc.initiate_embedding_job(
            tenant_id="ws-1",
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            provider="openai",
            model_name="text-embedding-3-large",
            force_reembed=False,
        )


@pytest.mark.asyncio
async def test_f014_p3_resolves_active_tenant_embedding_spec_and_preserves_384_default():
    default_embedder = MagicMock()
    default_embedder.provider_name = "local"
    default_embedder.model_name = "all-MiniLM-L6-v2"
    default_embedder.dimension = 384
    default_embedder.embed_query = AsyncMock(return_value=[0.1] * 384)

    custom_embedder = MagicMock()
    custom_embedder.provider_name = "openai"
    custom_embedder.model_name = "text-embedding-3-small"
    custom_embedder.dimension = 1536
    custom_embedder.embed_query = AsyncMock(return_value=[0.2] * 1536)

    vector_prov = MagicMock()
    vector_prov.search_points = AsyncMock(return_value=[])
    sparse_prov = MagicMock()
    reranker_prov = MagicMock()
    repo = MagicMock()
    repo.get_active_tenant_embedding_spec = AsyncMock(return_value=("openai", "text-embedding-3-small", 1536))

    orch = RetrievalOrchestrator(
        embedding_provider=default_embedder,
        vector_provider=vector_prov,
        sparse_provider=sparse_prov,
        reranker_provider=reranker_prov,
        repository=repo,
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            EmbeddingProviderFactory,
            "get_provider",
            classmethod(lambda cls, **kw: custom_embedder),
        )
        await orch._execute_dense_stage(
            query="hello",
            tenant_id="ws-custom",
            collection_name="col_custom",
            limit=5,
            filters=None,
        )
        custom_embedder.embed_query.assert_awaited_once_with("hello")
        assert len(vector_prov.search_points.call_args.kwargs["query_vector"]) == 1536

    # Default 384-dim path when no custom spec exists
    repo.get_active_tenant_embedding_spec = AsyncMock(return_value=None)
    await orch._execute_dense_stage(
        query="default",
        tenant_id="ws-default",
        collection_name="col_default",
        limit=5,
        filters=None,
    )
    default_embedder.embed_query.assert_awaited_once_with("default")


# ---------------------------------------------------------------------------
# F033: BM25 & Qdrant Metadata Filter Parity
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f033_bm25_and_qdrant_metadata_filter_parity():
    # FilterDSL accepts typed metadata_eq (bool, int, str)
    dsl = FilterDSL(
        metadata_eq={"is_public": True, "year": 2026, "dept": "eng"},
        metadata_contains={"summary": "VERITAS"},
    )
    filters_dict = dsl.model_dump(exclude_none=True)

    # Qdrant condition builder preserves typed values & skips reserved fields
    q_prov = QdrantVectorDBProvider()
    conds = q_prov._build_filter_conditions(filters_dict)
    keys = {c.key: c for c in conds}
    assert keys["is_public"].match.value is True
    assert keys["year"].match.value == 2026
    assert keys["dept"].match.value == "eng"
    assert keys["summary"].match.text == "VERITAS"

    # BM25 index & filter parity
    doc_match = SimpleNamespace(
        source_type="file_upload",
        user_metadata={"is_public": True, "year": 2026, "dept": "eng", "summary": "Veritas RAG guide"},
        filename="guide.pdf",
        source_url=None,
        created_at=None,
    )
    doc_mismatch_bool = SimpleNamespace(
        source_type="file_upload",
        user_metadata={"is_public": "True", "year": 2026, "dept": "eng", "summary": "Veritas RAG guide"},
        filename="wrong_type.pdf",
        source_url=None,
        created_at=None,
    )
    chunks = [
        SimpleNamespace(
            id=uuid.uuid4(),
            tenant_id="ws-f033",
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            chunk_index=0,
            strategy_used="recursive",
            content="Veritas retrieval architecture overview.",
            metadata_json={},
            page_numbers=[1],
            section_path=None,
            created_at=None,
            document=doc_match,
        ),
        SimpleNamespace(
            id=uuid.uuid4(),
            tenant_id="ws-f033",
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            chunk_index=0,
            strategy_used="recursive",
            content="Veritas retrieval architecture overview.",
            metadata_json={},
            page_numbers=[1],
            section_path=None,
            created_at=None,
            document=doc_mismatch_bool,
        ),
    ]
    bm25 = BM25SparseSearchProvider()
    await bm25.index_chunks("ws-f033", chunks, version=1)
    hits = await bm25.search_keywords(
        tenant_id="ws-f033",
        query="Veritas architecture",
        limit=10,
        filters=filters_dict,
    )
    assert len(hits) == 1
    assert hits[0].chunk_id == chunks[0].id


# ---------------------------------------------------------------------------
# F040, F044, F048, F049: Encoding, Schema Constraints/FKs, & Sanitization
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f040_text_extractor_utf8_sig_and_encoding_metadata():
    ext = PlainTextExtractor()
    bom_bytes = b"\xef\xbb\xbfHello BOM world."
    res = await ext.extract(io.BytesIO(bom_bytes), "bom.txt", "text/plain")
    assert res.text == "Hello BOM world."
    assert res.metadata["encoding_used"] == "utf-8-sig"


def test_f044_orm_constraints_and_fks_present():
    # VectorIndexMetadata uses partial unique index instead of full-table UniqueConstraint
    vec_idx_names = {idx.name for idx in VectorIndexMetadata.__table__.indexes}
    assert "uq_vector_index_tenant_ver_col" in vec_idx_names

    # DocumentVersion constraints
    dv_constraints = {c.name for c in DocumentVersion.__table__.constraints}
    dv_indexes = {idx.name for idx in DocumentVersion.__table__.indexes}
    assert "uq_doc_versions_doc_ver_num" in dv_constraints
    assert "uq_doc_versions_single_active" in dv_indexes

    # Foreign keys
    doc_fk_cols = {fk.parent.name for fk in Document.__table__.foreign_keys}
    assert "latest_version_id" in doc_fk_cols
    ce_fk_cols = {fk.parent.name for fk in ChunkEmbedding.__table__.foreign_keys}
    assert "document_version_id" in ce_fk_cols
    fj_fk_cols = {fk.parent.name for fk in FailedJobDiagnostics.__table__.foreign_keys}
    assert "resolved_by_user_id" in fj_fk_cols


def test_f049_sanitize_filename_windows_reserved_and_trailing_dots():
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert sanitize_filename("report.pdf.") == "report.pdf"
