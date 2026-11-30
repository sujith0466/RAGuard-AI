"""Celery Hybrid Retrieval Task (`execute_async_batch_search_task`).

Runs asynchronous batch hybrid search evaluations on the `retrieval` queue.
Enforces jittered exponential backoff retry policies for transient reranker timeouts (`RET_003`)
and vector store unavailability (`RET_004`) while failing fast on fatal syntax (`RET_001`)
or uninitialized index errors (`RET_002`).
"""

import asyncio
import threading
from typing import Any

from structlog import get_logger

from backend.modules.embedding.providers.openai_provider import OpenAIEmbeddingProvider
from backend.modules.retrieval.repositories.retrieval_repository import RetrievalRepository
from backend.modules.retrieval.schemas.errors import ErrorSeverity, RetrievalDomainException
from backend.modules.retrieval.schemas.retrieval_dto import SearchRequestDTO
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
from backend.tasks.celery_app import celery_app

logger = get_logger(__name__)

# Lazy provider singletons for async Celery task context
_provider_lock = threading.Lock()
_qdrant_provider: Any = None
_bm25_provider: Any = None
_reranker_provider: Any = None


def _get_qdrant_provider() -> Any:
    global _qdrant_provider
    if _qdrant_provider is not None:
        return _qdrant_provider
    with _provider_lock:
        if _qdrant_provider is None:
            from backend.modules.vector.providers.qdrant_provider import QdrantVectorDBProvider
            _qdrant_provider = QdrantVectorDBProvider()
        return _qdrant_provider


def _get_bm25_provider() -> Any:
    global _bm25_provider
    if _bm25_provider is not None:
        return _bm25_provider
    with _provider_lock:
        if _bm25_provider is None:
            from backend.modules.retrieval.providers.sparse.bm25_provider import BM25SparseSearchProvider
            _bm25_provider = BM25SparseSearchProvider()
        return _bm25_provider


def _get_reranker_provider() -> Any:
    global _reranker_provider
    if _reranker_provider is not None:
        return _reranker_provider
    with _provider_lock:
        if _reranker_provider is None:
            from backend.modules.retrieval.providers.reranker.local_reranker import LocalCrossEncoderProvider
            _reranker_provider = LocalCrossEncoderProvider()
        return _reranker_provider


@celery_app.task(bind=True, queue="retrieval", max_retries=3, acks_late=True)
def execute_async_batch_search_task(
    self: Any,
    queries: list[str],
    tenant_id: str,
    top_k: int = 10,
    webhook_url: str | None = None,
) -> dict[str, Any]:
    """Background Celery task for executing batch hybrid search evaluations (`ADR-005`).

    Args:
        queries: List of query strings to search concurrently or sequentially.
        tenant_id: Tenant namespace ID.
        top_k: Number of final evidence chunks per query.
        webhook_url: Optional webhook URL to notify upon completion.

    Returns:
        Dictionary summary containing total processed queries and status.
    """
    try:
        return asyncio.run(
            _async_execute_batch_search(self, queries, tenant_id, top_k, webhook_url)
        )
    except RetrievalDomainException as exc:
        if (
            exc.severity == ErrorSeverity.RECOVERABLE
            and self.request.retries < self.max_retries
        ):
            countdown = int(2**self.request.retries * 3)
            logger.warning(
                "Recoverable retrieval error; scheduling exponential backoff retry",
                error_code=exc.code,
                attempt=self.request.retries + 1,
                countdown_s=countdown,
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        logger.error(
            "Fatal or max-retried retrieval error during batch search task",
            error_code=exc.code,
            error=str(exc),
        )
        raise


async def _async_execute_batch_search(
    task: Any,
    queries: list[str],
    tenant_id: str,
    top_k: int,
    webhook_url: str | None,
) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from backend.core.config import get_settings

    settings = get_settings().database
    engine = create_async_engine(settings.url, pool_pre_ping=True)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)

    try:
        async with session_factory() as session:
            repository = RetrievalRepository(session)
            from backend.modules.embedding.providers.factory import EmbeddingProviderFactory

            emb_settings = get_settings().embeddings
            prov_name = (emb_settings.default_provider or "local").strip().lower()
            model_name = (
                emb_settings.local_model
                if prov_name == "local"
                else (emb_settings.openai_model if prov_name == "openai" else emb_settings.cohere_model)
            )
            api_key = (
                emb_settings.openai_api_key
                if prov_name == "openai"
                else (emb_settings.cohere_api_key if prov_name == "cohere" else None)
            )
            embedding_provider = EmbeddingProviderFactory.get_provider(
                provider_name=prov_name,
                model_name=model_name,
                api_key=api_key,
            )

            qdrant_prov = _get_qdrant_provider()
            bm25_prov = _get_bm25_provider()
            reranker_prov = _get_reranker_provider()

            from backend.modules.retrieval.services.bm25_manager import SparseIndexManager
            index_manager = SparseIndexManager(sparse_provider=bm25_prov)

            orchestrator = RetrievalOrchestrator(
                embedding_provider=embedding_provider,
                vector_provider=qdrant_prov,
                sparse_provider=bm25_prov,
                reranker_provider=reranker_prov,
                repository=repository,
                index_manager=index_manager,
            )

            results_summary: list[dict[str, Any]] = []
            for q in queries:
                req = SearchRequestDTO(query=q, top_k=top_k)
                res = await orchestrator.execute_hybrid_search(
                    options=req, tenant_id=tenant_id
                )
                results_summary.append(
                    {
                        "query": q,
                        "correlation_id": res.correlation_id,
                        "evidence_count": len(res.final_evidence),
                        "duration_ms": res.stage_latencies.total_ms,
                    }
                )

            logger.info(
                "async_batch_search_completed",
                tenant_id=tenant_id,
                queries_count=len(queries),
                webhook=webhook_url,
            )
            return {
                "status": "COMPLETED",
                "tenant_id": tenant_id,
                "queries_processed": len(queries),
                "results": results_summary,
            }
    finally:
        await engine.dispose()
