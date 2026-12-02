"""Retrieval API dependencies (`dependencies.py`).

Provides FastAPI dependency injection functions for repository access,
`RetrievalOrchestrator` instantiation with shared provider singletons, and
multi-tenant namespace resolution.
"""

from typing import Any

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.dependencies.auth import get_optional_user
from backend.core.dependencies.database import get_db
from backend.core.events.dispatcher import get_dispatcher
from backend.modules.retrieval.providers.reranker.local_reranker import LocalCrossEncoderProvider
from backend.modules.retrieval.providers.sparse.bm25_provider import BM25SparseSearchProvider
from backend.modules.retrieval.repositories.retrieval_repository import RetrievalRepository
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider

# Global provider instances for connection reuse across HTTP requests
_qdrant_provider = QdrantVectorDBProvider()
_bm25_provider = BM25SparseSearchProvider()
# Reranker provider is instantiated lazily or per-request since it depends on settings



def resolve_tenant(
    user: Any | None = Depends(get_optional_user),
) -> str:
    """Resolve active workspace identifier from user session."""
    tenant_id = getattr(user, "tenant_id", None)
    if not user or not tenant_id or str(tenant_id) == "None":
        raise HTTPException(status_code=401, detail="Missing workspace context")
    user_role_str = ""
    if hasattr(user, "role"):
        user_role_str = str(user.role).upper()
        if user_role_str.startswith("ROLE."):
            user_role_str = user_role_str.split(".", 1)[1]
    if user_role_str in ("PLATFORM_SUPPORT", "PLATFORM_AUDITOR"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform diagnostic roles are strictly excluded from retrieval access.",
        )
    return str(tenant_id)


def get_retrieval_repository(
    session: AsyncSession = Depends(get_db),
) -> RetrievalRepository:
    """Inject a `RetrievalRepository` bound to the current request transaction session."""
    return RetrievalRepository(session)


_sparse_index_manager_instance = None


def get_sparse_index_manager() -> "SparseIndexManager":
    """Inject the shared SparseIndexManager singleton for BM25 index operations.

    NOTE: Does NOT take a session dependency — SparseIndexManager creates
    its own isolated sessions internally to avoid streaming concurrency issues.
    """
    global _sparse_index_manager_instance
    if _sparse_index_manager_instance is None:
        from backend.modules.retrieval.services.bm25_manager import SparseIndexManager
        _sparse_index_manager_instance = SparseIndexManager(sparse_provider=_bm25_provider)
    return _sparse_index_manager_instance

_reranker_provider_instance = None
_embedding_provider_instance = None


def get_retrieval_orchestrator(
    repository: RetrievalRepository = Depends(get_retrieval_repository),
    index_manager: "SparseIndexManager" = Depends(get_sparse_index_manager)
) -> RetrievalOrchestrator:
    """Inject a `RetrievalOrchestrator` configured with shared vector, sparse, reranker providers, and event dispatcher."""
    from backend.core.config import get_settings
    from backend.modules.embedding.providers.factory import EmbeddingProviderFactory

    global _reranker_provider_instance, _embedding_provider_instance
    settings = get_settings()

    if _reranker_provider_instance is None:
        _reranker_provider_instance = LocalCrossEncoderProvider(model_name=settings.retrieval.reranker_model)

    if _embedding_provider_instance is None:
        provider_name = (settings.embeddings.default_provider or "local").strip().lower()
        model_name = (
            settings.embeddings.local_model
            if provider_name == "local"
            else (settings.embeddings.openai_model if provider_name == "openai" else settings.embeddings.cohere_model)
        )
        api_key = (
            settings.embeddings.openai_api_key
            if provider_name == "openai"
            else (settings.embeddings.cohere_api_key if provider_name == "cohere" else None)
        )
        _embedding_provider_instance = EmbeddingProviderFactory.get_provider(
            provider_name=provider_name,
            model_name=model_name,
            api_key=api_key,
        )

    return RetrievalOrchestrator(
        embedding_provider=_embedding_provider_instance,
        vector_provider=_qdrant_provider,
        sparse_provider=_bm25_provider,
        reranker_provider=_reranker_provider_instance,
        repository=repository,
        event_dispatcher=get_dispatcher(),
        index_manager=index_manager
    )


def get_streaming_retrieval_repository() -> RetrievalRepository:
    """Inject a `RetrievalRepository` without holding a request-scoped DB session open across SSE."""
    return RetrievalRepository(session=None)


def get_streaming_retrieval_orchestrator(
    repository: RetrievalRepository = Depends(get_streaming_retrieval_repository),
    index_manager: "SparseIndexManager" = Depends(get_sparse_index_manager),
) -> RetrievalOrchestrator:
    """Inject a `RetrievalOrchestrator` for long-lived SSE streaming without holding a DB pool connection."""
    return get_retrieval_orchestrator(repository=repository, index_manager=index_manager)
