"""Hybrid Retrieval Orchestrator (`RetrievalOrchestrator`).

Coordinates multi-stage hybrid search (`ADR-005`), executing concurrent dense vector
and sparse keyword queries (`await asyncio.gather()`), rank fusion (`RRF`), near-duplicate
deduplication (`ADR-M4-002`), and cross-encoder reranking (`ADR-002`) with stage breakdown timers.
"""

import asyncio
import math
import time
from typing import Any
from uuid import UUID, uuid4

from structlog import get_logger

from backend.modules.embedding.providers.base import BaseEmbeddingProvider
from backend.modules.retrieval.providers.reranker.base import BaseRerankerProvider
from backend.modules.retrieval.providers.sparse.base import BaseSparseSearchProvider
from backend.modules.retrieval.schemas.errors import (
    InvalidQueryError,
    SparseIndexNotFoundError,
    VectorStoreUnavailableError,
)
from backend.modules.retrieval.schemas.retrieval_dto import (
    CandidatePointDTO,
    RetrievalQueryLogDTO,
    RetrievalResultDTO,
    RetrievalStageBreakdownDTO,
    SearchRequestDTO,
    SearchSandboxResponseDTO,
)
from backend.modules.retrieval.services.fusion import FusionEngine
from backend.modules.vector.providers.base import BaseVectorDBProvider

logger = get_logger(__name__)


class RetrievalOrchestrator:
    """Master orchestrator for the Hybrid Retrieval Engine (`Milestone 4`)."""

    def __init__(
        self,
        embedding_provider: BaseEmbeddingProvider | Any,
        vector_provider: BaseVectorDBProvider,
        sparse_provider: BaseSparseSearchProvider,
        reranker_provider: BaseRerankerProvider,
        repository: Any | None = None,
        event_dispatcher: Any | None = None,
        index_manager: Any | None = None,
    ) -> None:
        self.embedding_provider = embedding_provider
        self.vector_provider = vector_provider
        self.sparse_provider = sparse_provider
        self.reranker_provider = reranker_provider
        self.repository = repository
        self.event_dispatcher = event_dispatcher
        self.index_manager = index_manager

    def _get_collection_name(self, options: SearchRequestDTO | None = None, tenant_id: str | None = None) -> str:
        # P0-3A/B: Derive collection strictly from the authenticated tenant_id and system configuration.
        # Caller-provided collection_name in filters or filter_dsl MUST NEVER override tenant namespace.
        from backend.core.config import get_settings
        settings = get_settings()
        if tenant_id:
            return settings.qdrant.collection_name(str(tenant_id))
        return settings.qdrant.collection_prefix

    async def _execute_dense_stage(
        self,
        query: str,
        tenant_id: str,
        collection_name: str,
        limit: int,
        filters: dict[str, Any] | None,
    ) -> tuple[list[CandidatePointDTO], float]:
        start_time = time.perf_counter()
        try:
            active_embedder = self.embedding_provider
            if self.repository is not None and hasattr(self.repository, "get_active_tenant_embedding_spec"):
                try:
                    spec = await self.repository.get_active_tenant_embedding_spec(tenant_id)
                    if isinstance(spec, tuple) and len(spec) == 3:
                        spec_prov, spec_model, spec_dim = spec
                        cur_prov = getattr(active_embedder, "provider_name", None)
                        cur_model = getattr(active_embedder, "model_name", None)
                        cur_dim = getattr(active_embedder, "dimension", None)
                        if (spec_prov, spec_model) != (cur_prov, cur_model) or (
                            isinstance(cur_dim, int) and cur_dim != spec_dim
                        ):
                            from backend.core.config import get_settings
                            from backend.modules.embedding.providers.factory import EmbeddingProviderFactory

                            emb_cfg = get_settings().embeddings
                            api_key = (
                                emb_cfg.openai_api_key
                                if spec_prov == "openai"
                                else (emb_cfg.cohere_api_key if spec_prov == "cohere" else None)
                            )
                            active_embedder = EmbeddingProviderFactory.get_provider(
                                provider_name=spec_prov,
                                model_name=spec_model,
                                api_key=api_key,
                            )
                except Exception:
                    active_embedder = self.embedding_provider

            if hasattr(active_embedder, "embed_query"):
                query_vector = await active_embedder.embed_query(query)
            elif hasattr(active_embedder, "vectorize_batch"):
                batch_res = await active_embedder.vectorize_batch([query])
                query_vector = batch_res.embeddings[0]
            else:
                raise ValueError(
                    "Incompatible embedding provider passed to orchestrator."
                )

            # P0-3A: Build filter conditions with immutable tenant_id.
            # Never allow caller-supplied filters to overwrite tenant_id or inject collection_name.
            filter_conditions: dict[str, Any] = {}
            if filters:
                raw_filters = filters.model_dump(exclude_none=True) if hasattr(filters, "model_dump") else dict(filters)
                for k, v in raw_filters.items():
                    if k not in ("collection_name", "tenant_id") and v is not None:
                        filter_conditions[k] = v
            # Enforce authenticated tenant_id after copying user filters
            filter_conditions["tenant_id"] = str(tenant_id)

            # Bounded retrieval cap: single call, max 200 candidates, 2.0s timeout (OPT-1)
            DENSE_STAGE_TIMEOUT_SEC = 2.0
            MAX_CANDIDATE_CAP = 200
            effective_limit = min(limit, MAX_CANDIDATE_CAP)

            hits: list[dict[str, Any]] = []
            try:
                hits = await asyncio.wait_for(
                    self.vector_provider.search_points(
                        collection_name=collection_name,
                        query_vector=query_vector,
                        filter_conditions=filter_conditions,
                        limit=effective_limit,
                        offset=None,
                    ),
                    timeout=DENSE_STAGE_TIMEOUT_SEC,
                )
            except TimeoutError:
                logger.warning("Primary dense search timed out; returning empty candidates to trigger graceful degradation")
                hits = []

            raw_hits = hits[:MAX_CANDIDATE_CAP]

            candidates: list[CandidatePointDTO] = []
            for idx, hit in enumerate(raw_hits, start=1):
                payload = hit.get("payload", {})
                raw_cid = payload.get("chunk_id") or hit.get("point_id")
                try:
                    chunk_uuid = UUID(str(raw_cid)) if raw_cid else uuid4()
                except ValueError:
                    chunk_uuid = uuid4()

                raw_doc_id = payload.get("document_id")
                try:
                    doc_uuid = (
                        UUID(str(raw_doc_id))
                        if raw_doc_id
                        else UUID("00000000-0000-0000-0000-000000000000")
                    )
                except ValueError:
                    doc_uuid = UUID("00000000-0000-0000-0000-000000000000")

                raw_ver_id = payload.get("document_version_id")
                try:
                    ver_uuid = UUID(str(raw_ver_id)) if raw_ver_id else doc_uuid
                except ValueError:
                    ver_uuid = doc_uuid

                metadata_keys = set(payload.keys()) - {"tenant_id", "content", "chunk_id", "document_id", "document_version_id", "score"}
                metadata_dict = {k: payload[k] for k in metadata_keys}

                candidate = CandidatePointDTO(
                    chunk_id=chunk_uuid,
                    document_id=doc_uuid,
                    document_version_id=ver_uuid,
                    tenant_id=str(payload.get("tenant_id", tenant_id)),
                    content=str(payload.get("content", "")),
                    score=round(float(hit.get("score", 0.0)), 6),
                    source="dense",
                    rank=idx,
                    metadata=metadata_dict,
                )
                candidates.append(candidate)

            duration_ms = (time.perf_counter() - start_time) * 1000.0
            return candidates, duration_ms
        except Exception as exc:
            from backend.modules.vector.schemas.errors import CollectionNotFoundError
            err_str = str(exc)
            if (
                isinstance(exc, CollectionNotFoundError)
                or getattr(exc, "http_status", None) == 404
                or getattr(exc, "status_code", None) == 404
                or getattr(exc, "code", None) == "VEC_002"
                or "Not found: Collection" in err_str
            ):
                logger.info("Collection missing for workspace, treating as empty knowledge base.", collection_name=collection_name)
                duration_ms = (time.perf_counter() - start_time) * 1000.0
                return [], duration_ms

            logger.error("Dense stage execution failed", error=err_str)
            raise VectorStoreUnavailableError(
                "Dense vector retrieval failed (`RET_004`)."
            ) from exc

    async def _execute_sparse_stage(
        self,
        query: str,
        tenant_id: str,
        limit: int,
        filters: dict[str, Any] | Any | None = None,
    ) -> tuple[list[CandidatePointDTO], float]:
        start_time = time.perf_counter()
        raw_doc_ids: set[UUID] | None = None
        sparse_filters: dict[str, Any] = {}
        if filters is not None:
            raw_filters = filters.model_dump(exclude_none=True) if hasattr(filters, "model_dump") else dict(filters)
            if "document_ids" in raw_filters and raw_filters["document_ids"] is not None:
                raw_doc_ids = {UUID(str(d)) for d in raw_filters["document_ids"]}
            for key in ("source_types", "date_range", "metadata_eq", "metadata_contains"):
                if raw_filters.get(key) is not None:
                    sparse_filters[key] = raw_filters[key]

        search_kwargs: dict[str, Any] = {
            "tenant_id": tenant_id,
            "query": query,
            "limit": limit,
        }
        if raw_doc_ids is not None:
            search_kwargs["document_ids"] = raw_doc_ids
        if sparse_filters:
            search_kwargs["filters"] = sparse_filters

        try:
            if self.index_manager:
                await self.index_manager.ensure_index(tenant_id)
            candidates = await self.sparse_provider.search_keywords(**search_kwargs)
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            return candidates, duration_ms
        except SparseIndexNotFoundError as exc:
            if self.index_manager:
                try:
                    logger.info(
                        "Sparse index uninitialized for tenant; triggering lazy auto-recovery",
                        tenant_id=tenant_id,
                    )
                    await self.index_manager.ensure_index(tenant_id)
                    candidates = await self.sparse_provider.search_keywords(**search_kwargs)
                    duration_ms = (time.perf_counter() - start_time) * 1000.0
                    return candidates, duration_ms
                except Exception as auto_exc:
                    logger.error(
                        "BM25 lazy index recovery failed; returning empty sparse set",
                        tenant_id=tenant_id,
                        error=str(auto_exc),
                    )
            else:
                logger.warning(
                    "Sparse index uninitialized and no index manager available; returning empty sparse set",
                    tenant_id=tenant_id,
                    error=str(exc),
                )
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            return [], duration_ms
        except Exception as exc:
            logger.error("Sparse stage execution failed", error=str(exc))
            # If unexpected error in sparse, return empty list to allow fallback/degradation
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            return [], duration_ms

    def _get_rerank_candidate_cap(self) -> int:
        try:
            from backend.core.config import get_settings
            return int(get_settings().retrieval.rerank_candidate_cap)
        except Exception:
            return 30

    def _normalize_rerank_scores(self, candidates: list[Any]) -> None:
        score_is_logit = getattr(self.reranker_provider, "score_is_logit", True)
        for candidate in candidates:
            score = candidate.raw_rerank_score
            if score is None:
                candidate.normalized_relevance_score = candidate.rrf_score
            elif score_is_logit:
                clamped = max(-50.0, min(50.0, float(score)))
                candidate.normalized_relevance_score = round(1.0 / (1.0 + math.exp(-clamped)), 6)
            else:
                candidate.normalized_relevance_score = round(max(0.0, min(1.0, float(score))), 6)

    async def _validate_candidates_fail_closed(
        self,
        deduped: list[Any],
        tenant_id: str,
        dense_candidates: list[CandidatePointDTO] | None = None,
        sparse_candidates: list[CandidatePointDTO] | None = None,
    ) -> tuple[list[Any], list[CandidatePointDTO] | None, list[CandidatePointDTO] | None]:
        """Authoritatively validate candidates against PostgreSQL (Stage 2.5), failing closed on DB errors or missing repo."""
        all_items = list(deduped)
        if dense_candidates:
            all_items.extend(dense_candidates)
        if sparse_candidates:
            all_items.extend(sparse_candidates)

        if not all_items:
            return deduped, dense_candidates, sparse_candidates

        if not self.repository:
            logger.error(
                "Authoritative candidate validation repository missing; failing closed",
                tenant_id=tenant_id,
                candidate_count=len(all_items),
            )
            return [], ([] if dense_candidates is not None else None), ([] if sparse_candidates is not None else None)

        if hasattr(self.repository, "validate_active_candidates"):
            candidate_tuples = {
                (c.chunk_id, c.document_id, c.document_version_id)
                for c in all_items
                if getattr(c, "chunk_id", None) and getattr(c, "document_id", None) and getattr(c, "document_version_id", None)
            }
            if not candidate_tuples:
                logger.warning(
                    "Candidates missing required (chunk_id, document_id, document_version_id) tuples; failing closed",
                    tenant_id=tenant_id,
                    candidate_count=len(all_items),
                )
                return [], ([] if dense_candidates is not None else None), ([] if sparse_candidates is not None else None)

            valid_tuples = None
            last_exc = None
            for attempt in range(2):
                try:
                    valid_tuples = await self.repository.validate_active_candidates(
                        candidate_tuples, tenant_id
                    )
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        logger.warning(
                            "Transient DB error during candidate validation; retrying once with 100ms backoff",
                            error=str(exc),
                            tenant_id=tenant_id,
                            attempt=attempt + 1,
                        )
                        await asyncio.sleep(0.1)

            if valid_tuples is None:
                logger.error(
                    "Authoritative candidate validation failed after retry; strictly failing closed to protect prompt grounding",
                    error=str(last_exc),
                    tenant_id=tenant_id,
                    candidate_count=len(deduped),
                )
                try:
                    from backend.observability.metrics.prometheus import RETRIEVAL_VALIDATION_ERRORS_TOTAL
                    RETRIEVAL_VALIDATION_ERRORS_TOTAL.labels(tenant_id=tenant_id, stage="validate_active_candidates").inc()
                except Exception:
                    pass
                return [], ([] if dense_candidates is not None else None), ([] if sparse_candidates is not None else None)

            def _is_valid_tuple(c: Any) -> bool:
                return (getattr(c, "chunk_id", None), getattr(c, "document_id", None), getattr(c, "document_version_id", None)) in valid_tuples

            return (
                [c for c in deduped if _is_valid_tuple(c)],
                [c for c in dense_candidates if _is_valid_tuple(c)] if dense_candidates is not None else None,
                [c for c in sparse_candidates if _is_valid_tuple(c)] if sparse_candidates is not None else None,
            )

        if hasattr(self.repository, "filter_active_ready_document_ids"):
            candidate_doc_ids = {
                c.document_id for c in all_items if getattr(c, "document_id", None)
            }
            if not candidate_doc_ids:
                logger.warning("Candidates missing document_id; failing closed", tenant_id=tenant_id)
                return [], ([] if dense_candidates is not None else None), ([] if sparse_candidates is not None else None)

            valid_doc_ids = None
            last_exc = None
            for attempt in range(2):
                try:
                    valid_doc_ids = await self.repository.filter_active_ready_document_ids(
                        candidate_doc_ids, tenant_id
                    )
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        logger.warning(
                            "Transient DB error during document validity check; retrying once with 100ms backoff",
                            error=str(exc),
                            tenant_id=tenant_id,
                            attempt=attempt + 1,
                        )
                        await asyncio.sleep(0.1)

            if valid_doc_ids is None:
                logger.error(
                    "Defense-in-depth document validity check failed after retry; strictly failing closed to protect prompt grounding",
                    error=str(last_exc),
                    tenant_id=tenant_id,
                    candidate_count=len(deduped),
                )
                try:
                    from backend.observability.metrics.prometheus import RETRIEVAL_VALIDATION_ERRORS_TOTAL
                    RETRIEVAL_VALIDATION_ERRORS_TOTAL.labels(tenant_id=tenant_id, stage="filter_active_ready_document_ids").inc()
                except Exception:
                    pass
                return [], ([] if dense_candidates is not None else None), ([] if sparse_candidates is not None else None)

            return (
                [c for c in deduped if getattr(c, "document_id", None) in valid_doc_ids],
                [c for c in dense_candidates if getattr(c, "document_id", None) in valid_doc_ids] if dense_candidates is not None else None,
                [c for c in sparse_candidates if getattr(c, "document_id", None) in valid_doc_ids] if sparse_candidates is not None else None,
            )

        return deduped, dense_candidates, sparse_candidates

    def _validate_and_clean_query(self, query: str) -> str:
        clean = query.strip()
        if not clean or len(clean) > 2000:
            raise InvalidQueryError(
                "Search query must not be empty and must not exceed 2,000 characters (`RET_001`)."
            )
        return clean

    async def _log_and_emit(
        self,
        tenant_id: str,
        correlation_id: str,
        query_text: str,
        dense_count: int,
        sparse_count: int,
        merged_count: int,
        final_top_k: int,
        stage_latencies: RetrievalStageBreakdownDTO,
    ) -> None:
        if self.repository:
            try:
                log_dto = RetrievalQueryLogDTO(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    correlation_id=correlation_id,
                    query_text=query_text,
                    dense_candidate_count=dense_count,
                    sparse_candidate_count=sparse_count,
                    merged_unique_count=merged_count,
                    final_top_k=final_top_k,
                    total_duration_ms=stage_latencies.total_ms,
                    stage_breakdown_json=stage_latencies.model_dump(),
                )
                await self.repository.log_query_execution(log_dto)
            except Exception as exc:
                logger.error(
                    "Failed to asynchronously log query execution history",
                    error=str(exc),
                )

        if self.event_dispatcher:
            try:
                from backend.modules.retrieval.events.payloads import (
                    QueryRetrievedPayload,
                    RetrievalDomainEvent,
                )

                payload = QueryRetrievedPayload(
                    event_id=str(uuid4()),
                    tenant_id=tenant_id,
                    correlation_id=correlation_id,
                    query_text=query_text,
                    top_k_requested=final_top_k,
                    dense_candidates_found=dense_count,
                    sparse_candidates_found=sparse_count,
                    unique_merged_candidates=merged_count,
                    reranker_model=getattr(
                        self.reranker_provider, "model_name", "unknown"
                    ),
                    duration_ms=stage_latencies.total_ms,
                    stage_latencies=stage_latencies.model_dump(),
                )
                from backend.core.events.types import EventType

                await self.event_dispatcher.publish(
                    RetrievalDomainEvent(
                        event_type=EventType.QUERY_RETRIEVED, payload=payload
                    )
                )
            except Exception as exc:
                logger.error(
                    "Failed to emit QueryRetrieved domain event", error=str(exc)
                )

    async def execute_hybrid_search(
        self,
        options: SearchRequestDTO,
        tenant_id: str,
        correlation_id: str = "auto",
    ) -> RetrievalResultDTO:
        """Execute complete multi-stage hybrid search (`Dense + Sparse -> RRF -> Deduplicate -> Rerank`)."""
        total_start = time.perf_counter()
        query_clean = self._validate_and_clean_query(options.query)
        if correlation_id == "auto" or not correlation_id:
            correlation_id = f"req_{uuid4().hex[:8]}"

        from backend.observability.metrics import record_stage_duration
        from backend.observability.tracing import trace_retrieval

        span_ctx = trace_retrieval("hybrid_rrf", options.top_k, tenant_id=tenant_id)
        span_ctx.__enter__()
        try:
            collection_name = self._get_collection_name(options, tenant_id=tenant_id)

            active_filters = getattr(options, "filter_dsl", None) or getattr(options, "filters", None)

            # Stage 1: Parallel Dense + Sparse Retrieval (`await asyncio.gather`)
            dense_task = self._execute_dense_stage(
                query=query_clean,
                tenant_id=tenant_id,
                collection_name=collection_name,
                limit=options.limit_dense,
                filters=active_filters,
            )
            sparse_task = self._execute_sparse_stage(
                query=query_clean,
                tenant_id=tenant_id,
                limit=options.limit_sparse,
                filters=active_filters,
            )

            (dense_candidates, dense_ms), (sparse_candidates, sparse_ms) = (
                await asyncio.gather(dense_task, sparse_task)
            )

            # Stage 2: RRF Rank Fusion, Fail-Closed Validation, & Near-Duplicate Deduplication (`FusionEngine`)
            rrf_start = time.perf_counter()
            merged = FusionEngine.execute_rrf_fusion(
                dense_candidates, sparse_candidates, rrf_k=options.rrf_k
            )

            # Stage 2.5: Authoritative candidate validation against PostgreSQL state (`RET-002`) before dedup
            merged, _, _ = await self._validate_candidates_fail_closed(merged, tenant_id)
            deduped = FusionEngine.deduplicate_candidates(
                merged, similarity_threshold=options.dedup_similarity_threshold
            )
            rrf_ms = (time.perf_counter() - rrf_start) * 1000.0

            # Stage 3: Cross-Encoder Reranking (`bounded by rerank_candidate_cap <= 30 per ADR-M4-002`)
            rerank_start = time.perf_counter()
            rerank_input = deduped[: self._get_rerank_candidate_cap()]
            final_evidence = await self.reranker_provider.rerank(
                query=query_clean,
                candidates=rerank_input,
                top_k=options.top_k,
            )

            # Centralized Provider-Independent Score Normalization Layer
            self._normalize_rerank_scores(final_evidence)

            rerank_ms = (time.perf_counter() - rerank_start) * 1000.0

            total_ms = (time.perf_counter() - total_start) * 1000.0
            stage_latencies = RetrievalStageBreakdownDTO(
                dense_ms=round(dense_ms, 2),
                sparse_ms=round(sparse_ms, 2),
                rrf_fusion_ms=round(rrf_ms, 2),
                rerank_ms=round(rerank_ms, 2),
                total_ms=round(total_ms, 2),
            )

            # Keep audit logging inside the request-scoped DB session lifetime.
            await self._log_and_emit(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                query_text=query_clean,
                dense_count=len(dense_candidates),
                sparse_count=len(sparse_candidates),
                merged_count=len(deduped),
                final_top_k=len(final_evidence),
                stage_latencies=stage_latencies,
            )

            result = RetrievalResultDTO(
                query_text=query_clean,
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                top_k_requested=options.top_k,
                dense_candidates_count=len(dense_candidates),
                sparse_candidates_count=len(sparse_candidates),
                unique_candidates_merged=len(deduped),
                dedup_removed_count=max(0, len(merged) - len(deduped)),
                filter_applied=bool(active_filters),
                final_evidence=final_evidence,
                stage_latencies=stage_latencies,
            )
            return result
        finally:
            duration_sec = time.perf_counter() - total_start
            record_stage_duration("retrieval", duration_sec)
            import sys

            span_ctx.__exit__(*sys.exc_info())

    async def execute_sandbox_search(
        self,
        options: SearchRequestDTO,
        tenant_id: str,
        correlation_id: str = "auto",
    ) -> SearchSandboxResponseDTO:
        """Execute side-by-side comparative multi-stage search for Sandbox UI (`ADR-005`)."""
        total_start = time.perf_counter()
        query_clean = self._validate_and_clean_query(options.query)
        if correlation_id == "auto" or not correlation_id:
            correlation_id = f"req_{uuid4().hex[:8]}"

        collection_name = self._get_collection_name(options, tenant_id=tenant_id)

        active_filters = getattr(options, "filter_dsl", None) or getattr(options, "filters", None)

        dense_task = self._execute_dense_stage(
            query=query_clean,
            tenant_id=tenant_id,
            collection_name=collection_name,
            limit=options.limit_dense,
            filters=active_filters,
        )
        sparse_task = self._execute_sparse_stage(
            query=query_clean,
            tenant_id=tenant_id,
            limit=options.limit_sparse,
            filters=active_filters,
        )

        (dense_candidates, dense_ms), (sparse_candidates, sparse_ms) = (
            await asyncio.gather(dense_task, sparse_task)
        )

        rrf_start = time.perf_counter()
        merged = FusionEngine.execute_rrf_fusion(
            dense_candidates, sparse_candidates, rrf_k=options.rrf_k
        )
        # Stage 2.5: Fail-closed authoritative candidate validation across all sandbox result lists before dedup (P3-F01)
        merged, dense_candidates, sparse_candidates = await self._validate_candidates_fail_closed(
            merged,
            tenant_id,
            dense_candidates=dense_candidates,
            sparse_candidates=sparse_candidates,
        )
        dense_candidates = dense_candidates or []
        sparse_candidates = sparse_candidates or []
        deduped = FusionEngine.deduplicate_candidates(
            merged, similarity_threshold=options.dedup_similarity_threshold
        )
        rrf_ms = (time.perf_counter() - rrf_start) * 1000.0

        rerank_start = time.perf_counter()
        rerank_input = [c.model_copy(deep=True) for c in deduped[: self._get_rerank_candidate_cap()]]
        final_reranked = await self.reranker_provider.rerank(
            query=query_clean,
            candidates=rerank_input,
            top_k=options.top_k,
        )

        # Centralized Provider-Independent Score Normalization Layer
        self._normalize_rerank_scores(final_reranked)

        rerank_ms = (time.perf_counter() - rerank_start) * 1000.0

        total_ms = (time.perf_counter() - total_start) * 1000.0
        stage_latencies = RetrievalStageBreakdownDTO(
            dense_ms=round(dense_ms, 2),
            sparse_ms=round(sparse_ms, 2),
            rrf_fusion_ms=round(rrf_ms, 2),
            rerank_ms=round(rerank_ms, 2),
            total_ms=round(total_ms, 2),
        )

        await self._log_and_emit(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            query_text=query_clean,
            dense_count=len(dense_candidates),
            sparse_count=len(sparse_candidates),
            merged_count=len(deduped),
            final_top_k=len(final_reranked),
            stage_latencies=stage_latencies,
        )

        response = SearchSandboxResponseDTO(
            query_text=query_clean,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            dense_results=dense_candidates[: options.top_k],
            sparse_results=sparse_candidates[: options.top_k],
            rrf_merged_results=deduped[: options.top_k],
            final_reranked_results=final_reranked,
            stage_latencies=stage_latencies,
        )
        return response
